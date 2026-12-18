import re

import frappe
from frappe import _
from frappe.utils import add_days, cint, now_datetime, nowdate

from icd_tz.icd_tz.api.tanesw import get_rows
from icd_tz.tanesw.api.carry_sender import CarrySender, to_portal_date
from icd_tz.tanesw.api.client import TANeSWClient, get_all_rows
from icd_tz.tanesw.api.warehouse import (
	get_carry_in_detail,
	get_carry_in_list,
	register_carry_in,
	submit_carry_in,
	validate_carry_in_container,
)
from icd_tz.tanesw.sync import get_content

DOCTYPE = "Carryin Record"
BEST_PICK_MATCH = "Best Pick Match"
# TANeSW sets the process unit of a carry-in; the ICD reports it in that unit's list
CONTAINER_UNIT, VEHICLE_UNIT = "C", "V"
UNIT_LIST = {CONTAINER_UNIT: "criCntrRList", VEHICLE_UNIT: "criVhclRList"}
UNIT_NAMES = {"B": "B/L", "I": "item"}
# truck rows the portal still lets the ICD report: not reported yet, or sent back
OPEN_ROW_STATUSES = ("", "A01", "A05", "D09")
# TANeSW's status of a row saved by the ICD and not submitted yet
REGISTERED = "A01"
CONTAINER_NO = re.compile(r"[A-Z]{4}\d{7}")
# a carry-in waiting by vehicle is searched this far back from today
SEARCH_DAYS = 14
PAGE_SIZE = 50
# the TANeSW portal submits only these header fields, dates as YYYY-MM-DD
SUBMIT_FIELDS = (
	"srchCntrNo",
	"criBaseNo",
	"aprvDt",
	"criTpCd",
	"trsfEndDt",
	"crn",
	"crioPrcssUtCd",
	"criXptdPckgNo",
	"pckgUtCd",
	"criXptdWght",
	"wghtUtCd",
	"godsDesc",
	"wrhsCd",
	"wrhsNm",
	"bulkYn",
	"newableYn",
	"criRprtYn",
)


def on_reception_submit(doc):
	"""Container Reception on_submit: queue the carry-in report when TANeSW writes are on for the company"""

	if not cint(
		frappe.db.get_value("ICD Setting", {"company": doc.company}, "enable_tanesw_write_operations")
	):
		return

	record = frappe.get_doc(
		{
			"doctype": DOCTYPE,
			"company": doc.company,
			"container_reception": doc.name,
			"container_no": doc.container_no,
			"mrn": frappe.db.get_value("Manifest", doc.manifest, "mrn"),
			"bl_no": doc.m_bl_no,
			"truck": doc.truck,
			"trailer": doc.trailer,
			"driver_license": doc.driver_lisence,
			"seal_no": doc.seal_no_1,
		}
	)
	# Carryin Record is read-only for every role: only this hook and the job write it
	record.insert(ignore_permissions=True)
	CarryinSender.enqueue(record.name)


class CarryinSender(CarrySender):
	"""Sends the carry-in of one received container to TANeSW: the waiting carry-in, its container row, submit"""

	doctype = DOCTYPE
	job_method = "icd_tz.tanesw.api.carry_in.report_carry_in"
	reference_doctype = "Container Reception"
	reference_field = "container_reception"
	label = "carry-in"

	def report(self):
		# a carry-in already named on the record was written to before: TANeSW may hold more than we know
		retry = bool(self.record.cri_base_no)
		waiting = self.get_waiting_carry_in()
		crn = waiting.get("crn")
		warehouse_code = waiting.get("wrhsCd") or self.our_warehouse_code
		header = waiting.pop("detail", None) or get_content(
			get_carry_in_detail(self.client, crn, warehouse_code, waiting.get("criBaseNo")), "wrhsCriImp"
		)
		header = {**waiting, **(header or {}), "crn": crn}
		# the unit TANeSW gave the carry-in; one without a unit is reported by container, as before
		header["crioPrcssUtCd"] = header.get("crioPrcssUtCd") or CONTAINER_UNIT
		# named before anything is sent, so a retry reads this carry-in instead of searching again
		self.record.update(
			{"crn": crn, "cri_base_no": header.get("criBaseNo"), "warehouse_code": warehouse_code}
		)

		# an answer lost on the way back: TANeSW's own status of the row says what it already has
		row_status = get_row_status(header, self.record.container_no)
		if row_status not in OPEN_ROW_STATUSES:
			return self.save(
				status="Reported",
				reported_on=now_datetime(),
				message=_("TANeSW already has this carry-in (status {0}): nothing was sent again").format(
					row_status
				),
			)

		if retry and row_status == REGISTERED:
			self.record.is_registered = 1

		if not self.record.is_registered:
			register_carry_in(self.client, {**header, **self.get_unit_rows(header, warehouse_code)})
			# kept even when the submit fails, so a resend does not register the row twice
			self.record.is_registered = 1

		response = submit_carry_in(self.client, get_submit_payload(header))
		self.save(
			status="Reported",
			crn=crn,
			cri_base_no=header.get("criBaseNo"),
			warehouse_code=warehouse_code,
			submission_response=frappe.as_json(response),
			reported_on=now_datetime(),
			message=None,
		)

	def get_unit_rows(self, header: dict, warehouse_code: str) -> dict:
		"""This container's row, in the list of the carry-in's process unit"""

		unit = header["crioPrcssUtCd"]
		if unit == CONTAINER_UNIT:
			container = (
				get_content(
					validate_carry_in_container(
						self.client, warehouse_code, self.record.container_no, header["crn"]
					),
					"wrhsCriImpCntrDtl",
				)
				or {}
			)
			return {UNIT_LIST[unit]: [{**container, **self.get_transport()}]}

		if unit == VEHICLE_UNIT:
			# TANeSW names the truck, trailer and driver from the handover: its own row is reported
			row = get_truck_row(header, self.record.container_no)
			if not row:
				frappe.throw(
					_("TANeSW carry-in {0} has no truck row left to report for container {1}").format(
						frappe.bold(header.get("criBaseNo")), frappe.bold(self.record.container_no)
					),
					title=_("No Truck Row"),
				)

			return {UNIT_LIST[unit]: [row]}

		frappe.throw(
			_("TANeSW expects carry-in {0} by {1}. Report it on the TANeSW portal: nothing was sent").format(
				frappe.bold(header.get("criBaseNo")), UNIT_NAMES.get(unit, unit)
			),
			title=_("Carry-In Unit Not Supported"),
		)

	def get_waiting_carry_in(self) -> dict:
		"""The carry-in TANeSW expects for this container at our ICD, not reported yet

		By container it is under the container's own CRN. By vehicle it is under the vessel's CRN,
		and only its truck rows name the container: the Best Pick job has usually read it already.
		"""

		waiting = (
			self.get_known_carry_in()
			or self.get_best_pick_carry_in()
			or self.get_container_carry_in()
			or self.get_vehicle_carry_in()
		)
		if not waiting:
			frappe.throw(
				_("TANeSW has no carry-in waiting at {0} for container {1}").format(
					frappe.bold(self.our_warehouse_code), frappe.bold(self.record.container_no)
				),
				title=_("No Carry-In Waiting"),
			)

		return waiting

	def get_known_carry_in(self) -> dict | None:
		"""The carry-in an earlier try of this record wrote to, whatever its report status now"""

		if not (self.record.crn and self.record.cri_base_no):
			return None

		return {
			"crn": self.record.crn,
			"criBaseNo": self.record.cri_base_no,
			"wrhsCd": self.record.warehouse_code or self.our_warehouse_code,
		}

	def get_best_pick_carry_in(self) -> dict | None:
		match = frappe.db.get_value(
			BEST_PICK_MATCH,
			{
				"company": self.record.company,
				"mrn": self.record.mrn,
				"container_no": self.record.container_no,
			},
			["crn", "carry_in_base_no"],
			as_dict=True,
			order_by="creation desc",
		)
		if not (match and match.crn and match.carry_in_base_no):
			return None

		return {"crn": match.crn, "criBaseNo": match.carry_in_base_no, "wrhsCd": self.our_warehouse_code}

	def get_container_carry_in(self) -> dict | None:
		crn = self.record.crn or self.get_crn()
		response = get_carry_in_list(
			self.client, report_status="N,P", container_no=self.record.container_no, crn=crn
		)
		waiting = self.get_our_row(get_rows(response.get("wrhsCriList")))
		return {**waiting, "crn": crn} if waiting else None

	def get_vehicle_carry_in(self) -> dict | None:
		"""A carry-in of the MRN waiting at our ICD with a truck row for this container"""

		carry_ins = get_all_rows(
			lambda page: get_carry_in_list(
				self.client,
				date_from=str(add_days(nowdate(), -SEARCH_DAYS)),
				date_to=nowdate(),
				page=page,
				size=PAGE_SIZE,
				report_status="N,P",
			),
			"wrhsCriList",
			PAGE_SIZE,
		)
		mrn = (self.record.mrn or "").upper()
		for carry_in in carry_ins:
			if (carry_in.get("wrhsCd") or "").upper() != self.our_warehouse_code:
				continue

			if carry_in.get("mrn") and carry_in.get("mrn").upper() != mrn:
				continue

			detail = (
				get_content(
					get_carry_in_detail(
						self.client, carry_in.get("crn"), carry_in.get("wrhsCd"), carry_in.get("criBaseNo")
					),
					"wrhsCriImp",
				)
				or {}
			)
			if get_truck_row(detail, self.record.container_no):
				return {**carry_in, "detail": detail}

		return None

	def get_transport(self) -> dict:
		return {
			"cntrNo": self.record.container_no,
			"vhclNo": self.record.truck,
			"trlrNo": self.record.trailer,
			"drvrLcneNo": self.record.driver_license,
			"sealNo1": self.record.seal_no,
		}


def get_row_status(header: dict, container_no: str) -> str:
	"""TANeSW's status of the container's row on the carry-in: empty while nothing is registered"""

	for row in header.get("wrhsCriVhclList") or []:
		if container_no in CONTAINER_NO.findall((row.get("cntrInfo") or "").upper()):
			return row.get("prcssStatCd") or ""

	for row in header.get("wrhsCriCntrList") or []:
		if (row.get("cntrNo") or "").upper() == container_no:
			return row.get("prcssStatCd") or ""

	return ""


def get_truck_row(header: dict, container_no: str) -> dict | None:
	"""The truck row of a carry-in that carries the container and is still open to report"""

	return next(
		(
			row
			for row in header.get("wrhsCriVhclList") or []
			if container_no in CONTAINER_NO.findall((row.get("cntrInfo") or "").upper())
			and (row.get("prcssStatCd") or "") in OPEN_ROW_STATUSES
		),
		None,
	)


def get_submit_payload(header: dict) -> dict:
	payload = {key: header.get(key) for key in SUBMIT_FIELDS}
	payload["srchCntrNo"] = payload.get("srchCntrNo") or ""
	for key in ("aprvDt", "trsfEndDt"):
		payload[key] = to_portal_date(payload.get(key))

	return payload


def report_carry_in(name: str):
	CarryinSender(name).run()


def resend_waiting_carry_ins():
	"""Scheduler entry: carry-ins held back by a TANeSW outage"""

	CarryinSender.resend_waiting()


@frappe.whitelist(methods=["POST"])
def report_again(name: str):
	"""Send a failed carry-in report again"""

	client = TANeSWClient(frappe.db.get_value(DOCTYPE, name, "company"))
	client.check_user_access()
	CarryinSender.queue_again(name)


@frappe.whitelist(methods=["GET"])
def get_reception_status(container_reception: str) -> dict | None:
	"""The TANeSW carry-in report of a Container Reception, for anyone who can read the reception"""

	reception = frappe.get_doc("Container Reception", container_reception)
	reception.check_permission("read")
	return frappe.db.get_value(
		DOCTYPE,
		{"container_reception": container_reception},
		["name", "status", "message"],
		as_dict=True,
		order_by="creation desc",
	)

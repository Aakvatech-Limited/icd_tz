import frappe
from frappe import _
from frappe.utils import add_days, cint, now_datetime, nowdate

from icd_tz.icd_tz.api.tanesw import get_rows
from icd_tz.tanesw.api.carry_sender import CarrySender, to_portal_date
from icd_tz.tanesw.api.client import TANeSWClient
from icd_tz.tanesw.api.warehouse import (
	get_carry_out_detail,
	get_carry_out_list,
	register_carry_out,
	submit_carry_out,
)
from icd_tz.tanesw.sync import get_content

DOCTYPE = "Carryout Record"
CONTAINER_UNIT = "C"
# the carry-out list needs an approval date range: a carry-out is approved before the gate out
APPROVAL_DAYS = 90
# the portal sends the header without the detail lists
DETAIL_LISTS = (
	"wrhsCroVhclLst",
	"wrhsCroCntrLst",
	"wrhsCroItmLst",
	"wrhsCroBlLst",
	"xptdCroCntrRList",
	"xptdCroItmRList",
	"xptdCroVhclRList",
	"list",
)


def on_gate_out_confirmed(doc):
	"""Gate Pass at Gate Out Confirmed: queue the carry-out report when TANeSW writes are on for the company"""

	if not cint(
		frappe.db.get_value("ICD Setting", {"company": doc.company}, "enable_tanesw_write_operations")
	):
		return
	# on_update_after_submit runs again on later saves of a confirmed Gate Pass
	if frappe.db.exists(DOCTYPE, {"gate_pass": doc.name}):
		return

	record = frappe.get_doc(
		{
			"doctype": DOCTYPE,
			"company": doc.company,
			"gate_pass": doc.name,
			"container_no": doc.container_no,
			"mrn": frappe.db.get_value("Manifest", doc.manifest, "mrn"),
			"bl_no": doc.m_bl_no,
			"truck": doc.truck,
			"trailer": doc.trailer,
			"driver_name": doc.driver,
			"driver_license": doc.license_no,
			"seal_no": doc.seal_no,
		}
	)
	# Carryout Record is read-only for every role: only this hook and the job write it
	record.insert(ignore_permissions=True)
	CarryoutSender.enqueue(record.name)


class CarryoutSender(CarrySender):
	"""Sends the carry-out of one gated-out container to TANeSW: the waiting carry-out, its container row, submit"""

	doctype = DOCTYPE
	job_method = "icd_tz.tanesw.api.carry_out.report_carry_out"
	reference_doctype = "Gate Pass"
	reference_field = "gate_pass"
	label = "carry-out"

	def report(self):
		crn = self.record.crn or self.get_crn()
		waiting, detail, container = self.get_waiting_carry_out(crn)
		header = get_header_payload({**waiting, **detail, "crn": crn, "crioPrcssUtCd": CONTAINER_UNIT})
		if not self.record.is_registered:
			register_carry_out(
				self.client, {**header, "croCntrRList": [{**container, **self.get_transport()}]}
			)
			# kept even when the submit fails, so a resend submits the same carry-out without registering again
			self.record.is_registered = 1
			self.record.cro_base_no = header.get("croBaseNo")

		response = submit_carry_out(self.client, header)
		self.save(
			status="Reported",
			crn=crn,
			cro_base_no=header.get("croBaseNo"),
			warehouse_code=waiting.get("wrhsCd"),
			submission_response=frappe.as_json(response),
			reported_on=now_datetime(),
			message=None,
		)

	def get_waiting_carry_out(self, crn: str) -> tuple[dict, dict, dict]:
		"""The carry-out TANeSW approved at our ICD, not reported yet, that holds this container"""

		response = get_carry_out_list(
			self.client,
			date_from=add_days(nowdate(), -APPROVAL_DAYS),
			date_to=nowdate(),
			report_status="N,P",
			crn=crn,
		)
		for row in get_rows(response.get("wrhsCroList")):
			if (row.get("wrhsCd") or "").upper() != self.our_warehouse_code:
				continue
			if self.record.cro_base_no and row.get("croBaseNo") != self.record.cro_base_no:
				continue

			detail = self.get_detail(row, crn)
			container = self.get_container_row(detail)
			if container:
				return row, detail, container

		frappe.throw(
			_("TANeSW has no carry-out waiting at {0} for container {1}").format(
				frappe.bold(self.our_warehouse_code), frappe.bold(self.record.container_no)
			),
			title=_("No Carry-Out Waiting"),
		)

	def get_detail(self, row: dict, crn: str) -> dict:
		response = get_carry_out_detail(
			self.client, row.get("croBaseNo"), crn, row.get("wrhsCd"), self.record.mrn
		)
		return get_content(response, "wrhsCro") or {}

	def get_container_row(self, detail: dict) -> dict | None:
		rows = (detail.get("xptdCroCntrRList") or []) + (detail.get("wrhsCroCntrLst") or [])
		return next((row for row in rows if row.get("cntrNo") == self.record.container_no), None)

	def get_transport(self) -> dict:
		return {
			"cntrNo": self.record.container_no,
			"vhclNo": self.record.truck,
			"trlrNo": self.record.trailer,
			"drvrNm": self.record.driver_name,
			"drvrLcneNo": self.record.driver_license,
			"sealNo": self.record.seal_no,
		}


def get_header_payload(header: dict) -> dict:
	payload = {key: value for key, value in header.items() if key not in DETAIL_LISTS}
	payload["aprvDt"] = to_portal_date(payload.get("aprvDt"))
	return payload


def report_carry_out(name: str):
	CarryoutSender(name).run()


def resend_waiting_carry_outs():
	"""Scheduler entry: carry-outs held back by a TANeSW outage"""

	CarryoutSender.resend_waiting()


@frappe.whitelist(methods=["POST"])
def report_again(name: str):
	"""Send a failed carry-out report again"""

	client = TANeSWClient(frappe.db.get_value(DOCTYPE, name, "company"))
	client.check_user_access()
	CarryoutSender.queue_again(name)

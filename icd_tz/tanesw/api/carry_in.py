import re

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from icd_tz.icd_tz.api.tanesw import get_rows
from icd_tz.tanesw.api.client import TANeSWClient
from icd_tz.tanesw.api.manifest import search_crn
from icd_tz.tanesw.api.outage import Outage, TANeSWPaused, TANeSWUnreachable
from icd_tz.tanesw.api.warehouse import (
	get_carry_in_detail,
	get_carry_in_list,
	register_carry_in,
	submit_carry_in,
	validate_carry_in_container,
)
from icd_tz.tanesw.sync import get_content

DOCTYPE = "TANeSW Carry In Container"
CONTAINER_UNIT = "C"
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


def on_reception_submit(doc, method=None):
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
	# TANeSW Carry In Container is read-only for every role: only this hook and the job write it
	record.insert(ignore_permissions=True)
	enqueue_carry_in_report(record.name)


def enqueue_carry_in_report(name: str):
	frappe.enqueue(
		report_carry_in,
		queue="long",
		enqueue_after_commit=True,
		job_id=f"tanesw_carry_in:{name}",
		deduplicate=True,
		name=name,
	)


def report_carry_in(name: str):
	CarryInReport(name).run()


class CarryInReport:
	"""Sends the carry-in of one received container to TANeSW: the waiting carry-in, its container row, submit"""

	def __init__(self, name: str):
		self.record = frappe.get_doc(DOCTYPE, name)
		self.client = TANeSWClient(self.record.company)

	def run(self):
		try:
			self.client.check_write_allowed()
			self.report()
		except (TANeSWPaused, TANeSWUnreachable) as error:
			# TANeSW is down: resend_waiting_carry_ins sends it again once the pause ends
			frappe.clear_messages()
			self.save(status="Waiting for TANeSW", message=str(error)[:1000])
		except Exception as error:
			# a failed report stays visible on the record and in the Error Log, and can be sent again
			frappe.log_error(
				reference_doctype="Container Reception",
				reference_name=self.record.container_reception,
				title=f"TANeSW carry-in failed for {self.record.container_no}",
				message=frappe.get_traceback(),
			)
			frappe.clear_messages()
			self.save(status="Failed", message=str(error)[:1000])

	def report(self):
		crn = self.record.crn or self.get_crn()
		waiting = self.get_waiting_carry_in(crn)
		warehouse_code = waiting.get("wrhsCd")
		header = (
			get_content(
				get_carry_in_detail(self.client, crn, warehouse_code, waiting.get("criBaseNo")), "wrhsCriImp"
			)
			or {}
		)
		container = (
			get_content(
				validate_carry_in_container(self.client, warehouse_code, self.record.container_no, crn),
				"wrhsCriImpCntrDtl",
			)
			or {}
		)
		header = {**waiting, **header, "crn": crn, "crioPrcssUtCd": CONTAINER_UNIT}
		if not self.record.is_registered:
			register_carry_in(
				self.client, {**header, "criCntrRList": [{**container, **self.get_transport()}]}
			)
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

	def get_crn(self) -> str:
		"""From the tracked TANeSW Container, or the TANeSW cargo search by container number"""

		crn = frappe.db.get_value(
			"TANeSW Container",
			{
				"company": self.record.company,
				"mrn": self.record.mrn,
				"container_no": self.record.container_no,
			},
			"crn",
		)
		if crn:
			return crn

		rows = get_rows(search_crn(self.client, container_no=self.record.container_no).get("trkngDtl"))
		crn = next((row.get("crn") for row in rows if row.get("mrn") == self.record.mrn), None)
		if not crn:
			frappe.throw(
				_("TANeSW has no CRN for container {0} on MRN {1}").format(
					frappe.bold(self.record.container_no), frappe.bold(self.record.mrn)
				),
				title=_("CRN Not Found"),
			)

		return crn

	def get_waiting_carry_in(self, crn: str) -> dict:
		"""The carry-in TANeSW expects for this container at our ICD, not reported yet"""

		response = get_carry_in_list(
			self.client, report_status="N,P", container_no=self.record.container_no, crn=crn
		)
		rows = get_rows(response.get("wrhsCriList"))
		our_code = (self.client.settings.tanesw_delivery_place_code or "").strip().upper()
		waiting = next((row for row in rows if (row.get("wrhsCd") or "").upper() == our_code), None)
		if not waiting:
			frappe.throw(
				_("TANeSW has no carry-in waiting at {0} for container {1}").format(
					frappe.bold(our_code), frappe.bold(self.record.container_no)
				),
				title=_("No Carry-In Waiting"),
			)

		return waiting

	def get_transport(self) -> dict:
		return {
			"cntrNo": self.record.container_no,
			"vhclNo": self.record.truck,
			"trlrNo": self.record.trailer,
			"drvrLcneNo": self.record.driver_license,
			"sealNo1": self.record.seal_no,
		}

	def save(self, **values):
		self.record.update(values)
		# read-only for every role: only the carry-in report writes it
		self.record.flags.ignore_permissions = True
		self.record.save()


def get_submit_payload(header: dict) -> dict:
	payload = {key: header.get(key) for key in SUBMIT_FIELDS}
	payload["srchCntrNo"] = payload.get("srchCntrNo") or ""
	for key in ("aprvDt", "trsfEndDt"):
		digits = re.sub(r"[^0-9]", "", str(payload.get(key) or ""))
		if len(digits) >= 8:
			payload[key] = f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"

	return payload


def resend_waiting_carry_ins():
	"""Scheduler entry: carry-ins held back by a TANeSW outage, sent again once the company is not paused"""

	for row in frappe.get_all(DOCTYPE, filters={"status": "Waiting for TANeSW"}, fields=["name", "company"]):
		if not Outage(row.company).is_paused:
			enqueue_carry_in_report(row.name)


@frappe.whitelist(methods=["POST"])
def report_again(name: str):
	"""Send a failed carry-in report again"""

	record = frappe.get_doc(DOCTYPE, name)
	client = TANeSWClient(record.company)
	client.check_user_access()
	if record.status != "Failed":
		frappe.throw(_("Only a failed carry-in report can be sent again"), title=_("Not Failed"))

	record.status = "Queued"
	# read-only for every role: the TANeSW User Role was checked above
	record.flags.ignore_permissions = True
	record.save()
	enqueue_carry_in_report(record.name)

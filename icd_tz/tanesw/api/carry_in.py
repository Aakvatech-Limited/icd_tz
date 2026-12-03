import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from icd_tz.icd_tz.api.tanesw import get_rows
from icd_tz.tanesw.api.carry_sender import CarrySender, to_portal_date
from icd_tz.tanesw.api.client import TANeSWClient
from icd_tz.tanesw.api.warehouse import (
	get_carry_in_detail,
	get_carry_in_list,
	register_carry_in,
	submit_carry_in,
	validate_carry_in_container,
)
from icd_tz.tanesw.sync import get_content

DOCTYPE = "Carryin Record"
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

	def get_waiting_carry_in(self, crn: str) -> dict:
		"""The carry-in TANeSW expects for this container at our ICD, not reported yet"""

		response = get_carry_in_list(
			self.client, report_status="N,P", container_no=self.record.container_no, crn=crn
		)
		waiting = self.get_our_row(get_rows(response.get("wrhsCriList")))
		if not waiting:
			frappe.throw(
				_("TANeSW has no carry-in waiting at {0} for container {1}").format(
					frappe.bold(self.our_warehouse_code), frappe.bold(self.record.container_no)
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

import frappe
from frappe import _
from frappe.utils import add_days, cint, now_datetime, nowdate

from icd_tz.icd_tz.api.tanesw import get_rows
from icd_tz.tanesw.api.carry_sender import CarrySender
from icd_tz.tanesw.api.client import TANeSWClient
from icd_tz.tanesw.api.stripping import (
	add_normal_bls,
	get_normal_bls,
	get_stripping_reports,
	save_stripping_report,
	submit_stripping_report,
)
from icd_tz.tanesw.api.transfer import ERROR_LISTS, get_message

DOCTYPE = "Stripping Record"
RESULT = "cgmeStrpngRsltMDto"
# TANeSW code list CGM0089; V is vehicles, which need a vehicle list per B/L
CONTAINER_STRIPPING = "C"
# a B/L TANeSW lists with no house bill
MASTER_ONLY = "SIMPLE"
# TANeSW's statuses of a report the ICD can still change: saved, or sent back
OPEN_STATUSES = ("", "A01", "A05", "D09")
# a report saved before is searched from this many days before the stripping date
REPORT_SEARCH_DAYS = 7


def on_unpacking_submit(doc):
	"""Container Unpacking on_submit: queue the stripping report when TANeSW writes are on for the company"""

	if not cint(
		frappe.db.get_value("ICD Setting", {"company": doc.company}, "enable_tanesw_write_operations")
	):
		return

	record = frappe.get_doc(
		{
			"doctype": DOCTYPE,
			"company": doc.company,
			"container_unpacking": doc.name,
			"container_no": doc.container_no,
			"mrn": frappe.db.get_value("Manifest", doc.manifest, "mrn"),
			"stripping_date": doc.posting_date,
			"bls": [
				{
					"m_bl_no": row.m_bl_no or doc.m_bl_no,
					"h_bl_no": MASTER_ONLY if row.is_internal_hbl else row.h_bl_no,
					"packages": row.counted_packages,
					"package_unit": row.package_unit,
				}
				for row in doc.hbls
			],
		}
	)
	# Stripping Record is read-only for every role: only this hook and the job write it
	record.insert(ignore_permissions=True)
	StrippingSender.enqueue(record.name)


class StrippingSender(CarrySender):
	"""Sends the stripping report of one unpacked container to TANeSW: the report, its B/Ls, submit"""

	doctype = DOCTYPE
	job_method = "icd_tz.tanesw.api.stripping_record.report_stripping"
	reference_doctype = "Container Unpacking"
	reference_field = "container_unpacking"
	label = "stripping"

	def report(self):
		crn = self.record.crn or self.get_scheduled_crn() or self.get_crn()
		header = self.get_header(crn)
		if not self.record.report_no:
			# an answer lost on the way back may have left a report on TANeSW: never save a second one
			saved = self.get_saved_report()
			if saved and (saved.get("prcssStatCd") or "") not in OPEN_STATUSES:
				return self.save(
					status="Reported",
					crn=crn,
					report_no=saved.get("rprtNo"),
					reported_on=now_datetime(),
					message=_(
						"TANeSW already has stripping report {0} (status {1}): nothing was sent again"
					).format(saved.get("rprtNo"), saved.get("prcssStatCd")),
				)

			if saved:
				self.save(crn=crn, report_no=saved.get("rprtNo"))

		if not self.record.report_no:
			report_no = get_result(save_stripping_report(self.client, header)).get("rprtNo")
			if not report_no:
				frappe.throw(_("TANeSW saved the stripping report without a number"), title=_("No Report No"))
			# kept even when a later step fails, so a resend does not save a second report
			self.save(crn=crn, report_no=report_no)

		header["rprtNo"] = self.record.report_no
		if not self.record.has_bls:
			add_normal_bls(self.client, self.record.report_no, self.record.mrn, self.get_bl_rows())
			self.save(has_bls=1)

		response = submit_stripping_report(self.client, header)
		get_result(response)
		self.save(
			status="Reported",
			submission_response=frappe.as_json(response),
			reported_on=now_datetime(),
			message=None,
		)

	def get_saved_report(self) -> dict | None:
		"""A stripping report of this container and MRN already saved at our warehouse"""

		rows = get_rows(
			get_stripping_reports(
				self.client,
				self.our_warehouse_code,
				self.record.container_no,
				date_from=str(add_days(self.record.stripping_date, -REPORT_SEARCH_DAYS)),
				date_to=nowdate(),
			).get("bwStrpngRptList")
		)
		mrn = (self.record.mrn or "").upper()
		return next(
			(
				row
				for row in rows
				if row.get("rprtNo") and (not row.get("mrn") or row.get("mrn").upper() == mrn)
			),
			None,
		)

	def get_scheduled_crn(self) -> str | None:
		"""The CRN TANeSW scheduled this container for stripping under"""

		return frappe.db.get_value(
			"Stripping Schedule",
			{
				"company": self.record.company,
				"mrn": self.record.mrn,
				"container_no": self.record.container_no,
			},
			"crn",
		)

	def get_header(self, crn: str) -> dict:
		return {
			"mrn": self.record.mrn,
			"crn": crn,
			"strpngDt": str(self.record.stripping_date),
			"strpngRsltTpCd": CONTAINER_STRIPPING,
		}

	def get_bl_rows(self) -> list[dict]:
		"""The B/Ls TANeSW offers for the report that we unpacked, with our counted packages"""

		counted = {(row.m_bl_no, row.h_bl_no): row for row in self.record.bls}
		offered = get_rows(
			get_normal_bls(self.client, self.record.report_no, self.record.mrn).get("bwStrpngNrmlBlPpupList")
		)
		rows = []
		for row in offered:
			ours = counted.get((row.get("mblNo"), row.get("hblNo") or MASTER_ONLY))
			if ours:
				rows.append(
					{
						**row,
						"strpngPckgNo": ours.packages,
						"pckgUtCd": ours.package_unit or row.get("pckgUtCd"),
					}
				)

		if not rows:
			frappe.throw(
				_("TANeSW offers none of the B/Ls of container {0} for stripping report {1}").format(
					frappe.bold(self.record.container_no), frappe.bold(self.record.report_no)
				),
				title=_("No B/Ls Matched"),
			)

		return rows


def get_result(response: dict) -> dict:
	"""The stripping report TANeSW returns, or its validation errors raised as one message"""

	content = ((response or {}).get(RESULT) or {}).get("content") or {}
	if content.get("error") is True:
		errors = [error for key in ERROR_LISTS for error in content.get(key) or []]
		frappe.throw(
			"<br>".join(frappe.utils.escape_html(get_message(error)) for error in errors)
			or _("TANeSW refused the stripping report"),
			title=_("TANeSW Validation"),
		)

	return content


def report_stripping(name: str):
	StrippingSender(name).run()


def resend_waiting_strippings():
	"""Scheduler entry: stripping reports held back by a TANeSW outage"""

	StrippingSender.resend_waiting()


@frappe.whitelist(methods=["POST"])
def report_again(name: str):
	"""Send a failed stripping report again"""

	client = TANeSWClient(frappe.db.get_value(DOCTYPE, name, "company"))
	client.check_user_access()
	StrippingSender.queue_again(name)

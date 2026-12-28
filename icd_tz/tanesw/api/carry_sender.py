import re

import frappe
from frappe import _

from icd_tz.icd_tz.api.tanesw import get_rows
from icd_tz.tanesw.api.client import TANeSWClient, is_write_enabled
from icd_tz.tanesw.api.manifest import search_crn
from icd_tz.tanesw.api.outage import Outage, TANeSWPaused, TANeSWUnreachable

QUEUED = "Queued"
WAITING = "Waiting for TANeSW"
REPORTED = "Reported"
FAILED = "Failed"
# several TANeSW calls, each up to the request timeout: the short queue's own 5 minutes could stop a
# report halfway through its writes and leave the record Queued
JOB_TIMEOUT = 1500


class CarrySender:
	"""Sends one Carryin or Carryout Record to TANeSW, keeps its status and sends it again after an outage"""

	doctype: str
	job_method: str
	reference_doctype: str
	reference_field: str
	write: str
	label: str

	def __init__(self, name: str):
		self.record = frappe.get_doc(self.doctype, name)
		self.client = TANeSWClient(self.record.company)

	@classmethod
	def enqueue(cls, name: str):
		"""On the short queue, so a report does not wait behind the long syncs"""

		frappe.enqueue(
			cls.job_method,
			queue="short",
			timeout=JOB_TIMEOUT,
			enqueue_after_commit=True,
			job_id=f"{cls.job_method}:{name}",
			deduplicate=True,
			name=name,
		)

	@classmethod
	def resend_waiting(cls):
		"""Records held back by a TANeSW outage, sent again once their company is not paused

		While the company has this kind of write turned off they stay waiting, to be sent once it is on again.
		"""

		for row in frappe.get_all(cls.doctype, filters={"status": WAITING}, fields=["name", "company"]):
			if is_write_enabled(row.company, cls.write) and not Outage(row.company).is_paused:
				cls.enqueue(row.name)

	@classmethod
	def queue_again(cls, name: str):
		"""Send a failed report again; the caller checks the TANeSW User Role first"""

		record = frappe.get_doc(cls.doctype, name)
		if record.status != FAILED:
			frappe.throw(
				_("Only a failed {0} report can be sent again").format(cls.label), title=_("Not Failed")
			)

		record.status = QUEUED
		# read-only for every role: the caller checked the TANeSW User Role
		record.flags.ignore_permissions = True
		record.save()
		cls.enqueue(record.name)

	def run(self):
		try:
			self.client.check_write_allowed(self.write)
			self.report()
		except (TANeSWPaused, TANeSWUnreachable) as error:
			# TANeSW is down: the hourly resend sends it again once the pause ends
			frappe.clear_messages()
			self.save(status=WAITING, message=str(error)[:1000])
		except Exception as error:
			# a failed report stays visible on the record and in the Error Log, and can be sent again
			frappe.log_error(
				reference_doctype=self.reference_doctype,
				reference_name=self.record.get(self.reference_field),
				title=f"TANeSW {self.label} failed for {self.record.container_no}",
				message=frappe.get_traceback(),
			)
			frappe.clear_messages()
			self.save(status=FAILED, message=str(error)[:1000])

	def report(self):
		raise NotImplementedError

	@property
	def our_warehouse_code(self) -> str:
		return (self.client.settings.tanesw_delivery_place_code or "").strip().upper()

	def get_our_row(self, rows: list[dict]) -> dict | None:
		return next(
			(row for row in rows if (row.get("wrhsCd") or "").upper() == self.our_warehouse_code), None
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

	def save(self, **values):
		self.record.update(values)
		# read-only for every role: only the report writes it
		self.record.flags.ignore_permissions = True
		self.record.save()


def to_portal_date(value):
	"""TANeSW gives YYYYMMDD or YYYY-MM-DD hh:mm:ss; the portal sends dates back as YYYY-MM-DD"""

	digits = re.sub(r"[^0-9]", "", str(value or ""))
	return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}" if len(digits) >= 8 else value

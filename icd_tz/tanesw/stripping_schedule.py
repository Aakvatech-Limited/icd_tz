import frappe
from frappe.utils import add_days, cint, now_datetime, nowdate

from icd_tz.tanesw.api.client import TANeSWClient, get_all_rows, get_read_sync_companies
from icd_tz.tanesw.api.outage import TANeSWPaused, TANeSWUnreachable
from icd_tz.tanesw.api.stripping import get_stripping_schedule
from icd_tz.tanesw.sync import get_date

DOCTYPE = "Stripping Schedule"
PAGE_SIZE = 100
# cargo is scheduled for stripping days before it is stripped
LOOKBACK_DAYS = 7


class StrippingScheduleSync:
	"""Cargo TANeSW schedules for stripping at our ICD, one Stripping Schedule per CRN"""

	def __init__(self, company: str, client: TANeSWClient | None = None):
		self.company = company
		self.client = client or TANeSWClient(company)
		self.our_code = (self.client.settings.tanesw_delivery_place_code or "").strip().upper()
		self.now = now_datetime()

	def run(self, date_from: str, date_to: str) -> list[str]:
		rows = get_all_rows(
			lambda page: get_stripping_schedule(self.client, date_from, date_to, page=page, size=PAGE_SIZE),
			"bwStrpngSchdList",
			PAGE_SIZE,
		)
		return [self.save(row).name for row in rows if self.is_ours(row)]

	def is_ours(self, row: dict) -> bool:
		destination = (row.get("dstnPlcCd") or "").upper()
		return bool(row.get("crn")) and (not destination or destination == self.our_code)

	def save(self, row: dict):
		name = frappe.db.get_value(DOCTYPE, {"company": self.company, "crn": row.get("crn")})
		doc = (
			frappe.get_doc(DOCTYPE, name)
			if name
			else frappe.get_doc({"doctype": DOCTYPE, "company": self.company, "crn": row.get("crn")})
		)
		doc.update(
			{
				"mrn": row.get("mrn"),
				"container_no": row.get("cntrNo"),
				"bl_no": row.get("mblNo"),
				"hbl_no": row.get("hblNo"),
				"status": row.get("prcssStatCd"),
				"cargo_type": row.get("cagClsfCd"),
				"destination_code": row.get("dstnPlcCd"),
				"is_in_stock": cint(row.get("stckYn") == "Y"),
				"registered_on": get_date(row.get("rgsrDt")),
				"last_synced": self.now,
			}
		)
		# Stripping Schedule is read-only for every role: only this sync writes it
		doc.flags.ignore_permissions = True
		doc.save()
		return doc


def enqueue_stripping_schedule_syncs():
	"""Scheduler entry: one long job per company with TANeSW read sync on"""

	for company in get_read_sync_companies():
		frappe.enqueue(
			run_stripping_schedule_sync,
			queue="long",
			timeout=1800,
			job_id=f"tanesw_stripping_schedule_sync:{company}",
			deduplicate=True,
			company=company,
		)


def run_stripping_schedule_sync(company: str):
	sync = StrippingScheduleSync(company)
	sync.client.check_read_allowed()
	try:
		sync.run(str(add_days(nowdate(), -LOOKBACK_DAYS)), nowdate())
	except (TANeSWPaused, TANeSWUnreachable):
		# the outage pause logged it once; the next run reads the same days again
		return

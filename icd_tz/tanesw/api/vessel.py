import frappe
from frappe import _
from frappe.utils import add_days, cint, now_datetime, nowdate

from icd_tz.tanesw.api.client import TANeSWClient, get_all_rows
from icd_tz.tanesw.api.manifest import get_bills_for_delivery_place, get_expected_transfers, get_manifest_list
from icd_tz.tanesw.api.outage import Outage, TANeSWPaused, TANeSWUnreachable, log_error
from icd_tz.tanesw.sync import get_date

DOCTYPE = "Vessel Allocation"
PAGE_SIZE = 100
# a save is skipped when none of these changed: last_seen and landed_checked_on are only stamped
WATCHED_FIELDS = (
	"vessel_name",
	"voyage_number",
	"arrival_date",
	"delivery_place_code",
	"bl_count",
	"container_count",
	"landed_count",
	"declared_count",
	"last_event",
)


class VesselAllocationWatch:
	"""Keeps the Vessel Allocations of one company: our B/L and container counts, and landed containers

	A manifest is ours when any of its Master B/Ls has our Delivery Place Code. The watch sets last_event and
	last_changed; the TANeSW Notifications on Vessel Allocation send the alerts. The first run of a company
	records every allocation as Baseline, so switching the watch on sends no burst of alerts.
	"""

	def __init__(self, company: str):
		self.company = company
		self.client = TANeSWClient(company)
		self.delivery_place_code = (self.client.settings.tanesw_delivery_place_code or "").strip().upper()
		self.now = now_datetime()
		self.names = {}
		self.allocations = {}
		self.loaded_values = {}

	def run(self):
		if not self.delivery_place_code:
			frappe.throw(
				_("Set the TANeSW Delivery Place Code on the ICD Setting of {0}").format(
					frappe.bold(self.company)
				),
				title=_("Delivery Place Code Not Set"),
			)

		self.names = dict(
			frappe.get_all(DOCTYPE, filters={"company": self.company}, fields=["mrn", "name"], as_list=True)
		)
		self.watch_allocations()
		self.watch_landed()
		self.save_all()

	@property
	def is_baseline(self) -> bool:
		return not self.names

	def watch_allocations(self):
		today = nowdate()
		manifests = get_all_rows(
			lambda page: get_manifest_list(
				self.client, add_days(today, -7), add_days(today, 30), page=page, size=PAGE_SIZE
			),
			"impMnfsLst",
			PAGE_SIZE,
		)
		for manifest in manifests:
			if not manifest.get("mrn"):
				continue

			try:
				bills = get_bills_for_delivery_place(self.client, manifest["mrn"], self.delivery_place_code)
			except (TANeSWPaused, TANeSWUnreachable):
				raise
			except frappe.ValidationError:
				# an unread manifest is neither ours nor removed: it is read again on the next run
				log_error(
					reference_doctype="Company",
					reference_name=self.company,
					title=f"TANeSW B/L list failed for MRN {manifest['mrn']}",
					message=frappe.get_traceback(),
				)
				frappe.clear_messages()
				continue

			if bills:
				self.record_allocation(manifest, bills)

	def get_allocation(self, mrn: str):
		"""The allocation of an MRN, loaded once per run; None when it has no record yet"""

		if mrn not in self.allocations and mrn in self.names:
			allocation = frappe.get_doc(DOCTYPE, self.names[mrn])
			self.allocations[mrn] = allocation
			self.loaded_values[mrn] = {field: allocation.get(field) for field in WATCHED_FIELDS}

		return self.allocations.get(mrn)

	def record_allocation(self, manifest: dict, bills: list[dict]):
		mrn = manifest["mrn"]
		counts = {
			"bl_count": len(bills),
			"container_count": sum(cint(bill.get("cntrCnt")) for bill in bills),
		}

		allocation = self.get_allocation(mrn)
		if not allocation:
			allocation = frappe.new_doc(DOCTYPE)
			allocation.update({"company": self.company, "mrn": mrn, "first_seen": self.now})
			self.allocations[mrn] = allocation
			self.set_event(allocation, "Baseline" if self.is_baseline else "New Allocation")
		elif {key: cint(allocation.get(key)) for key in counts} != counts:
			self.set_event(allocation, "Allocation Changed")

		allocation.update(
			{
				"vessel_name": manifest.get("vsslNm"),
				"voyage_number": manifest.get("voygNo") or manifest.get("vygNo"),
				"arrival_date": get_date(manifest.get("actlArvlDt") or manifest.get("arvlXptdDt")),
				"delivery_place_code": self.delivery_place_code,
				"last_seen": self.now,
				**counts,
			}
		)

	def watch_landed(self):
		"""Landed (Target) going up means new containers can be declared to us"""

		today = nowdate()
		rows = get_all_rows(
			lambda page: get_expected_transfers(
				self.client, add_days(today, -30), add_days(today, 7), page=page, size=PAGE_SIZE
			),
			"icdTrsfXptdLstData",
			PAGE_SIZE,
		)
		for row in rows:
			allocation = self.get_allocation(row.get("mrn"))
			if not allocation:
				continue

			landed = cint(row.get("trgtCnt"))
			if allocation.landed_checked_on and landed > cint(allocation.landed_count):
				self.set_event(allocation, "Containers Landed")

			allocation.update(
				{
					"landed_count": landed,
					"declared_count": cint(row.get("dclrCnt")),
					"landed_checked_on": self.now,
				}
			)

	def set_event(self, allocation, event: str):
		allocation.last_event = event
		allocation.last_changed = self.now

	def save_all(self):
		for mrn, allocation in self.allocations.items():
			if self.has_changed(mrn, allocation):
				# Vessel Allocation is read-only for every role: only this watch writes it
				allocation.flags.ignore_permissions = True
				allocation.save()
			else:
				allocation.db_update()

	def has_changed(self, mrn: str, allocation) -> bool:
		if allocation.is_new():
			return True

		loaded = self.loaded_values[mrn]
		return any(allocation.get(field) != loaded[field] for field in WATCHED_FIELDS)


def enqueue_allocation_watches():
	"""Scheduler entry: one long job per company with TANeSW read sync on"""

	for company in frappe.get_all("ICD Setting", filters={"enable_tanesw_read_sync": 1}, pluck="company"):
		if not Outage(company).is_paused:
			enqueue_allocation_watch(company)


def enqueue_allocation_watch(company: str):
	frappe.enqueue(
		run_allocation_watch,
		queue="long",
		timeout=1800,
		job_id=f"tanesw_allocation_watch:{company}",
		deduplicate=True,
		company=company,
	)


def run_allocation_watch(company: str):
	"""A failed run rolls back whole, so no event is half recorded"""

	VesselAllocationWatch(company).run()


@frappe.whitelist(methods=["POST"])
def run_now(company: str):
	"""Queue the watch of one company now, without waiting for the scheduler"""

	client = TANeSWClient(company)
	client.check_user_access()
	client.check_read_allowed()
	enqueue_allocation_watch(company)

import frappe
from frappe import _
from frappe.utils import add_days, cint, nowdate, strip_html

from icd_tz.icd_tz.api.utils import get_icd_setting
from icd_tz.tanesw.api.client import TANeSWClient, get_read_sync_companies
from icd_tz.tanesw.api.manifest import get_manifest_excel, get_mrn_detail
from icd_tz.tanesw.api.outage import log_error
from icd_tz.tanesw.manifest_sync import get_manifest

ALLOCATION = "Vessel Allocation"
DEFAULT_TRACKING_DAYS = 45


class ManifestCreator:
	"""The Manifest of a Vessel Allocation, made from the TANeSW manifest Excel the way a user upload makes it"""

	def __init__(self, allocation: str):
		self.allocation = frappe.get_doc(ALLOCATION, allocation)
		self.settings = get_icd_setting(self.allocation.company)
		self.client = TANeSWClient(self.allocation.company)

	def run(self):
		existing = get_manifest(self.allocation.company, self.allocation.mrn)
		if existing:
			return self.record(existing)

		detail = get_mrn_detail(self.client, self.allocation.mrn)
		manifest = self.create(detail)
		if cint(self.settings.enable_tanesw_auto_submit_manifest):
			message = self.submit(manifest, detail)
			if message:
				manifest.add_comment("Comment", message)
				return self.record(manifest.name, message)

		self.record(manifest.name)

	def create(self, detail: dict):
		file = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": f"{self.allocation.mrn}.xlsx",
				"is_private": 1,
				"content": get_manifest_excel(self.client, self.allocation.mrn, detail),
			}
		).insert(ignore_permissions=True)

		try:
			manifest = frappe.get_doc(
				{"doctype": "Manifest", "company": self.allocation.company, "manifest": file.file_url}
			)
			manifest.extract_data_from_manifest_file()
			manifest.port = self.get_port(detail)
			# a background job: the Manifest is made for the company, not for whoever runs the job
			manifest.insert(ignore_permissions=True)
		except Exception:
			file.delete(ignore_permissions=True)
			raise

		file.db_set(
			{
				"attached_to_doctype": "Manifest",
				"attached_to_name": manifest.name,
				"attached_to_field": "manifest",
			}
		)
		manifest.add_comment(
			"Comment",
			_("Created automatically from the TANeSW manifest Excel of Vessel Allocation {0}").format(
				self.allocation.name
			),
		)
		return manifest

	def get_port(self, detail: dict) -> str | None:
		terminal_code = (detail.get("trmnlCd") or "").strip().upper()
		return next(
			(row.port for row in self.settings.tanesw_terminal_ports if row.terminal_code == terminal_code),
			None,
		)

	def submit(self, manifest, detail: dict) -> str | None:
		"""None when submitted, else why the Manifest stays a Draft"""

		if not manifest.port:
			return _(
				"Not submitted: no Terminal Port on the ICD Setting for TANeSW terminal {0}. Set the Port and submit."
			).format(detail.get("trmnlCd") or _("(not given)"))

		frappe.db.savepoint("tanesw_auto_manifest_submit")
		try:
			manifest.flags.ignore_permissions = True
			manifest.submit()
		except frappe.ValidationError as error:
			frappe.db.rollback(save_point="tanesw_auto_manifest_submit")
			frappe.clear_messages()
			return _("Not submitted: {0}").format(strip_html(str(error))[:300])

	def record(self, manifest: str, message: str | None = None):
		self.allocation.db_set({"manifest": manifest, "manifest_message": message})


def is_auto_create_on(company: str) -> bool:
	return bool(
		cint(frappe.db.get_value("ICD Setting", {"company": company}, "enable_tanesw_auto_create_manifest"))
	)


def enqueue_manifest_creation(allocation: str):
	frappe.enqueue(
		run_manifest_creation,
		queue="long",
		job_id=f"tanesw_auto_manifest:{allocation}",
		deduplicate=True,
		enqueue_after_commit=True,
		allocation=allocation,
	)


def run_manifest_creation(allocation: str):
	"""A failure keeps its reason on the Vessel Allocation and is tried again by the scheduler"""

	frappe.db.savepoint("tanesw_auto_manifest")
	try:
		ManifestCreator(allocation).run()
	except Exception as error:
		frappe.db.rollback(save_point="tanesw_auto_manifest")
		message = strip_html(str(error))[:1000] or type(error).__name__
		# the scheduler tries again every few hours: log a reason once, not on every try
		if frappe.db.get_value(ALLOCATION, allocation, "manifest_message") != message:
			log_error(
				reference_doctype=ALLOCATION,
				reference_name=allocation,
				title=f"TANeSW automatic Manifest failed for {allocation}",
				message=frappe.get_traceback(),
			)
		frappe.clear_messages()
		frappe.db.set_value(ALLOCATION, allocation, "manifest_message", message)


def enqueue_manifest_creations():
	"""Scheduler entry: allocations still without a Manifest, within the tracking days of their company"""

	for company in get_read_sync_companies():
		if not is_auto_create_on(company):
			continue

		tracking_days = cint(
			frappe.db.get_value("ICD Setting", {"company": company}, "tanesw_container_tracking_days")
		)
		since = add_days(nowdate(), -(tracking_days or DEFAULT_TRACKING_DAYS))
		for allocation in frappe.get_all(
			ALLOCATION,
			filters={"company": company, "manifest": ("is", "not set"), "arrival_date": (">=", since)},
			pluck="name",
		):
			enqueue_manifest_creation(allocation)

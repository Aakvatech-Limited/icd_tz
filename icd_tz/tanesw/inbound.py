import frappe
from frappe.utils import add_days, now_datetime, nowdate

from icd_tz.tanesw.api.client import TANeSWClient, TANeSWNotFound, get_all_rows, get_read_sync_companies
from icd_tz.tanesw.api.outage import TANeSWPaused, TANeSWUnreachable, log_error
from icd_tz.tanesw.api.transfer import get_simple_transfer
from icd_tz.tanesw.api.warehouse import get_carry_in_list
from icd_tz.tanesw.sync import get_content, get_date

DOCTYPE = "Container Transfer"
INBOUND = "Inbound"
PAGE_SIZE = 100
# a Simple Transfer to us is approved, then carried in within days
LOOKBACK_DAYS = 14
MANIFEST_FIELDS = ("manifest", "manifest_update", "manifest_message")


class Inbound:
	"""Simple Transfers that bring containers from another ICD to ours, read from TANeSW

	Clearing agents and consignees file them on TANeSW. TANeSW lists every carry-in it expects at our
	warehouse, each with the document that sent it; those that are Simple Transfers are kept here.
	"""

	def __init__(self, company: str, client: TANeSWClient | None = None):
		self.company = company
		self.client = client or TANeSWClient(company)
		self.our_code = (self.client.settings.tanesw_delivery_place_code or "").strip().upper()
		self.now = now_datetime()

	def run(self, date_from: str, date_to: str) -> list[str]:
		rows = get_all_rows(
			lambda page: get_carry_in_list(
				self.client, date_from=date_from, date_to=date_to, page=page, size=PAGE_SIZE
			),
			"wrhsCriList",
			PAGE_SIZE,
		)
		names = []
		for reference_no in self.get_reference_numbers(rows):
			try:
				transfer = self.sync_transfer(reference_no)
			except (TANeSWPaused, TANeSWUnreachable):
				raise
			except frappe.ValidationError:
				# one reference TANeSW cannot answer for must not stop the others
				log_error(
					reference_doctype="Company",
					reference_name=self.company,
					title=f"TANeSW inbound transfer sync failed for {reference_no}",
					message=frappe.get_traceback(),
				)
				frappe.clear_messages()
				continue

			if transfer:
				names.append(transfer.name)

		return names

	def get_reference_numbers(self, rows: list[dict]) -> list[str]:
		"""Carry-in references at our ICD that are not our own Transfer Declarations from the port"""

		numbers = {row.get("reffNo") for row in rows if row.get("reffNo")}
		declared = set(
			frappe.get_all(
				"Transfer Declaration",
				filters={"company": self.company, "declaration_no": ("in", list(numbers) or [""])},
				pluck="declaration_no",
			)
		)
		return sorted(numbers - declared)

	def sync_transfer(self, declaration_no: str):
		try:
			response = get_simple_transfer(self.client, declaration_no)
		except TANeSWNotFound:
			# a carry-in reference that is not a Simple Transfer, such as a port transfer declaration
			return None

		detail = get_content(response, "trsfSimpl") or {}
		if (detail.get("dstnWrhsCd") or "").upper() != self.our_code:
			return None

		name = frappe.db.get_value(DOCTYPE, {"company": self.company, "declaration_no": declaration_no})
		doc = (
			frappe.get_doc(DOCTYPE, name)
			if name
			else frappe.get_doc(
				{"doctype": DOCTYPE, "company": self.company, "declaration_no": declaration_no}
			)
		)
		doc.update(
			{
				"direction": INBOUND,
				"status": detail.get("prcssStatCd"),
				"mrn": detail.get("mrn"),
				"crn": detail.get("crn"),
				"bl_no": detail.get("mblNo") or detail.get("blNo"),
				"from_warehouse_code": detail.get("dptrWrhsCd"),
				"to_warehouse_code": detail.get("dstnWrhsCd"),
				"transfer_start_date": get_date(detail.get("trsfStrtDt")),
				"transfer_end_date": get_date(detail.get("trsfEndDt")),
				"last_synced": self.now,
			}
		)
		rows = detail.get("trsfSimplCntrRList") or []
		received = self.get_received_containers(doc, [row.get("cntrNo") for row in rows])
		# the manifest update of a container stays with it, or the sync would apply it again each run
		applied = {
			row.container_no: {field: row.get(field) for field in MANIFEST_FIELDS} for row in doc.containers
		}
		doc.set(
			"containers",
			[
				{
					"container_no": row.get("cntrNo"),
					"container_size": row.get("cntrSizeCd"),
					"seal_no": row.get("sealNo") or row.get("sealNo1"),
					"status": "Received" if row.get("cntrNo") in received else "Expected",
					**applied.get(row.get("cntrNo"), {}),
				}
				for row in rows
			],
		)
		# Container Transfer is read-only for every role: only the TANeSW sync and tracker write it
		doc.flags.ignore_permissions = True
		doc.save()
		return doc

	def get_received_containers(self, doc, container_numbers: list) -> set:
		"""Containers of the transfer our Container Reception has taken in since the transfer started"""

		filters = {"company": self.company, "docstatus": 1, "container_no": ("in", container_numbers or [""])}
		if doc.transfer_start_date:
			filters["received_date"] = (">=", doc.transfer_start_date)
		return set(frappe.get_all("Container Reception", filters=filters, pluck="container_no"))


def enqueue_inbound_transfer_syncs():
	"""Scheduler entry: one long job per company with TANeSW read sync on"""

	for company in get_read_sync_companies():
		frappe.enqueue(
			run_inbound_transfer_sync,
			queue="long",
			timeout=1800,
			job_id=f"tanesw_inbound_transfer_sync:{company}",
			deduplicate=True,
			company=company,
		)


def run_inbound_transfer_sync(company: str):
	sync = Inbound(company)
	sync.client.check_read_allowed()
	try:
		sync.run(str(add_days(nowdate(), -LOOKBACK_DAYS)), nowdate())
	except (TANeSWPaused, TANeSWUnreachable):
		# the outage pause logged it once; the next run reads the same days again
		return

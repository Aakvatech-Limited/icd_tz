import io

import frappe
from frappe import _
from frappe.model import default_fields
from frappe.utils import add_days, cint, nowdate
from openpyxl import load_workbook

from icd_tz.icd_tz.api.accounting_dimensions import create_containers, create_master_bls, get_bl_consignees
from icd_tz.icd_tz.api.utils import MOVED_STATUSES
from icd_tz.icd_tz.doctype.icd_container.icd_container import PENDING_STATUS
from icd_tz.icd_tz.doctype.manifest.manifest import get_sheet
from icd_tz.tanesw.api.client import TANeSWClient
from icd_tz.tanesw.api.manifest import get_manifest_excel
from icd_tz.tanesw.api.outage import TANeSWPaused, TANeSWUnreachable, log_error

REALLOCATION, TRANSFER = "Container Reallocation", "Container Transfer"
ADDED, REMOVED, DIVERTED = "Added", "Removed", "Diverted"
TRANSFERRED_IN, TRANSFERRED_OUT = "Transferred In", "Transferred Out"
# manifest rows of boxes that never came or left by Simple Transfer: no Movement Order, no port charge
GONE_STATUSES = (REMOVED, DIVERTED, TRANSFERRED_OUT)
ICD_CONTAINER_STATUS = {REMOVED: "Removed", DIVERTED: "Diverted", TRANSFERRED_OUT: "Transferred"}
PENDING, UPDATED, NO_MANIFEST, NOT_ON_MANIFEST, ALREADY_RECEIVED, FAILED = (
	"Pending",
	"Updated",
	"No Manifest",
	"Not On Manifest",
	"Already Received",
	"Failed",
)
OPEN_UPDATES = (PENDING, NO_MANIFEST, FAILED)
ROW_TABLES = ("Containers Detail", "HBL Container")
# the approved TANeSW status of a Simple Transfer
TRANSFER_APPROVED = "D06"
RETRY_DAYS = 30
CHARGE_DOCTYPES = ("Purchase Order", "Purchase Invoice")


def is_manifest_sync_on(company: str) -> bool:
	return bool(cint(frappe.db.get_value("ICD Setting", {"company": company}, "enable_tanesw_manifest_sync")))


class ManifestUpdate:
	"""One TANeSW container change on the Manifest of its MRN, its ICD Container and its Container

	A box taken off, diverted or sent away keeps its manifest rows with a TANeSW Status: nothing is deleted.
	A box new to us is added with its bill, consignee and ICD Container, read from the TANeSW manifest.
	"""

	def __init__(
		self, company: str, mrn: str, container_no: str, change: str, reference: tuple, moved_on=None
	):
		self.company = company
		self.mrn = mrn
		self.container_no = container_no
		self.change = change
		self.reference_type, self.reference = reference
		self.moved_on = moved_on
		self.manifest = get_manifest(company, mrn)
		self.result = frappe._dict(manifest=self.manifest, manifest_message=None, charged_documents=None)

	def run(self) -> frappe._dict:
		if not self.manifest:
			return self.done(NO_MANIFEST, _("No Manifest for MRN {0} yet").format(self.mrn))

		if self.change in (ADDED, TRANSFERRED_IN):
			return self.add()

		return self.mark()

	def done(self, status: str, message: str | None = None) -> frappe._dict:
		self.result.update(manifest_update=status, manifest_message=message)
		return self.result

	def mark(self) -> frappe._dict:
		if not self.is_on_manifest():
			return self.done(NOT_ON_MANIFEST)

		if self.change != TRANSFERRED_OUT and self.is_received():
			return self.done(
				ALREADY_RECEIVED,
				_("Container {0} is already received on Manifest {1}: it was not marked").format(
					self.container_no, self.manifest
				),
			)

		self.set_row_status(self.change)
		self.set_icd_container_status(ICD_CONTAINER_STATUS[self.change])
		if self.change == TRANSFERRED_OUT:
			frappe.db.set_value(
				"Container",
				{"manifest": self.manifest, "container_no": self.container_no},
				{"tanesw_transfer": self.reference, "transferred_on": self.moved_on},
			)
		else:
			self.result.charged_documents = "\n".join(self.get_charged_documents()) or None

		return self.done(UPDATED)

	def add(self) -> frappe._dict:
		if self.is_on_manifest():
			self.set_row_status(self.change)
			# a box TANeSW took off and gave back is expected again
			self.set_icd_container_status(PENDING_STATUS, only_from=MOVED_STATUSES)
			return self.done(UPDATED)

		rows = read_tanesw_rows(self.company, self.mrn, self.container_no)
		if not rows.containers:
			return self.done(
				FAILED,
				_("Container {0} is not on the TANeSW manifest of MRN {1}").format(
					self.container_no, self.mrn
				),
			)

		manifest = frappe.get_doc("Manifest", self.manifest)
		self.append_rows(manifest, rows)
		if manifest.docstatus == 1:
			add_dimension_records(manifest, rows)

		return self.done(UPDATED)

	def append_rows(self, manifest, rows):
		"""Rows written one by one: the tables are read-only and a submitted Manifest is not saved again"""

		known_bills = {row.m_bl_no for row in manifest.master_bl}
		known_house_bills = {row.h_bl_no for row in manifest.house_bl}
		new_rows = {
			"containers": rows.containers,
			"hbl_containers": rows.hbl_containers,
			"master_bl": [row for row in rows.master_bl if row.m_bl_no not in known_bills],
			"house_bl": [row for row in rows.house_bl if row.h_bl_no not in known_house_bills],
		}
		for table, table_rows in new_rows.items():
			for row in table_rows:
				values = {key: value for key, value in row.as_dict().items() if key not in default_fields}
				if table in ("containers", "hbl_containers"):
					values.update(self.get_status_values(self.change))

				child = manifest.append(table, values)
				child.docstatus = manifest.docstatus
				child.db_insert()

	def get_status_values(self, status: str) -> dict:
		return {
			"tanesw_status": status,
			"tanesw_reference_type": self.reference_type,
			"tanesw_reference": self.reference,
		}

	def get_row_filters(self) -> dict:
		return {"parenttype": "Manifest", "parent": self.manifest, "container_no": self.container_no}

	def is_on_manifest(self) -> bool:
		return any(frappe.db.exists(table, self.get_row_filters()) for table in ROW_TABLES)

	def is_received(self) -> bool:
		return bool(
			frappe.db.exists(
				"Container Reception",
				{"manifest": self.manifest, "container_no": self.container_no, "docstatus": 1},
			)
		)

	def set_row_status(self, status: str):
		for table in ROW_TABLES:
			frappe.db.set_value(table, self.get_row_filters(), self.get_status_values(status))

	def set_icd_container_status(self, status: str, only_from: tuple | None = None):
		filters = {"manifest": self.manifest, "container_no": self.container_no}
		if only_from:
			filters["status"] = ("in", only_from)

		frappe.db.set_value("ICD Container", filters, "status", status, update_modified=False)

	def get_charged_documents(self) -> list[str]:
		"""Submitted orders and invoices that already charge the port for a box that never came"""

		icd_container = frappe.db.get_value(
			"ICD Container", {"manifest": self.manifest, "container_no": self.container_no}
		)
		if not icd_container:
			return []

		documents = []
		for doctype in CHARGE_DOCTYPES:
			if not frappe.db.has_column(f"{doctype} Item", "icd_container"):
				continue

			documents += [
				f"{doctype}: {name}"
				for name in frappe.get_all(
					f"{doctype} Item",
					filters={"icd_container": icd_container, "docstatus": 1},
					pluck="parent",
					distinct=True,
				)
			]

		return documents


def get_manifest(company: str, mrn: str) -> str | None:
	"""The submitted Manifest of the MRN, else its draft"""

	manifests = frappe.get_all(
		"Manifest",
		filters={"company": company, "mrn": mrn, "docstatus": ("<", 2)},
		pluck="name",
		order_by="docstatus desc, creation desc",
		limit=1,
	)
	return manifests[0] if manifests else None


def read_tanesw_rows(company: str, mrn: str, container_no: str):
	"""The rows of one container on the TANeSW manifest Excel, read the way a Manifest reads its file"""

	workbook = load_workbook(io.BytesIO(get_manifest_excel(TANeSWClient(company), mrn)), data_only=True)
	containers_sheet = get_sheet(workbook, 2)
	bills = {
		str(row[0]).strip()
		for row in containers_sheet.iter_rows(min_row=4, values_only=True)
		if row[0] and str(row[2] or "").strip().upper() == container_no
	}

	rows = frappe.new_doc("Manifest")
	rows.update_container_details(containers_sheet, bills)
	rows.update_hbl_containers(get_sheet(workbook, 3), bills)
	rows.update_master_bl_details(get_sheet(workbook, 4), bills)
	rows.update_house_bl_details(get_sheet(workbook, 5), bills)

	rows.containers = [row for row in rows.containers if is_container(row, container_no)]
	rows.hbl_containers = [row for row in rows.hbl_containers if is_container(row, container_no)]
	house_bills = {row.h_bl_no for row in rows.hbl_containers}
	rows.house_bl = [row for row in rows.house_bl if row.h_bl_no in house_bills]
	return rows


def is_container(row, container_no: str) -> bool:
	return str(row.container_no or "").strip().upper() == container_no


def add_dimension_records(manifest, rows):
	"""Consignee, ICD Master BL and ICD Container of a box added to a submitted Manifest

	The same builders as Manifest submit, given only what this Manifest does not have yet.
	"""

	rows.update(
		{
			"name": manifest.name,
			"company": manifest.company,
			"vessel_name": manifest.vessel_name,
			"voyage_no": manifest.voyage_no,
			"arrival_date": manifest.arrival_date,
		}
	)
	rows.create_consignees()
	consignees = get_bl_consignees(rows)
	existing = dict(
		frappe.get_all(
			"ICD Master BL",
			filters={
				"manifest": manifest.name,
				"m_bl_no": ("in", [row.m_bl_no for row in rows.master_bl] or [""]),
			},
			fields=["m_bl_no", "name"],
			as_list=True,
		)
	)
	all_bills = rows.master_bl
	rows.master_bl = [row for row in all_bills if row.m_bl_no not in existing]
	master_bl_names = {**existing, **create_master_bls(rows, consignees)}
	rows.master_bl = all_bills
	create_containers(rows, consignees, master_bl_names)


def update_from_reallocation(name: str):
	doc = frappe.get_doc(REALLOCATION, name)
	result = run_update(
		doc.company, doc.mrn, doc.container_no, doc.change_type, (REALLOCATION, name), doc.moved_on
	)
	if not result:
		return

	doc.update(result)
	# Container Reallocation is read-only for every role: only the TANeSW sync writes it
	doc.save(ignore_permissions=True)


def update_from_transfer(name: str, again: bool = False):
	"""Each container of an approved transfer; again for a new Manifest of the MRN, else only open rows"""

	doc = frappe.get_doc(TRANSFER, name)
	if doc.direction == "Inbound" and doc.status != TRANSFER_APPROVED:
		return

	change = TRANSFERRED_IN if doc.direction == "Inbound" else TRANSFERRED_OUT
	for row in doc.containers:
		if row.manifest_update and row.manifest_update not in OPEN_UPDATES and not again:
			continue

		result = run_update(
			doc.company, doc.mrn, row.container_no, change, (TRANSFER, name), row.transferred_on
		)
		if result:
			values = {field: result[field] for field in ("manifest", "manifest_update", "manifest_message")}
			frappe.db.set_value(row.doctype, row.name, values, update_modified=False)


def run_update(company: str, mrn: str, container_no: str, *args) -> frappe._dict | None:
	"""None while TANeSW is out: the record stays open and the next run tries again"""

	try:
		return ManifestUpdate(company, mrn, (container_no or "").strip().upper(), *args).run()
	except (TANeSWPaused, TANeSWUnreachable):
		return None
	except frappe.ValidationError:
		# one container that cannot be applied must not stop the others: it stays Failed for the retry
		log_error(
			reference_doctype="Company",
			reference_name=company,
			title=f"TANeSW manifest update failed for {container_no}",
			message=frappe.get_traceback(),
		)
		frappe.clear_messages()
		return frappe._dict(manifest_update=FAILED, manifest_message=_("See the Error Log"))


def enqueue_update(method, name: str, **kwargs):
	frappe.enqueue(
		method,
		queue="long",
		job_id=f"tanesw_manifest_update:{name}",
		deduplicate=True,
		enqueue_after_commit=True,
		name=name,
		**kwargs,
	)


def enqueue_manifest_updates():
	"""Scheduler entry: retry what is still open, on companies with the sync on"""

	since = add_days(nowdate(), -RETRY_DAYS)
	for company in get_manifest_sync_companies():
		for name in frappe.get_all(
			REALLOCATION,
			filters={"company": company, "manifest_update": ("in", OPEN_UPDATES), "modified": (">=", since)},
			pluck="name",
		):
			enqueue_update(update_from_reallocation, name)

		# a transfer skips its finished rows itself
		for name in frappe.get_all(
			TRANSFER, filters={"company": company, "modified": (">=", since)}, pluck="name"
		):
			enqueue_update(update_from_transfer, name)


def enqueue_mrn_updates(company: str, mrn: str):
	"""A Manifest submitted for an MRN takes every TANeSW change of that MRN, also those of a cancelled one"""

	if not is_manifest_sync_on(company):
		return

	filters = {"company": company, "mrn": mrn}
	for name in frappe.get_all(REALLOCATION, filters=filters, pluck="name"):
		enqueue_update(update_from_reallocation, name)

	for name in frappe.get_all(TRANSFER, filters=filters, pluck="name"):
		enqueue_update(update_from_transfer, name, again=True)


def get_moves(mrn: str) -> dict:
	"""The latest TANeSW move of each container of an MRN, by upper case container number"""

	moves = {}
	for row in frappe.get_all(
		REALLOCATION,
		filters={"mrn": mrn},
		fields=["container_no", "change_type", "new_place", "new_place_code"],
		order_by="creation desc",
	):
		moves.setdefault(
			row.container_no.upper(),
			{"change": row.change_type, "went_to": row.new_place or row.new_place_code},
		)

	for row in frappe.get_all(
		TRANSFER,
		filters={"mrn": mrn, "direction": "Outbound"},
		fields=["to_warehouse_code", "`tabContainer Transfer Detail`.container_no"],
	):
		moves.setdefault(
			(row.container_no or "").upper(), {"change": TRANSFERRED_OUT, "went_to": row.to_warehouse_code}
		)

	return moves


def get_moved_containers(icd_containers: set) -> dict:
	"""ICD Containers TANeSW moved off our allocation, by name, with their status label and destination

	A move counts once the ICD Container shows it, or as soon as a TANeSW record has it.
	"""

	containers = frappe.get_all(
		"ICD Container",
		filters={"name": ("in", list(icd_containers) or [""])},
		fields=["name", "container_no", "status", "manifest"],
	)
	mrns = {
		manifest: frappe.db.get_value("Manifest", manifest, "mrn")
		for manifest in {row.manifest for row in containers if row.manifest}
	}
	moves_by_mrn = {mrn: get_moves(mrn) for mrn in set(mrns.values()) if mrn}

	moved = {}
	for row in containers:
		move = moves_by_mrn.get(mrns.get(row.manifest), {}).get((row.container_no or "").upper(), {})
		label = ICD_CONTAINER_STATUS.get(move.get("change"))
		if row.status in ICD_CONTAINER_STATUS.values() or label:
			moved[row.name] = {
				"container_no": row.container_no,
				"label": label or row.status,
				"went_to": move.get("went_to") or _("not traced yet"),
				"is_marked": row.status in ICD_CONTAINER_STATUS.values(),
			}
	return moved


def get_unmarked_moves(manifest: str) -> list[dict]:
	"""Containers of the manifest TANeSW moved whose ICD Container does not show it yet"""

	names = frappe.get_all("ICD Container", filters={"manifest": manifest}, pluck="name")
	moves = sorted(get_moved_containers(set(names)).values(), key=lambda move: move["container_no"])
	return [
		{"container_no": move["container_no"], "label": move["label"], "went_to": move["went_to"]}
		for move in moves
		if not move["is_marked"]
	]


def get_manifest_sync_companies() -> list[str]:
	return frappe.get_all("ICD Setting", filters={"enable_tanesw_manifest_sync": 1}, pluck="company")

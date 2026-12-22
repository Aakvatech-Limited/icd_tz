"""Manifest-grained accounting dimensions.

ICD Container and ICD Master BL exist so a Purchase Order or Purchase Invoice can be
costed against a container or a bill of lading before the Container record is created
at Container Reception.
"""

import re

import frappe
from frappe.utils import cstr, now, nowdate

# Accounting Dimension fieldname is scrub(document_type)
DIMENSIONS = {"ICD Container": "icd_container", "ICD Master BL": "icd_master_bl"}

# Orders post no GL Entry, so they are checked on their own dimension fields
ORDER_DOCTYPES = ("Purchase Order", "Purchase Order Item", "Sales Order", "Sales Order Item")

# Tables the cancellation guard filters, so their dimension fields need an index
GUARDED_DOCTYPES = ("GL Entry", *ORDER_DOCTYPES)

# erpnext groups dimension fields under this section break
ACCOUNTING_SECTION = "accounting_dimensions_section"

# broadest first, the order the fields read in on a form
DIMENSION_DISPLAY_ORDER = ("manifest", "icd_master_bl", "icd_container")


def get_container_dimensions(source) -> dict:
	"""Dimension values for a charge row, read from its container_no, m_bl_no and manifest

	Resolved by data rather than by rebuilding the record name, so the ID format stays
	the autoname's business. A manifest submitted before these dimensions existed has no
	records, and its rows stay blank instead of naming something that does not resolve.
	"""

	if not source.manifest or not source.container_no:
		return {}

	values = {}
	container = frappe.db.get_value(
		"ICD Container", {"manifest": source.manifest, "container_no": source.container_no}, "name"
	)
	if container:
		values["icd_container"] = container

	if source.m_bl_no:
		master_bl = frappe.db.get_value(
			"ICD Master BL", {"manifest": source.manifest, "m_bl_no": source.m_bl_no}, "name"
		)
		if master_bl:
			values["icd_master_bl"] = master_bl

	return values


def build_dimension_name(value: str, manifest: str) -> str:
	"""The one definition of the dimension ID, MSKU1234567:2026-00042

	The manifest keeps only its numeric tail, every ICD series prefix being alphabetic.
	Bulk creation sets the name itself, so the controllers autoname through here too.
	"""

	manifest_code = re.sub(r"^\D+", "", manifest or "")
	if not manifest_code:
		frappe.throw(
			f"Manifest <b>{manifest}</b> has no numeric part, a dimension ID cannot be built from it"
		)

	return f"{value}:{manifest_code}"


def create_dimension_records(manifest_doc):
	"""One ICD Master BL per bill of lading, one ICD Container per manifested unit

	Both are written with bulk_insert. They are read-only, in_create and hook-free, their
	names are deterministic, and a manifest can carry hundreds of rows.
	"""

	consignees = get_bl_consignees(manifest_doc)
	master_bl_names = create_master_bls(manifest_doc, consignees)
	create_containers(manifest_doc, consignees, master_bl_names)


def get_bl_consignees(manifest_doc) -> dict:
	"""Consignee link value per M BL No, blank where the Consignee record is missing

	Consignee is named after consignee_name, so the manifest value is the link value.
	"""

	names = {row.consignee_name for row in manifest_doc.master_bl if row.consignee_name}
	known = get_existing_consignees(names)

	# first row wins, the same rule create_master_bls uses for every other field
	consignees = {}
	for row in manifest_doc.master_bl:
		if row.m_bl_no in consignees:
			continue

		consignees[row.m_bl_no] = known.get(get_consignee_key(row.consignee_name))

	return consignees


def get_consignee_key(name) -> str:
	"""A consignee name as the database compares it: case and spacing do not matter"""

	return " ".join(cstr(name).split()).casefold()


def get_existing_consignees(names) -> dict:
	"""Consignee records that already exist, resolved in one query: the stored name by its key

	The database finds a name whatever its case, so a manifest that spells one consignee in two
	cases, or with a line break at the end, must not create it twice.
	"""

	names = {cstr(name).strip() for name in names if cstr(name).strip()}
	if not names:
		return {}

	return {
		get_consignee_key(name): name
		for name in frappe.get_all("Consignee", filters={"name": ["in", list(names)]}, pluck="name")
	}


def create_master_bls(manifest_doc, consignees: dict) -> dict:
	"""One ICD Master BL per M BL No on the manifest, returns the name of each"""

	rows = {}
	for row in manifest_doc.master_bl:
		if not row.m_bl_no or row.m_bl_no in rows:
			continue

		rows[row.m_bl_no] = {
			"name": build_dimension_name(row.m_bl_no, manifest_doc.name),
			"m_bl_no": row.m_bl_no,
			"manifest": manifest_doc.name,
			"posting_date": nowdate(),
			"company": manifest_doc.company,
			"consignee": consignees.get(row.m_bl_no),
			"cargo_classification": row.cargo_classification,
			"number_of_containers": row.number_of_containers,
			"place_of_destination": row.place_of_destination,
			"place_of_delivery": row.place_of_delivery,
			"port_of_loading": row.port_of_loading,
			"cargo_description": row.cargo_description,
			"vessel_name": manifest_doc.vessel_name,
			"voyage_no": manifest_doc.voyage_no,
			"shipping_agent_code": row.shipping_agent_code,
			"shipping_agent_name": row.shipping_agent_name,
		}

	bulk_insert_dimension("ICD Master BL", list(rows.values()))

	return {m_bl_no: row["name"] for m_bl_no, row in rows.items()}


def create_containers(manifest_doc, consignees: dict, master_bl_names: dict):
	"""One record per manifested unit, loose cargo and vehicles included

	The HBL Container rows are deliberately left out. An LCL box carries many house bills
	but it is moved and costed once, so it gets one dimension value.
	"""

	rows = {}
	for row in manifest_doc.containers:
		if not row.container_no:
			continue

		if row.container_no in rows:
			mark_shared_container(rows[row.container_no], row)
			continue

		rows[row.container_no] = {
			"name": build_dimension_name(row.container_no, manifest_doc.name),
			"container_no": row.container_no,
			"manifest": manifest_doc.name,
			"posting_date": nowdate(),
			"company": manifest_doc.company,
			"m_bl_no": row.m_bl_no,
			# a containers row can name a bill the Master BL sheet never listed, bulk_insert
			# validates no links, so an absent bill must stay blank rather than dangle
			"master_bl": master_bl_names.get(row.m_bl_no),
			"consignee": consignees.get(row.m_bl_no),
			"type_of_container": row.type_of_container,
			"size": row.container_size,
			"freight_indicator": row.freight_indicator,
			"no_of_packages": row.no_of_packages,
			"package_unit": row.package_unit,
			"weight": row.weight,
			"weight_unit": row.weight_unit,
			"vessel_name": manifest_doc.vessel_name,
			"voyage_no": manifest_doc.voyage_no,
			"arrival_date": manifest_doc.arrival_date,
		}

	bulk_insert_dimension("ICD Container", list(rows.values()))


def bulk_insert_dimension(doctype: str, rows: list):
	"""Write the dimension records of one manifest in a single statement

	Each row is still built through new_doc, which applies the field defaults and type
	coercion that a raw insert skips: an Int column rejects the None a blank manifest
	cell gives. Duplicate names still raise, the name is the primary key.
	"""

	if not rows:
		return

	timestamp = now()
	user = frappe.session.user

	records = []
	for row in rows:
		doc = frappe.new_doc(doctype)
		doc.update(row)
		doc.owner = doc.modified_by = user
		doc.creation = doc.modified = timestamp
		records.append(doc.get_valid_dict(convert_dates_to_str=True))

	fields = list(records[0].keys())
	frappe.db.bulk_insert(doctype, fields, [[record[field] for field in fields] for record in records])


def mark_shared_container(record: dict, row):
	"""Keep one dimension record for an LCL box the manifest lists under several bills

	The record keeps the first bill, which the box's port charges are booked against,
	and leaves consignee blank, as the box belongs to no one consignee. An FCL box
	belongs to one bill, so a repeat is a manifest error.
	"""

	if not row.m_bl_no or not record["m_bl_no"] or row.m_bl_no == record["m_bl_no"]:
		return

	if row.freight_indicator != "LCL" or record["freight_indicator"] != "LCL":
		frappe.throw(
			f"Container <b>{row.container_no}</b> appears on this manifest under more than one bill of "
			f"lading, including <b>{record['m_bl_no']}</b> and <b>{row.m_bl_no}</b>."
			"<br>Only an LCL container can be shared by several bills, correct the manifest file."
		)

	record["consignee"] = None


def validate_manifest_not_in_accounts(manifest: str):
	"""Block cancellation while any accounting document still carries the manifest

	Cancelling deletes the dimension records, and frappe refuses to delete a record any
	document still links to, whatever its docstatus. So this guard counts cancelled and
	draft documents too: anything narrower reports the manifest as cancellable and then
	fails inside on_cancel with a LinkExistsError naming a GL Entry nobody can delete.
	"""

	dimension_names = get_dimension_names(manifest)
	blockers = get_referencing_vouchers(manifest, dimension_names) + get_referencing_orders(dimension_names)
	if not blockers:
		return

	document_list = ", ".join(f"<b>{doctype}: {name}</b>" for doctype, name in blockers)
	frappe.throw(
		f"Manifest <b>{manifest}</b> is still referenced by: {document_list}. "
		"<br>Remove those references first, this manifest cannot be cancelled."
	)


def get_referencing_vouchers(manifest: str, dimension_names: dict) -> list:
	"""Vouchers whose GL Entries carry this manifest, through the manifest field or a dimension

	Every posted document reaches the ledger, so GL Entry covers them all at once.
	Cancelled entries count: erpnext keeps their rows and only flags is_cancelled.
	"""

	filter_sets = get_dimension_filters("GL Entry", dimension_names)
	if frappe.db.has_column("GL Entry", "manifest"):
		filter_sets.append({"manifest": manifest})

	vouchers = set()
	for filters in filter_sets:
		vouchers.update(
			(row.voucher_type, row.voucher_no)
			for row in frappe.get_all(
				"GL Entry",
				filters=filters,
				fields=["voucher_type", "voucher_no"],
				distinct=True,
				limit=5,
			)
		)

	return sorted(vouchers)


def get_referencing_orders(dimension_names: dict) -> list:
	"""Purchase and Sales Orders carrying this manifest, at parent and item level

	Neither posts a GL Entry, and a draft order blocks the delete just as a submitted one
	does, so docstatus is not filtered.
	"""

	orders = set()
	for doctype in ORDER_DOCTYPES:
		order_doctype = doctype.removesuffix(" Item")
		name_field = "parent" if doctype.endswith(" Item") else "name"
		for filters in get_dimension_filters(doctype, dimension_names):
			orders.update(
				(order_doctype, name)
				for name in frappe.get_all(doctype, filters=filters, pluck=name_field, limit=5)
			)

	return sorted(orders)


def get_dimension_names(manifest: str) -> dict:
	"""The manifest dimension record names, keyed by accounting dimension fieldname"""

	return {
		fieldname: frappe.get_all(doctype, filters={"manifest": manifest}, pluck="name")
		for doctype, fieldname in DIMENSIONS.items()
	}


def get_dimension_filters(doctype: str, dimension_names: dict) -> list:
	"""One filter set per ICD dimension field that doctype actually carries

	The fields only exist once create_icd_accounting_dimensions has run, and until then
	nothing can reference them either.
	"""

	return [
		{fieldname: ["in", names]}
		for fieldname, names in dimension_names.items()
		if names and frappe.db.has_column(doctype, fieldname)
	]


def revoke_dimension_records(manifest: str):
	"""Drop the dimension records of a cancelled manifest, the amendment creates its own set

	ICD Container is deleted first, it links to ICD Master BL. delete_doc is kept over a
	bulk delete so a draft document still holding a record fails loudly.
	"""

	for doctype in DIMENSIONS:
		for name in frappe.get_all(doctype, filters={"manifest": manifest}, pluck="name"):
			frappe.delete_doc(doctype, name, ignore_permissions=True, delete_permanently=True)


def add_accounting_dimension(document_type: str):
	"""Ensure one dimension and a working field for it on every dimension doctype

	Safe to re-run after a migrate that stopped halfway, each doctype is checked on its own.
	"""

	from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import (
		get_doctypes_with_dimensions,
	)

	dimension, created = get_or_create_dimension(document_type)
	fixed = [
		doctype for doctype in get_doctypes_with_dimensions() if ensure_dimension_field(dimension, doctype)
	]

	action = "Added" if created else "Reconciled"
	print(
		f"{action} the {document_type} accounting dimension, field: {dimension.fieldname}; "
		f"created or repaired {len(fixed)} field(s)"
	)


def get_or_create_dimension(document_type: str) -> tuple:
	"""The Accounting Dimension for document_type, and whether it was created now

	Inserting one makes erpnext queue a job that creates the same Custom Fields. Once a
	DDL commit releases it, a worker races ensure_dimension_field and one side hits a
	duplicate Custom Field. The job is dropped, so this code is the only writer.
	"""

	dimension_name = frappe.db.get_value("Accounting Dimension", {"document_type": document_type}, "name")
	if dimension_name:
		return frappe.get_doc("Accounting Dimension", dimension_name), False

	# Commit first so the reset drops only what this insert queued
	frappe.db.commit()
	dimension = frappe.new_doc("Accounting Dimension")
	dimension.document_type = document_type
	dimension.flags.ignore_permissions = True
	dimension.insert()
	frappe.db.after_commit.reset()

	return dimension, True


def ensure_dimension_field(dimension, doctype: str) -> bool:
	"""Create the dimension field on doctype, or the column a stopped run left out

	Returns whether anything was written.
	"""

	from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import (
		make_dimension_in_accounting_doctypes,
	)

	if not frappe.db.exists("Custom Field", {"dt": doctype, "fieldname": dimension.fieldname}):
		make_dimension_in_accounting_doctypes(doc=dimension, doclist=[doctype])
		return True

	meta = frappe.get_meta(doctype)
	if meta.issingle or meta.is_virtual or frappe.db.has_column(doctype, dimension.fieldname):
		return False

	frappe.db.updatedb(doctype)
	return True

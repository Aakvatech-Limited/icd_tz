import frappe
from frappe import _
from frappe.query_builder import DocType
from frappe.utils import date_diff, get_timespan_date_range, getdate

MATCHES = "Matches"
NOT_ON_TANESW = "Not on TANeSW"
ALL = "All"
CUSTOM = "Custom"
# label, ERP date field, TANeSW date field
CHECKS = (
	("Discharge", "ship_dc_date", "discharged_on"),
	("Carry-In", "posting_date", "received_on"),
	("Gate Out", "gate_out_date", "left_icd_on"),
)


def execute(filters: dict | None = None):
	filters = frappe._dict(filters or {})
	checks = [check for check in CHECKS if filters.type in (None, ALL, check[0])]
	rows = [compare(row, checks) for row in get_receptions(filters)]
	if filters.differences_only:
		rows = [row for row in rows if row["result"] != MATCHES]

	return get_columns(), rows, None, None, get_cards(rows, checks)


def get_date_range(filters: frappe._dict) -> tuple:
	if filters.period == CUSTOM:
		return getdate(filters.from_date), getdate(filters.to_date)

	date_range = get_timespan_date_range((filters.period or "").lower())
	if not date_range:
		frappe.throw(_("Choose a Period, or Custom with From Date and To Date"))

	return tuple(getdate(value) for value in date_range)


def get_receptions(filters: frappe._dict) -> list:
	"""Submitted receptions with their TANeSW Container and the shell Container of the reception

	The period applies to the ERP date of the chosen type, to the Posting Date for All.
	"""

	reception, manifest, tanesw, container = (
		DocType("Container Reception"),
		DocType("Manifest"),
		DocType("TANeSW Container"),
		DocType("Container"),
	)
	period_field = {
		"Discharge": reception.ship_dc_date,
		"Gate Out": container.gate_out_date,
	}.get(filters.type, reception.posting_date)
	from_date, to_date = get_date_range(filters)
	query = (
		frappe.qb.from_(reception)
		.left_join(manifest)
		.on(manifest.name == reception.manifest)
		.left_join(tanesw)
		.on(
			(tanesw.company == reception.company)
			& (tanesw.mrn == manifest.mrn)
			& (tanesw.container_no == reception.container_no)
		)
		.left_join(container)
		.on((container.container_reception == reception.name) & (container.has_hbl == 0))
		.select(
			reception.name.as_("reception"),
			reception.container_no,
			reception.m_bl_no,
			manifest.mrn,
			reception.ship_dc_date,
			reception.posting_date,
			reception.icd_time_in,
			container.name.as_("container"),
			container.received_date,
			container.gate_out_date,
			tanesw.name.as_("tanesw_container"),
			tanesw.status.as_("tanesw_status"),
			tanesw.discharged_on,
			tanesw.gate_out_on,
			tanesw.received_on,
			tanesw.left_icd_on,
		)
		.where(
			(reception.company == filters.company)
			& (reception.docstatus == 1)
			& (period_field[from_date:to_date])
		)
		.orderby(period_field, order=frappe.qb.desc)
	)
	if filters.m_bl_no:
		query = query.where(reception.m_bl_no == filters.m_bl_no.strip())

	return query.run(as_dict=True)


def compare(row: dict, checks: list) -> dict:
	"""Days the ERP date is after the TANeSW date, for each chosen check where both dates are set"""

	if not row.tanesw_container:
		return {**row, "result": NOT_ON_TANESW}

	differences, missing = [], []
	for label, erp_field, tanesw_field in checks:
		erp_date, tanesw_date = row[erp_field], row[tanesw_field]
		days = date_diff(erp_date, getdate(tanesw_date)) if erp_date and tanesw_date else None
		row[f"{erp_field}_days_off"] = days
		if days:
			differences.append(label)
		elif bool(erp_date) != bool(tanesw_date):
			missing.append(label)

	results = [
		f"{title}: {', '.join(labels)}"
		for title, labels in (("Differs", differences), ("Missing", missing))
		if labels
	]
	return {**row, "result": "; ".join(results) or MATCHES}


def get_columns() -> list[dict]:
	def column(fieldname, label, fieldtype="Data", width=110, **kwargs):
		return {"fieldname": fieldname, "label": _(label), "fieldtype": fieldtype, "width": width, **kwargs}

	return [
		column("reception", "Container Reception", "Link", 140, options="Container Reception"),
		column("container_no", "Container No", width=120),
		column("result", "Result", width=220),
		column("ship_dc_date", "Ship D/C Date", "Date"),
		column("discharged_on", "TANeSW Discharged", "Datetime", 150),
		column("ship_dc_date_days_off", "Discharge Days Off", "Int", 90),
		column("gate_out_on", "TANeSW Port Gate Out", "Datetime", 150),
		column("posting_date", "Posting Date", "Date"),
		column("icd_time_in", "ICD Time In", "Time", 90),
		column("received_on", "TANeSW Carry-In", "Datetime", 150),
		column("posting_date_days_off", "Carry-In Days Off", "Int", 90),
		column("received_date", "Received Date", "Date"),
		column("gate_out_date", "Gate Out", "Date"),
		column("left_icd_on", "TANeSW Left ICD", "Datetime", 150),
		column("gate_out_date_days_off", "Gate Out Days Off", "Int", 90),
		column("container", "Container", "Link", 120, options="Container"),
		column("tanesw_container", "TANeSW Container", "Link", 130, options="TANeSW Container"),
		column("tanesw_status", "TANeSW Status", width=130),
		column("mrn", "MRN", width=120),
		column("m_bl_no", "M B/L No", width=130),
	]


def get_cards(rows: list[dict], checks: list) -> list[dict]:
	def card(label, value, indicator):
		return {"label": _(label), "value": value, "indicator": indicator, "datatype": "Int"}

	def count_differing(label):
		return sum(1 for row in rows if label in row["result"])

	return [
		card("Receptions", len(rows), "blue"),
		card("Matches", sum(1 for row in rows if row["result"] == MATCHES), "green"),
		*(card(f"{label} Mismatch", count_differing(label), "orange") for label, *__ in checks),
		card(NOT_ON_TANESW, sum(1 for row in rows if row["result"] == NOT_ON_TANESW), "gray"),
	]

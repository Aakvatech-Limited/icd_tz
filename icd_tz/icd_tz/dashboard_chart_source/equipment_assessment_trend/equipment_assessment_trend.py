from collections import Counter

import frappe
from frappe import _
from frappe.utils import add_months, get_first_day, get_last_day, getdate, today


@frappe.whitelist()
def get_data(filters: str | dict | None = None, **kwargs) -> dict:
	"""Aggregate only receptions the requesting user can read. Do not share cached results."""
	frappe.has_permission("Container Reception", "read", throw=True)
	filters = frappe._dict(frappe.parse_json(filters) or {})
	until = getdate(filters.to_date or today())
	since = getdate(filters.from_date or get_first_day(add_months(until, -5)))
	if since > until or until > get_last_day(add_months(get_first_day(since), 11)):
		frappe.throw(_("Select a valid range of up to 12 calendar months."))

	reception_filters = {"docstatus": 1, "posting_date": ["between", [since, until]]}
	if filters.company:
		frappe.get_doc("Company", filters.company).check_permission("read")
		reception_filters["company"] = filters.company

	months = []
	month = get_first_day(since)
	while month <= until:
		months.append(month.strftime("%Y-%m"))
		month = add_months(month, 1)

	datasets = []
	for name, conditions in (
		(_("Completed assessments"), {"equipment_condition_completed": 1}),
		(
			_("Mandatory assessments waived"),
			{"equipment_condition_policy": "Mandatory", "equipment_condition_required": 0},
		),
		(_("Receptions with recorded defects"), {"equipment_defect_count": [">", 0]}),
	):
		totals = Counter()
		for row in frappe.get_list(
			"Container Reception",
			filters={**reception_filters, **conditions},
			fields=["posting_date", {"count": "name", "as": "receptions"}],
			group_by="posting_date",
			order_by="posting_date",
			page_length=370,
		):
			totals[getdate(row.posting_date).strftime("%Y-%m")] += row.receptions
		datasets.append({"name": name, "values": [totals[month] for month in months]})
	return {"labels": months, "datasets": datasets}

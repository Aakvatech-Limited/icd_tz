import frappe
from frappe import _
from frappe.utils import add_days, date_diff, flt, getdate

from icd_tz.tanesw.api.container import get_cargo_types

LOCAL, TRANSIT = "Local", "Transit"
LOOKBACK_DAYS = 120
AT_PORT = ("Not Discharged", "At Terminal", "In Transit")


def execute(filters: dict | None = None):
	filters = frappe._dict(filters or {})
	summary = TANeSWSummary(filters.company, getdate(filters.from_date), getdate(filters.to_date))
	rows = summary.get_rows()
	return get_columns(), rows, None, summary.get_chart(), get_cards(rows)


def get_columns() -> list[dict]:
	return [
		{"fieldname": "section", "label": _("Section"), "fieldtype": "Data", "width": 170},
		{"fieldname": "measure", "label": _("Measure"), "fieldtype": "Data", "width": 280},
		{"fieldname": "total", "label": _("Total"), "fieldtype": "Float", "precision": 1, "width": 100},
		{"fieldname": "local", "label": _("Local"), "fieldtype": "Float", "precision": 1, "width": 100},
		{"fieldname": "transit", "label": _("Transit"), "fieldtype": "Float", "precision": 1, "width": 100},
	]


def split(rows: list) -> dict:
	"""Container counts, Local and Transit by the cargo type the tracker set"""

	return {
		"total": len(rows),
		"local": sum(1 for row in rows if row.cargo_type == LOCAL),
		"transit": sum(1 for row in rows if row.cargo_type == TRANSIT),
	}


def is_between(value, start, end) -> bool:
	return bool(value) and start <= getdate(value) <= end


class TANeSWSummary:
	"""TANeSW activity of one company for a date range, Local and Transit"""

	def __init__(self, company: str, from_date, to_date):
		self.company = company
		self.start, self.end = sorted((from_date, to_date))
		self.containers = self.get_containers()

	def get_containers(self) -> list:
		"""Arrived within the lookback days before the range, or still at the port"""

		return frappe.get_all(
			"TANeSW Container",
			filters={"company": self.company},
			or_filters={
				"arrival_date": (">=", add_days(self.start, -LOOKBACK_DAYS)),
				"status": ("in", AT_PORT),
			},
			fields=[
				"arrival_date",
				"status",
				"cargo_type",
				"declared_on",
				"received_on",
				"left_icd_on",
				"diverted_on",
				"port_days",
				"port_storage_charge",
			],
		)

	def pick(self, field: str) -> list:
		return [row for row in self.containers if is_between(row.get(field), self.start, self.end)]

	@property
	def at_port(self) -> list:
		return [row for row in self.containers if row.status == "At Terminal"]

	def get_rows(self) -> list[dict]:
		movement, port, attention = _("Movement in the Period"), _("At the Port Now"), _("Needs Attention")
		at_port = self.at_port
		allocated, received = self.pick("arrival_date"), self.pick("received_on")
		return [
			{"section": movement, "measure": _("Allocated (vessel arrived)"), **split(allocated)},
			{"section": movement, "measure": _("Received at our ICD"), **split(received)},
			{"section": movement, "measure": _("Left our ICD (TANeSW)"), **split(self.pick("left_icd_on"))},
			{"section": movement, "measure": _("Left our ICD (ERP Gate Out)"), **self.get_erp_gate_outs()},
			{
				"section": movement,
				"measure": _("Diverted to another ICD"),
				**split([row for row in self.pick("diverted_on") if row.status == "Diverted"]),
			},
			{"section": port, "measure": _("Still at the port"), **split(at_port)},
			{
				"section": port,
				"measure": _("Over free days"),
				**split([row for row in at_port if row.port_storage_charge in ("Single", "Double")]),
			},
			{"section": port, "measure": _("Average days at the port"), **get_average_port_days(at_port)},
			{
				"section": attention,
				"measure": _("Landed, not declared"),
				**split([row for row in at_port if not row.declared_on]),
			},
			{
				"section": attention,
				"measure": _("Declared, not gated out"),
				**split([row for row in at_port if row.declared_on]),
			},
		]

	def get_erp_gate_outs(self) -> dict:
		"""Every box that left by a submitted Gate Pass in the range, tracked by TANeSW or not, once per box"""

		filters = {
			"company": self.company,
			"docstatus": 1,
			"gate_out_date": ("between", [self.start, self.end]),
		}
		if frappe.db.has_column("Gate Pass", "workflow_state"):
			filters["workflow_state"] = "Gate Out Confirmed"

		boxes = {}
		for row in frappe.get_all(
			"Gate Pass", filters=filters, fields=["manifest", "container_no", "m_bl_no"]
		):
			boxes.setdefault((row.manifest, row.container_no), row.m_bl_no)

		cargo_types = get_cargo_types(self.company, set(boxes.values()))
		return split([frappe._dict(cargo_type=cargo_types.get(bill)) for bill in boxes.values()])

	def get_chart(self) -> dict | None:
		received = self.pick("received_on")
		if not received:
			return None

		days = [add_days(self.start, offset) for offset in range(date_diff(self.end, self.start) + 1)]
		return {
			"data": {
				"labels": [day.strftime("%d %b") for day in days],
				"datasets": [
					{
						"name": _(cargo_type),
						"values": [
							sum(
								1
								for row in received
								if row.cargo_type == cargo_type and getdate(row.received_on) == day
							)
							for day in days
						],
					}
					for cargo_type in (LOCAL, TRANSIT)
				],
			},
			"type": "bar",
			"barOptions": {"stacked": 1},
		}


def get_average_port_days(rows: list) -> dict:
	def average(selected: list) -> float:
		return round(sum(flt(row.port_days) for row in selected) / len(selected), 1) if selected else 0

	return {
		"total": average(rows),
		"local": average([row for row in rows if row.cargo_type == LOCAL]),
		"transit": average([row for row in rows if row.cargo_type == TRANSIT]),
	}


def get_cards(summary_rows: list[dict]) -> list[dict]:
	rows = {row["measure"]: row for row in summary_rows}
	over = rows[_("Over free days")]["total"]
	average = rows[_("Average days at the port")]
	return [
		*(
			{"label": measure, "value": rows[measure]["total"], "datatype": "Int"}
			for measure in (_("Allocated (vessel arrived)"), _("Received at our ICD"))
		),
		{
			"label": _("Left our ICD (ERP Gate Out)"),
			"value": rows[_("Left our ICD (ERP Gate Out)")]["total"],
			"datatype": "Int",
		},
		{
			"label": _("Over Free Days"),
			"value": over,
			"datatype": "Int",
			"indicator": "Red" if over else "Green",
		},
		{"label": _("Avg Days at Port: Local"), "value": average["local"], "datatype": "Float"},
		{"label": _("Avg Days at Port: Transit"), "value": average["transit"], "datatype": "Float"},
	]

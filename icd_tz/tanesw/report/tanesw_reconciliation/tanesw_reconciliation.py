import frappe
from frappe import _
from frappe.query_builder import DocType
from frappe.utils import add_days, cint, flt, get_datetime, now_datetime, nowdate, time_diff_in_hours

from icd_tz.tanesw.api.container import get_tracked_vessel_allocations

NOT_IN_ERP = "Delivered on TANeSW (Not in ERP)"
LEAKAGE = "Delivered Unbilled (Leakage)"
UNPAID = "Delivered Invoiced Unpaid"
DIVERTED = "Diverted to Other ICD"
BORDER = "Diverted Transit (Border)"
GHOST = "Ghost Yard Arrival"
PENDING = "Pending Submit"
STRANDED = "Stranded at Port"
NOT_ON_TANESW = "Not on TANeSW"
GHOST_GRACE_HOURS = 12
LOOKBACK_DAYS = 120
BORDER_WORDS = ("BORDER", "TUNDUMA", "MUTUKULA")
UNPAID_TOLERANCE = 0.5


def execute(filters: dict | None = None):
	filters = frappe._dict(filters or {})
	rows = Reconciliation(filters.company).get_rows()
	if filters.anomaly:
		rows = [row for row in rows if row["anomaly"] == filters.anomaly]

	return get_columns(), rows


def get_columns() -> list[dict]:
	return [
		{"fieldname": "anomaly", "label": _("Anomaly"), "fieldtype": "Data", "width": 220},
		{"fieldname": "container_no", "label": _("Container No"), "fieldtype": "Data", "width": 130},
		{"fieldname": "mrn", "label": _("MRN"), "fieldtype": "Data", "width": 130},
		{"fieldname": "bl_no", "label": _("B/L No"), "fieldtype": "Data", "width": 130},
		{"fieldname": "tanesw_status", "label": _("TANeSW Status"), "fieldtype": "Data", "width": 130},
		{"fieldname": "event_on", "label": _("Event On"), "fieldtype": "Datetime", "width": 150},
		{"fieldname": "erp_status", "label": _("ERP Status"), "fieldtype": "Data", "width": 130},
		{
			"fieldname": "container",
			"label": _("Container"),
			"fieldtype": "Link",
			"options": "Container",
			"width": 120,
		},
		{
			"fieldname": "reception",
			"label": _("Container Reception"),
			"fieldtype": "Link",
			"options": "Container Reception",
			"width": 130,
		},
		{
			"fieldname": "invoice",
			"label": _("Sales Invoice"),
			"fieldtype": "Link",
			"options": "Sales Invoice",
			"width": 130,
		},
		{"fieldname": "outstanding", "label": _("Outstanding"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "action", "label": _("Action Required"), "fieldtype": "Data", "width": 400},
	]


class Reconciliation:
	"""Missing, late and unmatched records between TANeSW Container and the ERP of one company, read-only"""

	def __init__(self, company: str):
		self.company = company
		self.now = now_datetime()

	def get_rows(self) -> list[dict]:
		tracked = self.get_tracked_containers()
		erp = self.get_erp_records(tracked)
		rows = [
			row
			for container in tracked
			if (row := classify(container, erp.get((container.mrn, container.container_no)), self.now))
		]
		return rows + self.get_delivered_unpaid() + self.get_not_on_tanesw()

	def get_tracked_containers(self) -> list:
		"""Still tracked, or synced within the lookback days"""

		return frappe.get_all(
			"TANeSW Container",
			filters={"company": self.company},
			or_filters={
				"tracking_complete": 0,
				"last_synced": (">=", add_days(nowdate(), -LOOKBACK_DAYS)),
			},
			fields=[
				"container_no",
				"mrn",
				"bl_no",
				"status",
				"received_on",
				"left_icd_on",
				"diverted_to",
				"diverted_on",
				"discharged_on",
				"port_days",
				"free_days",
				"port_storage_charge",
			],
		)

	def get_erp_records(self, tracked: list) -> dict:
		"""(MRN, container no) to the ERP Container, receptions and invoices, read in one query each"""

		manifests = frappe.get_all(
			"Manifest",
			filters={
				"company": self.company,
				"docstatus": 1,
				"mrn": ("in", list({row.mrn for row in tracked}) or [""]),
			},
			fields=["name", "mrn"],
		)
		mrn_of = {row.name: row.mrn for row in manifests}
		numbers = list({row.container_no for row in tracked}) or [""]
		manifest_filter = ("in", list(mrn_of) or [""])
		erp = {}
		for row in frappe.get_all(
			"Container",
			filters={"manifest": manifest_filter, "container_no": ("in", numbers)},
			fields=["name", "container_no", "manifest", "status", "has_hbl", "is_empty_container"],
			order_by="has_hbl asc",
		):
			# the shell (no House B/L) row comes first; House B/L rows of LCL cargo carry their own invoices
			record = erp.setdefault((mrn_of[row.manifest], row.container_no), {"container": row, "names": []})
			record["names"].append(row.name)

		for row in frappe.get_all(
			"Container Reception",
			filters={"manifest": manifest_filter, "container_no": ("in", numbers), "docstatus": ("<", 2)},
			fields=["name", "container_no", "manifest", "docstatus"],
		):
			record = erp.setdefault((mrn_of[row.manifest], row.container_no), {})
			record["submitted_reception" if row.docstatus == 1 else "draft_reception"] = row.name

		self.add_invoices(erp)
		return erp

	def add_invoices(self, erp: dict):
		by_container = {name: record for record in erp.values() for name in record.get("names", [])}
		if not by_container:
			return

		invoice, item = DocType("Sales Invoice"), DocType("Sales Invoice Item")
		rows = (
			frappe.qb.from_(invoice)
			.join(item)
			.on(item.parent == invoice.name)
			.select(item.container_id, invoice.name, invoice.outstanding_amount)
			.where(
				(invoice.company == self.company)
				& (invoice.docstatus == 1)
				& (invoice.is_return == 0)
				& (item.container_id.isin(list(by_container)))
			)
			.distinct()
			.run(as_dict=True)
		)
		for row in rows:
			record = by_container[row.container_id]
			record.setdefault("invoice", row.name)
			record["outstanding"] = flt(record.get("outstanding")) + flt(row.outstanding_amount)

	def get_delivered_unpaid(self) -> list[dict]:
		"""ERP Delivered containers with an invoice still outstanding, posted within the lookback days"""

		invoice, item, container, manifest = (
			DocType("Sales Invoice"),
			DocType("Sales Invoice Item"),
			DocType("Container"),
			DocType("Manifest"),
		)
		rows = (
			frappe.qb.from_(invoice)
			.join(item)
			.on(item.parent == invoice.name)
			.join(container)
			.on(container.name == item.container_id)
			.left_join(manifest)
			.on(manifest.name == container.manifest)
			.select(
				container.name.as_("container"),
				container.container_no,
				container.m_bl_no,
				container.gate_out_date,
				manifest.mrn,
				invoice.name.as_("invoice"),
				invoice.outstanding_amount,
			)
			.where(
				(invoice.company == self.company)
				& (invoice.docstatus == 1)
				& (invoice.is_return == 0)
				& (invoice.outstanding_amount > UNPAID_TOLERANCE)
				& (invoice.posting_date >= add_days(nowdate(), -LOOKBACK_DAYS))
				& (container.status == "Delivered")
			)
			.distinct()
			.run(as_dict=True)
		)
		return [
			{
				"anomaly": UNPAID,
				"container_no": row.container_no,
				"mrn": row.mrn,
				"bl_no": row.m_bl_no,
				"event_on": row.gate_out_date,
				"erp_status": "Delivered",
				"container": row.container,
				"invoice": row.invoice,
				"outstanding": flt(row.outstanding_amount),
				"action": _(
					"Delivered in the ERP with invoice {0} unpaid. Collect, or record the waiver."
				).format(row.invoice),
			}
			for row in rows
		]

	def get_not_on_tanesw(self) -> list[dict]:
		"""Submitted receptions of vessels we track that TANeSW never showed on our B/Ls"""

		mrns = [allocation.mrn for allocation in get_tracked_vessel_allocations(self.company)]
		if not mrns:
			return []

		reception, manifest, tanesw = (
			DocType("Container Reception"),
			DocType("Manifest"),
			DocType("TANeSW Container"),
		)
		rows = (
			frappe.qb.from_(reception)
			.join(manifest)
			.on(manifest.name == reception.manifest)
			.left_join(tanesw)
			.on(
				(tanesw.company == self.company)
				& (tanesw.mrn == manifest.mrn)
				& (tanesw.container_no == reception.container_no)
			)
			.select(
				reception.name,
				reception.container_no,
				reception.m_bl_no,
				reception.received_date,
				manifest.mrn,
			)
			.where(
				(reception.company == self.company)
				& (reception.docstatus == 1)
				& (manifest.mrn.isin(mrns))
				& tanesw.name.isnull()
			)
			.run(as_dict=True)
		)
		return [
			{
				"anomaly": NOT_ON_TANESW,
				"container_no": row.container_no,
				"mrn": row.mrn,
				"bl_no": row.m_bl_no,
				"event_on": row.received_date,
				"erp_status": "Received",
				"reception": row.name,
				"action": _(
					"Received in the ERP but not on our TANeSW B/Ls. Check the MRN and container number."
				),
			}
			for row in rows
		]


def classify(container, erp: dict | None, now) -> dict | None:
	"""The anomaly of one TANeSW Container against its ERP records, or None when both agree"""

	erp = erp or {}
	erp_container = erp.get("container")
	row = {
		"container_no": container.container_no,
		"mrn": container.mrn,
		"bl_no": container.bl_no,
		"tanesw_status": container.status,
		"erp_status": erp_container.status if erp_container else _("Not in ERP"),
		"container": erp_container.name if erp_container else None,
		"reception": erp.get("submitted_reception") or erp.get("draft_reception"),
		"invoice": erp.get("invoice"),
		"outstanding": flt(erp.get("outstanding")),
	}
	if container.status == "Diverted":
		return {**row, **get_diversion(container)}

	if container.left_icd_on:
		if erp_container and erp_container.status == "Delivered":
			return None

		return {**row, "event_on": container.left_icd_on, **get_exit_anomaly(erp)}

	if container.status == "Received at ICD" and container.received_on:
		return get_yard_anomaly(row, container, erp, now)

	if container.status in ("At Terminal", "In Transit") and container.port_storage_charge in (
		"Single",
		"Double",
	):
		return {
			**row,
			"anomaly": STRANDED,
			"event_on": container.discharged_on,
			"action": _(
				"At the port {0} days, past the {1} free days: port storage is charged at the {2} rate."
			).format(container.port_days, container.free_days, container.port_storage_charge),
		}

	return None


def get_diversion(container) -> dict:
	place = container.diverted_to or _("another ICD")
	is_border = any(word in place.upper() for word in BORDER_WORDS)
	return {
		"anomaly": BORDER if is_border else DIVERTED,
		"event_on": container.diverted_on,
		"action": _("Carried in at {0} on TANeSW: exclude from our backlog.").format(place),
	}


def get_exit_anomaly(erp: dict) -> dict:
	"""Left our ICD on TANeSW while the ERP Container is not Delivered"""

	erp_container = erp.get("container")
	if not erp_container:
		return {
			"anomaly": NOT_IN_ERP,
			"action": _("Left our ICD on TANeSW but no Container exists in the ERP."),
		}

	if cint(erp_container.is_empty_container):
		return {"anomaly": NOT_IN_ERP, "action": _("Empty container left on TANeSW: create the Gate Pass.")}

	if not erp.get("invoice"):
		return {"anomaly": LEAKAGE, "action": _("Left our ICD on TANeSW with no submitted Sales Invoice.")}

	if flt(erp.get("outstanding")) > UNPAID_TOLERANCE:
		return {"anomaly": UNPAID, "action": _("Left our ICD on TANeSW with its invoice outstanding.")}

	return {"anomaly": NOT_IN_ERP, "action": _("Left our ICD on TANeSW and paid: create the Gate Pass.")}


def get_yard_anomaly(row: dict, container, erp: dict, now) -> dict | None:
	"""In our yard on TANeSW past the grace hours without a submitted Container Reception"""

	hours = time_diff_in_hours(now, get_datetime(container.received_on))
	if hours < GHOST_GRACE_HOURS or erp.get("submitted_reception"):
		return None

	if erp.get("draft_reception"):
		anomaly, action = PENDING, _("In our yard on TANeSW for {0} hours: submit the draft reception.")
	else:
		anomaly, action = GHOST, _("In our yard on TANeSW for {0} hours with no Container Reception.")

	return {**row, "anomaly": anomaly, "event_on": container.received_on, "action": action.format(int(hours))}

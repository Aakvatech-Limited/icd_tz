import frappe
from frappe import _
from frappe.utils import cint, get_datetime, getdate, nowdate

WARN = "Warn"


def warn_reception_date(doc):
	"""Container Reception validate: tell the clerk when TANeSW shows the carry-in on another day

	Storage counts from the Posting Date, so a reception typed in days after the truck came in gives
	free days the customer never had. It only warns: the clerk decides, nothing is changed.
	"""

	if doc.docstatus == 2 or not (doc.company and doc.manifest and doc.container_no):
		return

	settings = frappe.db.get_value(
		"ICD Setting",
		{"company": doc.company},
		["enable_tanesw_reception_date_check", "tanesw_reception_date_mode"],
		as_dict=True,
	)
	if not settings or not cint(settings.enable_tanesw_reception_date_check):
		return

	if settings.tanesw_reception_date_mode != WARN:
		return

	carried_in = get_carried_in(doc)
	posting_date = getdate(doc.posting_date or nowdate())
	if not carried_in or carried_in.date() == posting_date:
		return

	frappe.msgprint(
		_(
			"TANeSW shows container {0} carried in on {1} at {2}, but the Posting Date is {3}. "
			"Storage counts from the Posting Date, so check it before submitting."
		).format(
			frappe.bold(doc.container_no),
			frappe.bold(carried_in.date()),
			carried_in.strftime("%H:%M"),
			frappe.bold(posting_date),
		),
		title=_("Reception Date Differs from TANeSW"),
		indicator="orange",
	)


def get_carried_in(doc):
	"""The TANeSW carry-in at our ICD of this container on the reception's manifest, if synced"""

	mrn = frappe.db.get_value("Manifest", doc.manifest, "mrn")
	if not mrn:
		return None

	carried_in = frappe.db.get_value(
		"TANeSW Container",
		{
			"company": doc.company,
			"mrn": mrn,
			"container_no": doc.container_no,
			"received_on": ("is", "set"),
		},
		"received_on",
		order_by="received_on desc",
	)
	if not carried_in:
		return None

	carried_in = get_datetime(carried_in)
	# a carry-in before discharge belongs to an earlier visit of the container
	if doc.ship_dc_date and carried_in.date() < getdate(doc.ship_dc_date):
		return None

	return carried_in

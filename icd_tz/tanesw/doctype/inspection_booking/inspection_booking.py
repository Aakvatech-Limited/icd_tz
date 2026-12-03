import frappe
from frappe.model.document import Document
from frappe.utils import cint


class InspectionBooking(Document):
	def validate(self):
		self.send_alerts = cint(
			frappe.db.get_value("ICD Setting", {"company": self.company}, "enable_tanesw_inspection_alerts")
		)


def on_doctype_update():
	frappe.db.add_unique(
		"Inspection Booking", ["company", "tansad_no"], constraint_name="unique_inspection_booking_key"
	)

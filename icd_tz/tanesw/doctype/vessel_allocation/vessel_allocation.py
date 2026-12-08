import frappe
from frappe.model.document import Document
from frappe.utils import cint


class VesselAllocation(Document):
	def validate(self):
		self.available_count = max(cint(self.landed_count) - cint(self.declared_count), 0)
		# Notification conditions cannot read the ICD Setting, so the switch of the company is kept here
		self.send_alerts = cint(
			frappe.db.get_value("ICD Setting", {"company": self.company}, "enable_tanesw_allocation_alerts")
		)


def on_doctype_update():
	frappe.db.add_unique(
		"Vessel Allocation", ["company", "mrn"], constraint_name="unique_vessel_allocation_key"
	)

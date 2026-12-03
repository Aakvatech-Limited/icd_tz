import frappe
from frappe.model.document import Document
from frappe.utils import cint


class VesselAllocation(Document):
	def validate(self):
		self.available_count = max(cint(self.landed_count) - cint(self.declared_count), 0)
		self.send_alerts = is_allocation_alerts_on(self.company)


def is_allocation_alerts_on(company: str) -> int:
	"""Notification conditions cannot read the ICD Setting, so each alerting record copies this switch"""

	return cint(frappe.db.get_value("ICD Setting", {"company": company}, "enable_tanesw_allocation_alerts"))


def on_doctype_update():
	frappe.db.add_unique(
		"Vessel Allocation", ["company", "mrn"], constraint_name="unique_vessel_allocation_key"
	)

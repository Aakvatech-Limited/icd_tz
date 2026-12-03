import frappe
from frappe.model.document import Document
from frappe.utils import cint


class StrippingSchedule(Document):
	def validate(self):
		self.send_alerts = is_stripping_alerts_on(self.company)


def is_stripping_alerts_on(company: str) -> int:
	"""Notification conditions cannot read the ICD Setting, so each schedule row copies this switch"""

	return cint(frappe.db.get_value("ICD Setting", {"company": company}, "enable_tanesw_stripping_alerts"))


def on_doctype_update():
	frappe.db.add_unique(
		"Stripping Schedule", ["company", "crn"], constraint_name="unique_stripping_schedule_key"
	)

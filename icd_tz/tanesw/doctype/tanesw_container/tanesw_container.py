import frappe
from frappe.model.document import Document


class TANeSWContainer(Document):
	pass


def on_doctype_update():
	frappe.db.add_unique(
		"TANeSW Container", ["company", "mrn", "container_no"], constraint_name="unique_tanesw_container_key"
	)

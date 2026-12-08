import frappe
from frappe.model.document import Document


class ContainerAllocation(Document):
	pass


def on_doctype_update():
	frappe.db.add_unique(
		"Container Allocation",
		["company", "declaration_no"],
		constraint_name="unique_container_allocation_key",
	)

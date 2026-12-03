import frappe
from frappe.model.document import Document


class ContainerTransfer(Document):
	"""A Simple Transfer between our ICD and another ICD, read from TANeSW: the ICD never files one"""


def on_doctype_update():
	frappe.db.add_unique(
		"Container Transfer",
		["company", "declaration_no"],
		constraint_name="unique_container_transfer_key",
	)

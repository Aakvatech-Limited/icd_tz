import frappe
from frappe.model.document import Document


class CustomsDeclaration(Document):
	pass


def on_doctype_update():
	frappe.db.add_unique(
		"Customs Declaration", ["company", "tansad_no"], constraint_name="unique_customs_declaration_key"
	)

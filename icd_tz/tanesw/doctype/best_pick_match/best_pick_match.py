import frappe
from frappe.model.document import Document


class BestPickMatch(Document):
	pass


def on_doctype_update():
	frappe.db.add_unique(
		"Best Pick Match",
		["company", "carry_in_base_no", "container_no"],
		constraint_name="unique_best_pick_match_key",
	)

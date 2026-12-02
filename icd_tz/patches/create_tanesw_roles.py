import frappe

from icd_tz.tanesw.permissions import TANESW_USER


def execute():
	if not frappe.db.exists("Role", TANESW_USER):
		frappe.get_doc({"doctype": "Role", "role_name": TANESW_USER, "desk_access": 1}).insert()

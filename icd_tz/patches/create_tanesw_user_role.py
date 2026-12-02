import frappe

TANESW_USER_ROLE = "TANeSW User"


def execute():
	"""Create the TANeSW User role and set it on every ICD Setting that has no TANeSW role yet"""

	if not frappe.db.exists("Role", TANESW_USER_ROLE):
		frappe.get_doc({"doctype": "Role", "role_name": TANESW_USER_ROLE, "desk_access": 1}).insert()

	frappe.db.set_value(
		"ICD Setting", {"tanesw_user_role": ("is", "not set")}, "tanesw_user_role", TANESW_USER_ROLE
	)

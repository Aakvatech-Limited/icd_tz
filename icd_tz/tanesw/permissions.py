import frappe
from frappe import _

TANESW_USER = "TANeSW User"
TANESW_MANAGER = "TANeSW Manager"
TANESW_ROLES = (TANESW_USER, TANESW_MANAGER, "System Manager")


def check_tanesw_access():
	"""Raise PermissionError unless the user holds a TANeSW role

	Whitelisted TANeSW methods call this first, then act as the user, with DocType permissions applied.
	Not frappe.only_for, which lets every user through while tests run.
	"""

	if frappe.session.user == "Administrator" or set(TANESW_ROLES) & set(frappe.get_roles()):
		return

	frappe.throw(
		_("Only users with the {0} or {1} role can use TANeSW").format(
			frappe.bold(_(TANESW_USER)), frappe.bold(_(TANESW_MANAGER))
		),
		frappe.PermissionError,
		title=_("Not Permitted"),
	)

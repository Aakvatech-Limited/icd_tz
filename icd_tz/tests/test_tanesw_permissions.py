import frappe
from frappe.tests.utils import FrappeTestCase

from icd_tz.tanesw.permissions import TANESW_MANAGER, TANESW_USER, check_tanesw_access
from icd_tz.tests.utils import get_test_icd_setting

TEST_USER = "tanesw-permissions@example.com"


class TestTANeSWPermissions(FrappeTestCase):
	def setUp(self):
		self.settings = get_test_icd_setting()
		if not frappe.db.exists("User", TEST_USER):
			frappe.get_doc(
				{"doctype": "User", "email": TEST_USER, "first_name": "TANeSW", "send_welcome_email": 0}
			).insert(ignore_permissions=True)

		self.user = frappe.get_doc("User", TEST_USER)
		self.user.remove_roles(*frappe.get_roles(TEST_USER))

	def tearDown(self):
		frappe.set_user("Administrator")

	def as_user_with(self, *roles: str):
		self.user.add_roles(*roles)
		frappe.set_user(TEST_USER)

	def test_roles_are_shipped(self):
		for role in (TANESW_USER, TANESW_MANAGER):
			self.assertTrue(frappe.db.exists("Role", role), role)

	def test_user_without_tanesw_role_is_refused(self):
		frappe.set_user(TEST_USER)

		self.assertRaises(frappe.PermissionError, check_tanesw_access)

	def test_tanesw_user_passes_the_access_check(self):
		self.as_user_with(TANESW_USER)

		check_tanesw_access()

	def test_tanesw_user_cannot_read_icd_setting(self):
		self.as_user_with(TANESW_USER)

		self.assertFalse(frappe.has_permission("ICD Setting", "read", self.settings.name))

	def test_tanesw_manager_edits_only_the_tanesw_fields(self):
		self.as_user_with(TANESW_MANAGER)
		settings = frappe.get_doc("ICD Setting", self.settings.name)

		self.assertTrue(settings.has_permlevel_access_to("tanesw_base_url", permission_type="write"))
		self.assertFalse(settings.has_permlevel_access_to("gate_pass_expiry_hours", permission_type="write"))
		self.assertFalse(frappe.has_permission("ICD Setting", "write", settings.name))

	def test_tanesw_password_is_hidden_from_other_setting_readers(self):
		meta = frappe.get_meta("ICD Setting")

		self.assertEqual(meta.get_field("tanesw_password").permlevel, 1)
		self.assertEqual(meta.get_field("tanesw_terminal_ports").permlevel, 1)

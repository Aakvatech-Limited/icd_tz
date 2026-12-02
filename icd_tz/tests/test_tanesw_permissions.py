import frappe
from frappe.tests.utils import FrappeTestCase

from icd_tz.patches.create_tanesw_user_role import TANESW_USER_ROLE
from icd_tz.patches.create_tanesw_user_role import execute as create_tanesw_user_role
from icd_tz.tanesw.api.client import TANeSWClient
from icd_tz.tests.utils import get_test_company, get_test_icd_setting, set_test_icd_setting

TEST_USER = "tanesw-permissions@example.com"
CUSTOM_ROLE = "_Test TANeSW Clerk"


class TestTANeSWPermissions(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		self.settings = get_test_icd_setting()
		for role in (TANESW_USER_ROLE, CUSTOM_ROLE):
			if not frappe.db.exists("Role", role):
				frappe.get_doc({"doctype": "Role", "role_name": role}).insert()

		if not frappe.db.exists("User", TEST_USER):
			frappe.get_doc(
				{"doctype": "User", "email": TEST_USER, "first_name": "TANeSW", "send_welcome_email": 0}
			).insert()

		self.user = frappe.get_doc("User", TEST_USER)
		self.user.remove_roles(*frappe.get_roles(TEST_USER))
		set_test_icd_setting({"tanesw_user_role": TANESW_USER_ROLE}, self.company)

	def tearDown(self):
		frappe.set_user("Administrator")

	def as_user_with(self, *roles: str):
		self.user.add_roles(*roles)
		frappe.set_user(TEST_USER)

	def test_patch_sets_the_role_only_where_none_is_set(self):
		set_test_icd_setting({"tanesw_user_role": None}, self.company)
		create_tanesw_user_role()
		self.assertEqual(
			frappe.db.get_value("ICD Setting", self.settings.name, "tanesw_user_role"), TANESW_USER_ROLE
		)

		set_test_icd_setting({"tanesw_user_role": CUSTOM_ROLE}, self.company)
		create_tanesw_user_role()
		self.assertEqual(
			frappe.db.get_value("ICD Setting", self.settings.name, "tanesw_user_role"), CUSTOM_ROLE
		)

	def test_user_without_the_role_is_refused(self):
		frappe.set_user(TEST_USER)

		self.assertRaises(frappe.PermissionError, TANeSWClient(self.company).check_user_access)

	def test_user_with_the_role_of_the_company_passes(self):
		self.as_user_with(TANESW_USER_ROLE)

		TANeSWClient(self.company).check_user_access()

	def test_role_chosen_by_the_system_manager_is_used(self):
		set_test_icd_setting({"tanesw_user_role": CUSTOM_ROLE}, self.company)
		self.as_user_with(TANESW_USER_ROLE)
		self.assertRaises(frappe.PermissionError, TANeSWClient(self.company).check_user_access)

		frappe.set_user("Administrator")
		self.as_user_with(CUSTOM_ROLE)
		TANeSWClient(self.company).check_user_access()

	def test_empty_role_leaves_tanesw_to_the_system_manager(self):
		set_test_icd_setting({"tanesw_user_role": None}, self.company)
		self.as_user_with(TANESW_USER_ROLE)

		self.assertRaises(frappe.PermissionError, TANeSWClient(self.company).check_user_access)

	def test_tanesw_user_cannot_read_icd_setting(self):
		self.as_user_with(TANESW_USER_ROLE)

		self.assertFalse(frappe.has_permission("ICD Setting", "read", self.settings.name))

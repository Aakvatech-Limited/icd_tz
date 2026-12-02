# Copyright (c) 2024, elius mgani and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from icd_tz.icd_tz.doctype.container.container import get_place_of_destination
from icd_tz.tests.utils import create_icd_tz_settings, get_test_company, get_test_icd_setting


class TestICDSetting(IntegrationTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_the_setting_of_the_test_company_is_loadable(self):
		settings = create_icd_tz_settings()

		self.assertEqual(frappe.get_doc("ICD Setting", settings.name).company, get_test_company())

	def test_the_storage_days_drive_the_places_of_destination(self):
		create_icd_tz_settings()
		places = get_place_of_destination(get_test_company())

		self.assertIn("Local", places)
		self.assertIn("Transit", places)

	def test_the_gate_pass_expiry_is_configurable(self):
		settings = create_icd_tz_settings()
		settings.gate_pass_expiry_hours = 48
		settings.save(ignore_permissions=True)

		self.assertEqual(frappe.db.get_value("ICD Setting", settings.name, "gate_pass_expiry_hours"), 48)

	def test_tanesw_switches_are_off_by_default(self):
		settings = frappe.new_doc("ICD Setting")
		for fieldname in (
			"enable_tanesw_read_sync",
			"enable_tanesw_write_operations",
			"tanesw_test_mode",
			"enable_tanesw_icd_link",
			"enable_tanesw_manifest_sync",
			"enable_tanesw_anomaly_tracking",
			"enable_tanesw_reception_date_check",
			"enable_tanesw_port_charge_check",
			"allow_best_pick_without_manifest",
		):
			self.assertEqual(settings.get(fieldname), 0, fieldname)

	def test_tanesw_terminal_code_is_normalised(self):
		settings = get_test_icd_setting()
		settings.set("tanesw_terminal_ports", [{"terminal_code": " wttzdl008 ", "port": "TEAGTL"}])
		settings.validate_tanesw_terminal_ports()

		self.assertEqual(settings.tanesw_terminal_ports[0].terminal_code, "WTTZDL008")

	def test_duplicate_tanesw_terminal_code_is_rejected(self):
		settings = get_test_icd_setting()
		settings.set(
			"tanesw_terminal_ports",
			[
				{"terminal_code": "WTTZDL008", "port": "TEAGTL"},
				{"terminal_code": "wttzdl008", "port": "DP WORLD"},
			],
		)

		self.assertRaises(frappe.ValidationError, settings.validate_tanesw_terminal_ports)

	def test_empty_tanesw_terminal_code_is_left_to_mandatory_check(self):
		settings = get_test_icd_setting()
		settings.set("tanesw_terminal_ports", [{"port": "TEAGTL"}])
		settings.validate_tanesw_terminal_ports()

		self.assertEqual(settings.tanesw_terminal_ports[0].terminal_code, "")

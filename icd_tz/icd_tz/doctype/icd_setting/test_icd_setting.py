# Copyright (c) 2024, elius mgani and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from icd_tz.tests.utils import get_test_icd_setting


class TestICDSetting(FrappeTestCase):
	def test_tanesw_switches_are_off_by_default(self):
		settings = frappe.new_doc("ICD Setting")
		for fieldname in (
			"enable_tanesw_read_sync",
			"enable_tanesw_carry_in_reports",
			"enable_tanesw_stripping_reports",
			"enable_tanesw_carry_out_reports",
			"enable_tanesw_inspection_bookings",
			"enable_tanesw_transfer_declarations",
			"enable_tanesw_icd_link",
			"enable_tanesw_handover_orders",
			"enable_tanesw_manifest_sync",
			"enable_tanesw_anomaly_tracking",
			"enable_tanesw_reception_date_check",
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

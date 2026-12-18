from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate, nowdate

from icd_tz.tanesw import reception_date
from icd_tz.tests.test_edi_movement import CONTAINER_NO, make_manifest, make_reception
from icd_tz.tests.utils import get_test_company, set_test_icd_setting

test_ignore = ["Company", "Cost Center"]

TODAY = getdate(nowdate())


class TestTANeSWReceptionDate(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		set_test_icd_setting(
			{"enable_tanesw_reception_date_check": 1, "tanesw_reception_date_mode": "Warn"}, self.company
		)
		self.manifest = make_manifest()

	def tearDown(self):
		frappe.db.rollback()

	def carry_in_on_tanesw(self, received_on):
		frappe.get_doc(
			{
				"doctype": "TANeSW Container",
				"company": self.company,
				"mrn": self.manifest.mrn,
				"container_no": CONTAINER_NO,
				"status": "Received at ICD",
				"received_on": received_on,
			}
		).insert(ignore_permissions=True)

	def save_reception(self, **values) -> list:
		"""The warnings a clerk sees while saving a reception"""

		with patch.object(reception_date.frappe, "msgprint") as msgprint:
			make_reception(manifest=self.manifest.name, ship_dc_date=add_days(TODAY, -5), **values)

		return [
			call
			for call in msgprint.call_args_list
			if call.kwargs.get("title") == "Reception Date Differs from TANeSW"
		]

	def test_a_reception_posted_after_the_carry_in_warns(self):
		self.carry_in_on_tanesw(f"{add_days(TODAY, -2)} 22:37:00")

		warnings = self.save_reception(posting_date=TODAY)

		self.assertEqual(len(warnings), 1)
		self.assertIn(CONTAINER_NO, warnings[0].args[0])
		self.assertIn("22:37", warnings[0].args[0])

	def test_a_reception_on_the_carry_in_day_does_not_warn(self):
		self.carry_in_on_tanesw(f"{TODAY} 08:00:00")

		self.assertEqual(self.save_reception(posting_date=TODAY), [])

	def test_no_warning_without_a_tanesw_carry_in(self):
		self.assertEqual(self.save_reception(posting_date=TODAY), [])

	def test_a_carry_in_before_discharge_is_an_earlier_visit(self):
		self.carry_in_on_tanesw(f"{add_days(TODAY, -30)} 08:00:00")

		self.assertEqual(self.save_reception(posting_date=TODAY), [])

	def test_no_warning_in_off_mode(self):
		self.carry_in_on_tanesw(f"{add_days(TODAY, -2)} 08:00:00")
		set_test_icd_setting({"tanesw_reception_date_mode": "Off"}, self.company)

		self.assertEqual(self.save_reception(posting_date=TODAY), [])

	def test_no_warning_while_the_check_is_switched_off(self):
		self.carry_in_on_tanesw(f"{add_days(TODAY, -2)} 08:00:00")
		set_test_icd_setting({"enable_tanesw_reception_date_check": 0}, self.company)

		self.assertEqual(self.save_reception(posting_date=TODAY), [])

	def test_the_warning_never_changes_the_reception(self):
		self.carry_in_on_tanesw(f"{add_days(TODAY, -2)} 08:00:00")

		with patch.object(reception_date.frappe, "msgprint"):
			reception = make_reception(
				manifest=self.manifest.name, ship_dc_date=add_days(TODAY, -5), posting_date=TODAY
			)

		self.assertEqual(getdate(reception.posting_date), TODAY)
		self.assertEqual(reception.icd_time_in, "22:55:00")

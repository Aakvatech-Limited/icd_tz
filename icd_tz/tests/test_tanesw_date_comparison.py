import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate, nowdate

from icd_tz.tanesw.report.tanesw_date_comparison import tanesw_date_comparison as report
from icd_tz.tests.test_edi_movement import CONTAINER_NO, M_BL_NO, make_manifest, make_reception
from icd_tz.tests.utils import get_test_company

test_ignore = ["Company", "Cost Center"]

TODAY = getdate(nowdate())


class TestTANeSWDateComparison(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		make_manifest()
		reception = make_reception(ship_dc_date=add_days(TODAY, -3))
		# the report reads submitted receptions; submitting would also report the carry-in to TANeSW
		reception.db_set("docstatus", 1)
		self.mrn = frappe.db.get_value("Manifest", reception.manifest, "mrn")

	def tearDown(self):
		frappe.db.rollback()

	def make_tanesw_container(self, **values):
		frappe.get_doc(
			{
				"doctype": "TANeSW Container",
				"company": self.company,
				"mrn": self.mrn,
				"container_no": CONTAINER_NO,
				"status": "Received at ICD",
				**values,
			}
		).insert(ignore_permissions=True)

	def get_row(self, **filters) -> dict | None:
		_, rows, _, _, _ = report.execute(
			{
				"company": self.company,
				"period": "Custom",
				"from_date": TODAY,
				"to_date": TODAY,
				**filters,
			}
		)
		return next((row for row in rows if row["container_no"] == CONTAINER_NO), None)

	def test_reception_missing_on_tanesw(self):
		self.assertEqual(self.get_row()["result"], report.NOT_ON_TANESW)

	def test_same_dates_match(self):
		self.make_tanesw_container(discharged_on=add_days(TODAY, -3), received_on=f"{TODAY} 08:00:00")

		self.assertEqual(self.get_row()["result"], report.MATCHES)
		self.assertIsNone(self.get_row(differences_only=1))

	def test_days_off_are_erp_minus_tanesw(self):
		self.make_tanesw_container(discharged_on=add_days(TODAY, -4), received_on=add_days(TODAY, -2))

		row = self.get_row(differences_only=1)
		self.assertEqual(row["result"], "Differs: Discharge, Carry-In")
		self.assertEqual(row["ship_dc_date_days_off"], 1)
		self.assertEqual(row["posting_date_days_off"], 2)
		self.assertIsNone(row["gate_out_date_days_off"])

	def test_type_compares_only_its_dates(self):
		self.make_tanesw_container(discharged_on=add_days(TODAY, -4), received_on=TODAY)

		self.assertEqual(self.get_row(type="Carry-In")["result"], report.MATCHES)
		# Discharge filters the period on Ship D/C Date, three days back
		self.assertIsNone(self.get_row(type="Discharge"))
		row = self.get_row(type="Discharge", from_date=add_days(TODAY, -3))
		self.assertEqual(row["result"], "Differs: Discharge")

	def test_bl_filter(self):
		self.assertIsNotNone(self.get_row(m_bl_no=M_BL_NO))
		self.assertIsNone(self.get_row(m_bl_no="_TOTHERBL"))

	def test_period_picks_the_date_range(self):
		self.assertIsNotNone(self.get_row(period="This Month"))
		self.assertIsNone(self.get_row(period="Yesterday"))
		self.assertRaises(frappe.ValidationError, self.get_row, period=None)

	def test_date_missing_on_one_side_is_reported(self):
		self.make_tanesw_container(discharged_on=add_days(TODAY, -3), left_icd_on=TODAY)

		row = self.get_row(differences_only=1)
		self.assertEqual(row["result"], "Missing: Carry-In, Gate Out")
		self.assertIsNone(row["gate_out_date_days_off"])

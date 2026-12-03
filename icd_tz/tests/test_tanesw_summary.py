import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import getdate, nowdate

from icd_tz.tanesw.report.tanesw_summary import tanesw_summary as report
from icd_tz.tests.utils import get_test_company

TODAY = getdate(nowdate())
MRN = "_TMRNSUM01"


class TestTANeSWSummary(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		frappe.db.delete("TANeSW Container", {"company": self.company})
		for number, values in enumerate(
			(
				{"status": "Received at ICD", "cargo_type": "Local", "received_on": TODAY},
				{"status": "Received at ICD", "cargo_type": "Transit", "received_on": TODAY},
				{
					"status": "At Terminal",
					"cargo_type": "Local",
					"port_days": 8,
					"port_storage_charge": "Single",
				},
				{
					"status": "At Terminal",
					"cargo_type": "Transit",
					"port_days": 4,
					"port_storage_charge": "Free",
					"declared_on": TODAY,
				},
				{"status": "Diverted", "cargo_type": "Local", "diverted_on": TODAY},
			)
		):
			frappe.get_doc(
				{
					"doctype": "TANeSW Container",
					"company": self.company,
					"mrn": MRN,
					"container_no": f"_TBOXSUM{number:04d}",
					"arrival_date": TODAY,
					**values,
				}
			).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.db.rollback()

	def get_rows(self) -> dict:
		_, rows, _, _, cards = report.execute({"company": self.company, "from_date": TODAY, "to_date": TODAY})
		self.cards = {card["label"]: card["value"] for card in cards}
		return {row["measure"]: row for row in rows}

	def test_movement_is_split_local_and_transit(self):
		rows = self.get_rows()

		self.assertEqual(
			[rows["Received at our ICD"][key] for key in ("total", "local", "transit")], [2, 1, 1]
		)
		self.assertEqual(rows["Allocated (vessel arrived)"]["total"], 5)
		self.assertEqual(rows["Diverted to another ICD"]["local"], 1)

	def test_port_figures(self):
		rows = self.get_rows()

		self.assertEqual(rows["Still at the port"]["total"], 2)
		self.assertEqual(rows["Over free days"]["total"], 1)
		self.assertEqual(rows["Average days at the port"]["total"], 6)
		self.assertEqual(rows["Landed, not declared"]["local"], 1)
		self.assertEqual(rows["Declared, not gated out"]["transit"], 1)
		self.assertEqual(self.cards["Over Free Days"], 1)

	def test_workspace_cards_and_charts_are_installed(self):
		workspace = frappe.get_doc("Workspace", "TANeSW")
		for row in workspace.number_cards:
			self.assertTrue(frappe.db.exists("Number Card", row.number_card_name))
		for row in workspace.charts:
			self.assertTrue(frappe.db.exists("Dashboard Chart", row.chart_name))

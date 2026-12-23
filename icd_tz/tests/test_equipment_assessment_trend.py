import frappe
from frappe.tests.utils import FrappeTestCase

from icd_tz.icd_tz.dashboard_chart_source.equipment_assessment_trend.equipment_assessment_trend import (
	get_data,
)


class TestEquipmentAssessmentTrend(FrappeTestCase):
	def test_counts_submitted_receptions_by_month(self):
		filters = {"from_date": "2001-01-01", "to_date": "2001-02-28"}
		for posting_date, defects in (("2001-01-05", 0), ("2001-01-20", 2), ("2001-02-10", 0)):
			frappe.get_doc(
				{
					"doctype": "Container Reception",
					"name": frappe.generate_hash(),
					"docstatus": 1,
					"posting_date": posting_date,
					"equipment_condition_completed": 1,
					"equipment_defect_count": defects,
				}
			).db_insert()

		data = get_data(filters=filters)

		self.assertEqual(data["labels"], ["2001-01", "2001-02"])
		self.assertEqual([row["values"] for row in data["datasets"]], [[2, 1], [0, 0], [1, 0]])

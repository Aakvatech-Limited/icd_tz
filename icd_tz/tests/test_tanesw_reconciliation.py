import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, now_datetime

from icd_tz.tanesw.report.tanesw_reconciliation import tanesw_reconciliation as report
from icd_tz.tests.utils import get_test_company

NOW = now_datetime()


def tracked(**values) -> frappe._dict:
	return frappe._dict(
		{
			"container_no": "_TBOX0000001",
			"mrn": "_TMRN01",
			"bl_no": "_TBL01",
			"status": "At Terminal",
			**values,
		}
	)


def erp_record(status: str = "In Yard", **values) -> dict:
	container = frappe._dict(
		{"name": "_TC01", "status": status, "is_empty_container": values.pop("empty", 0)}
	)
	return {"container": container, **values}


def get_anomaly(container, erp=None) -> str | None:
	row = report.classify(container, erp, NOW)
	return row and row["anomaly"]


class TestTANeSWReconciliationClassify(FrappeTestCase):
	def test_left_icd_against_the_erp(self):
		left = tracked(status="Left ICD", left_icd_on=NOW)
		cases = (
			(None, report.NOT_IN_ERP),
			(erp_record(empty=1), report.NOT_IN_ERP),
			(erp_record(), report.LEAKAGE),
			(erp_record(invoice="_TSI01", outstanding=100), report.UNPAID),
			(erp_record(invoice="_TSI01", outstanding=0), report.NOT_IN_ERP),
			(erp_record("Delivered"), None),
		)
		for erp, anomaly in cases:
			self.assertEqual(get_anomaly(left, erp), anomaly)

	def test_diversion_and_border(self):
		self.assertEqual(get_anomaly(tracked(status="Diverted", diverted_to="WIICD99")), report.DIVERTED)
		self.assertEqual(get_anomaly(tracked(status="Diverted", diverted_to="TUNDUMA BORDER")), report.BORDER)

	def test_yard_arrival_without_reception(self):
		late = tracked(status="Received at ICD", received_on=add_to_date(NOW, hours=-13))
		fresh = tracked(status="Received at ICD", received_on=add_to_date(NOW, hours=-2))

		self.assertEqual(get_anomaly(late), report.GHOST)
		self.assertEqual(get_anomaly(late, erp_record(draft_reception="_TCR01")), report.PENDING)
		self.assertIsNone(get_anomaly(late, erp_record(submitted_reception="_TCR01")))
		self.assertIsNone(get_anomaly(fresh))

	def test_stranded_only_past_free_days(self):
		self.assertEqual(get_anomaly(tracked(port_storage_charge="Single")), report.STRANDED)
		self.assertIsNone(get_anomaly(tracked(port_storage_charge="Free")))


class TestTANeSWReconciliationReport(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		for container_no, values in (
			("_TBOX0000001", {"status": "Left ICD", "left_icd_on": NOW}),
			("_TBOX0000002", {"status": "Diverted", "diverted_to": "WIICD99", "tracking_complete": 1}),
			("_TBOX0000003", {"status": "At Terminal", "port_storage_charge": "Free"}),
		):
			frappe.get_doc(
				{
					"doctype": "TANeSW Container",
					"company": self.company,
					"mrn": "_TMRNREC01",
					"container_no": container_no,
					"last_synced": NOW,
					**values,
				}
			).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.db.rollback()

	def get_rows(self, anomaly: str | None = None) -> list[tuple]:
		_, rows = report.execute({"company": self.company, "anomaly": anomaly})
		return [(row["container_no"], row["anomaly"]) for row in rows if row["mrn"] == "_TMRNREC01"]

	def test_report_lists_only_the_anomalies(self):
		self.assertEqual(
			sorted(self.get_rows()),
			[("_TBOX0000001", report.NOT_IN_ERP), ("_TBOX0000002", report.DIVERTED)],
		)

	def test_anomaly_filter(self):
		self.assertEqual(self.get_rows(report.DIVERTED), [("_TBOX0000002", report.DIVERTED)])

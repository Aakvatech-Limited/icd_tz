from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from icd_tz.patches import create_tanesw_stripping_schedule_notification
from icd_tz.patches.create_tanesw_user_role import TANESW_USER_ROLE
from icd_tz.tanesw import stripping_schedule
from icd_tz.tanesw.api import stripping_record
from icd_tz.tanesw.api.outage import Outage, TANeSWUnreachable
from icd_tz.tanesw.api.stripping_record import DOCTYPE, MASTER_ONLY, StrippingSender
from icd_tz.tanesw.stripping_schedule import StrippingScheduleSync
from icd_tz.tests.utils import get_test_company, set_test_icd_setting

OUR_PLACE = "_TICD01"
CRN = "_TCRN20"
MRN = "_TMRN20"
REPORT_NO = "_TSTR01"


class FakeTANeSW:
	"""Stands in for the TANeSW stripping calls and records what was sent"""

	def __init__(self, bls: list[dict]):
		self.offered = [{"mblNo": row.m_bl_no, "hblNo": row.h_bl_no, "pckgUtCd": "PK"} for row in bls]
		self.offered.append({"mblNo": "_TNOTOURS", "hblNo": MASTER_ONLY})
		self.sent = []
		# reports already saved at our warehouse for the container
		self.reports = []

	def get_stripping_reports(self, client, warehouse_code, container_no, date_from, date_to, **kwargs):
		return {"bwStrpngRptList": {"content": self.reports}}

	def save_stripping_report(self, client, payload):
		self.sent.append(("save", payload))
		return {"cgmeStrpngRsltMDto": {"content": {"rprtNo": REPORT_NO}}}

	def get_normal_bls(self, client, report_no, mrn):
		return {"bwStrpngNrmlBlPpupList": {"content": self.offered}}

	def add_normal_bls(self, client, report_no, mrn, rows):
		self.sent.append(("add", rows))
		return {}

	def submit_stripping_report(self, client, payload):
		self.sent.append(("submit", payload))
		return {"cgmeStrpngRsltMDto": {"content": {"rprtNo": REPORT_NO, "prcssStatCd": "A01"}}}


class TestTANeSWStrippingRecord(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		set_test_icd_setting(
			{
				"enable_tanesw_stripping_reports": 1,
				"tanesw_delivery_place_code": OUR_PLACE,
				"tanesw_user_role": TANESW_USER_ROLE,
			},
			self.company,
		)
		name = frappe.db.get_value(
			"Container Unpacking",
			{"company": self.company, "docstatus": 1, "container_inspection": ("is", "not set")},
		)
		if not name:
			self.skipTest("no submitted Container Unpacking on the test site")
		self.unpacking = frappe.get_doc("Container Unpacking", name)
		frappe.db.delete(DOCTYPE, {"container_unpacking": self.unpacking.name})
		self.tanesw = FakeTANeSW(self.make_record_rows())
		for method in (
			"get_stripping_reports",
			"save_stripping_report",
			"get_normal_bls",
			"add_normal_bls",
			"submit_stripping_report",
		):
			patcher = patch.object(stripping_record, method, getattr(self.tanesw, method))
			patcher.start()
			self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.db.rollback()

	def make_record_rows(self):
		with patch.object(frappe, "enqueue"):
			stripping_record.on_unpacking_submit(self.unpacking)
		rows = self.get_record().bls
		frappe.db.delete(DOCTYPE, {"container_unpacking": self.unpacking.name})
		return rows

	def queue(self):
		with patch.object(frappe, "enqueue") as enqueue:
			stripping_record.on_unpacking_submit(self.unpacking)
		return enqueue

	def get_record(self):
		return frappe.get_doc(DOCTYPE, {"container_unpacking": self.unpacking.name})

	def run_report(self):
		self.queue()
		record = self.get_record()
		record.db_set({"crn": CRN, "mrn": MRN})
		StrippingSender(record.name).run()
		return self.get_record()

	def test_nothing_is_queued_with_writes_off(self):
		set_test_icd_setting({"enable_tanesw_stripping_reports": 0}, self.company)

		self.assertFalse(self.queue().called)
		self.assertFalse(frappe.db.exists(DOCTYPE, {"container_unpacking": self.unpacking.name}))

	def test_other_writes_on_do_not_queue_this_report(self):
		set_test_icd_setting(
			{
				"enable_tanesw_carry_in_reports": 1,
				"enable_tanesw_stripping_reports": 0,
				"enable_tanesw_carry_out_reports": 1,
				"enable_tanesw_inspection_bookings": 1,
				"enable_tanesw_transfer_declarations": 1,
			},
			self.company,
		)

		self.assertFalse(self.queue().called)
		self.assertFalse(frappe.db.exists(DOCTYPE, {"container_unpacking": self.unpacking.name}))

	def test_submitted_unpacking_is_queued_with_its_bls(self):
		enqueue = self.queue()

		record = self.get_record()
		self.assertEqual(record.status, "Queued")
		self.assertEqual(record.container_no, self.unpacking.container_no)
		self.assertEqual(len(record.bls), len(self.unpacking.hbls))
		self.assertEqual(enqueue.call_args.kwargs["name"], record.name)

	def test_report_is_saved_bls_added_and_submitted(self):
		record = self.run_report()

		self.assertEqual(record.status, "Reported")
		self.assertEqual((record.report_no, record.has_bls), (REPORT_NO, 1))
		(_, saved), (_, added), (_, submitted) = self.tanesw.sent
		self.assertEqual((saved["mrn"], saved["crn"]), (MRN, CRN))
		self.assertEqual(len(added), len(record.bls))
		self.assertNotIn("_TNOTOURS", [row["mblNo"] for row in added])
		self.assertEqual(submitted["rprtNo"], REPORT_NO)

	def test_a_report_a_lost_answer_left_is_used_not_saved_again(self):
		self.tanesw.reports = [{"rprtNo": REPORT_NO, "mrn": MRN, "prcssStatCd": "A01"}]

		record = self.run_report()

		self.assertEqual((record.status, record.report_no), ("Reported", REPORT_NO))
		self.assertEqual([step for step, _ in self.tanesw.sent], ["add", "submit"])

	def test_a_report_tanesw_already_has_is_not_sent_again(self):
		self.tanesw.reports = [{"rprtNo": REPORT_NO, "mrn": MRN, "prcssStatCd": "A04"}]

		record = self.run_report()

		self.assertEqual((record.status, record.report_no), ("Reported", REPORT_NO))
		self.assertIn("already has", record.message)
		self.assertEqual(self.tanesw.sent, [])

	def test_a_report_of_another_mrn_is_not_used(self):
		self.tanesw.reports = [{"rprtNo": "_TSTR99", "mrn": "_TOTHERMRN", "prcssStatCd": "A01"}]

		record = self.run_report()

		self.assertEqual(record.report_no, REPORT_NO)
		self.assertEqual([step for step, _ in self.tanesw.sent], ["save", "add", "submit"])

	def test_failure_is_kept_and_logged(self):
		self.tanesw.offered = [{"mblNo": "_TNOTOURS", "hblNo": MASTER_ONLY}]
		before = frappe.db.count("Error Log", {"reference_name": self.unpacking.name})

		record = self.run_report()

		self.assertEqual(record.status, "Failed")
		self.assertIn("none of the B/Ls", record.message)
		self.assertGreater(frappe.db.count("Error Log", {"reference_name": self.unpacking.name}), before)

	def test_resend_after_a_failed_submit_keeps_the_report(self):
		def failing_submit(client, payload):
			raise frappe.ValidationError("TANeSW returned HTTP 500")

		with patch.object(stripping_record, "submit_stripping_report", failing_submit):
			record = self.run_report()
		self.assertEqual((record.status, record.report_no, record.has_bls), ("Failed", REPORT_NO, 1))

		StrippingSender(record.name).run()

		self.assertEqual(self.get_record().status, "Reported")
		self.assertEqual([step for step, _ in self.tanesw.sent], ["save", "add", "submit"])

	def test_validation_errors_fail_the_report(self):
		def refused(client, payload):
			return {
				"cgmeStrpngRsltMDto": {"content": {"error": True, "indvErrList": [{"errMsg": "Bad date"}]}}
			}

		with patch.object(stripping_record, "save_stripping_report", refused):
			record = self.run_report()

		self.assertEqual(record.status, "Failed")
		self.assertIn("Bad date", record.message)

	def test_failed_report_can_be_sent_again(self):
		self.tanesw.offered = []
		record = self.run_report()

		with patch.object(frappe, "enqueue") as enqueue:
			stripping_record.report_again(record.name)

		self.assertEqual(self.get_record().status, "Queued")
		self.assertTrue(enqueue.called)
		self.assertRaises(frappe.ValidationError, stripping_record.report_again, record.name)

	def test_outage_waits_and_is_resent_after_the_pause(self):
		def unreachable(client, payload):
			raise TANeSWUnreachable("TANeSW did not answer")

		with patch.object(stripping_record, "save_stripping_report", unreachable):
			record = self.run_report()
		self.assertEqual(record.status, "Waiting for TANeSW")

		with patch.object(Outage, "is_paused", True), patch.object(frappe, "enqueue") as enqueue:
			stripping_record.resend_waiting_strippings()
		self.assertFalse(enqueue.called)

		with patch.object(frappe, "enqueue") as enqueue:
			stripping_record.resend_waiting_strippings()
		self.assertIn(record.name, [call.kwargs["name"] for call in enqueue.call_args_list])


class TestTANeSWStrippingSchedule(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		set_test_icd_setting(
			{"enable_tanesw_read_sync": 1, "tanesw_delivery_place_code": OUR_PLACE}, self.company
		)
		frappe.db.delete("Stripping Schedule", {"company": self.company})
		self.rows = [
			{
				"crn": CRN,
				"mrn": MRN,
				"mblNo": "_TBL20",
				"dstnPlcCd": OUR_PLACE,
				"prcssStatCd": "Register Enable",
				"stckYn": "Y",
			},
			{"crn": "_TCRN21", "mrn": MRN, "dstnPlcCd": "_TOTHERICD"},
		]
		patcher = patch.object(
			stripping_schedule,
			"get_stripping_schedule",
			lambda client, date_from, date_to, page=0, size=100: {"bwStrpngSchdList": {"content": self.rows}},
		)
		patcher.start()
		self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.db.rollback()

	def test_only_our_cargo_is_kept_once_per_crn(self):
		sync = StrippingScheduleSync(self.company)
		sync.run("2026-12-01", "2026-12-03")
		self.rows[0]["prcssStatCd"] = "Registered"
		sync.run("2026-12-01", "2026-12-03")

		schedules = frappe.get_all(
			"Stripping Schedule", filters={"company": self.company}, fields=["crn", "status", "is_in_stock"]
		)
		self.assertEqual(
			[(row.crn, row.status, row.is_in_stock) for row in schedules], [(CRN, "Registered", 1)]
		)

	def test_alert_switch_is_copied_and_notification_sends_on_it(self):
		create_tanesw_stripping_schedule_notification.execute()
		set_test_icd_setting({"enable_tanesw_stripping_alerts": 1}, self.company)

		StrippingScheduleSync(self.company).run("2026-12-01", "2026-12-03")

		doc = frappe.get_doc("Stripping Schedule", {"company": self.company, "crn": CRN})
		self.assertEqual(doc.send_alerts, 1)
		notification = frappe.get_doc("Notification", create_tanesw_stripping_schedule_notification.NAME)
		self.assertEqual(notification.document_type, "Stripping Schedule")
		self.assertTrue(frappe.safe_eval(notification.condition, None, {"doc": doc}))
		doc.status = "Registered"
		self.assertFalse(frappe.safe_eval(notification.condition, None, {"doc": doc}))

	def test_scheduler_queues_a_sync_per_read_sync_company(self):
		with (
			patch.object(stripping_schedule, "get_read_sync_companies", return_value=[self.company]),
			patch.object(frappe, "enqueue") as enqueue,
		):
			stripping_schedule.enqueue_stripping_schedule_syncs()

		self.assertEqual(enqueue.call_args.kwargs["company"], self.company)

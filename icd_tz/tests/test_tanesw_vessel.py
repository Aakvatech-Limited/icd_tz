from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from icd_tz.patches.create_tanesw_user_role import TANESW_USER_ROLE
from icd_tz.patches.create_tanesw_vessel_allocation_notifications import execute as create_notifications
from icd_tz.tanesw.api import manifest, vessel
from icd_tz.tanesw.api.vessel import DOCTYPE, VesselAllocationWatch
from icd_tz.tests.utils import get_test_company, set_test_icd_setting

OUR_PLACE = "_TICD01"
TEST_USER = "tanesw-allocations@example.com"


class FakeTANeSW:
	"""Stands in for the three TANeSW lists the watch reads"""

	def __init__(self):
		self.manifests = {
			"_TMRN01": {"vsslNm": "_Test Vessel One", "vygNo": "001", "arvlXptdDt": "2026-12-10"}
		}
		self.bills = {
			"_TMRN01": [
				{"dlvrPlcCd": OUR_PLACE, "cntrCnt": 3},
				{"dlvrPlcCd": OUR_PLACE.lower(), "cntrCnt": 2},
				{"dlvrPlcCd": "_TOTHER", "cntrCnt": 40},
			]
		}
		self.expected = {}
		self.failing_mrns = set()

	def add_manifest(self, mrn: str, vessel: str, bills: list[dict] | None = None):
		self.manifests[mrn] = {"vsslNm": vessel}
		self.bills[mrn] = bills or []

	def get_manifest_list(self, client, date_from, date_to, page=0, size=10):
		rows = [{"mrn": mrn, **values} for mrn, values in self.manifests.items()]
		return {"impMnfsLst": {"content": rows, "totalPages": 1}}

	def get_bl_list(self, client, mrn, page=0, size=50):
		if mrn in self.failing_mrns:
			raise frappe.ValidationError("TANeSW returned HTTP 500")

		return {"impMnfsBlLst": {"content": self.bills.get(mrn, []), "page": {"totalPages": 1}}}

	def get_expected_transfers(self, client, date_from, date_to, page=0, size=100):
		rows = [
			{"mrn": mrn, "trgtCnt": landed, "dclrCnt": declared}
			for mrn, (landed, declared) in self.expected.items()
		]
		return {"icdTrsfXptdLstData": {"content": rows}}


class TestTANeSWAllocationWatch(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		set_test_icd_setting(
			{
				"enable_tanesw_read_sync": 1,
				"enable_tanesw_allocation_alerts": 1,
				"tanesw_delivery_place_code": OUR_PLACE,
				"tanesw_user_role": TANESW_USER_ROLE,
			},
			self.company,
		)
		if not frappe.db.exists("User", TEST_USER):
			frappe.get_doc(
				{"doctype": "User", "email": TEST_USER, "first_name": "Allocations", "send_welcome_email": 0}
			).insert()
		frappe.get_doc("User", TEST_USER).add_roles(TANESW_USER_ROLE)

		self.tanesw = FakeTANeSW()
		for module, name in (
			(vessel, "get_manifest_list"),
			(vessel, "get_expected_transfers"),
			(manifest, "get_bl_list"),
		):
			patcher = patch.object(module, name, getattr(self.tanesw, name))
			patcher.start()
			self.addCleanup(patcher.stop)

		create_notifications()
		# the test site has no outgoing Email Account
		sendmail = patch.object(frappe, "sendmail")
		self.sendmail = sendmail.start()
		self.addCleanup(sendmail.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def run_watch(self):
		VesselAllocationWatch(self.company).run()

	def get_allocation(self, mrn: str = "_TMRN01"):
		return frappe.get_doc(DOCTYPE, {"company": self.company, "mrn": mrn})

	def get_alerts(self, allocation) -> list[str]:
		return frappe.get_all(
			"Notification Log",
			filters={"document_type": DOCTYPE, "document_name": allocation.name, "for_user": TEST_USER},
			pluck="subject",
			order_by="creation",
		)

	def test_first_run_records_silently(self):
		self.run_watch()

		allocation = self.get_allocation()
		self.assertEqual(allocation.last_event, "Baseline")
		self.assertEqual((allocation.bl_count, allocation.container_count), (2, 5))
		self.assertEqual(str(allocation.arrival_date), "2026-12-10")
		self.assertEqual(self.get_alerts(allocation), [])

	def test_new_allocation_after_baseline_alerts(self):
		self.run_watch()
		self.tanesw.add_manifest("_TMRN02", "_Test Vessel Two", [{"dlvrPlcCd": OUR_PLACE, "cntrCnt": 7}])
		self.run_watch()

		allocation = self.get_allocation("_TMRN02")
		self.assertEqual(allocation.last_event, "New Allocation")
		self.assertIn("_Test Vessel Two", self.get_alerts(allocation)[0])

	def test_alert_is_emailed_to_the_role(self):
		self.run_watch()
		self.tanesw.add_manifest("_TMRN02", "_Test Vessel Two", [{"dlvrPlcCd": OUR_PLACE, "cntrCnt": 7}])
		self.run_watch()

		email = self.sendmail.call_args.kwargs
		self.assertIn(TEST_USER, email["recipients"])
		self.assertIn("_Test Vessel Two", email["subject"])

	def test_manifest_without_our_bills_is_not_recorded(self):
		self.tanesw.add_manifest("_TMRN03", "_Test Other Vessel", [{"dlvrPlcCd": "_TOTHER", "cntrCnt": 9}])
		self.run_watch()

		self.assertFalse(frappe.db.exists(DOCTYPE, {"company": self.company, "mrn": "_TMRN03"}))

	def test_changed_counts_alert(self):
		self.run_watch()
		self.tanesw.bills["_TMRN01"].append({"dlvrPlcCd": OUR_PLACE, "cntrCnt": 4})
		self.run_watch()

		allocation = self.get_allocation()
		self.assertEqual(allocation.last_event, "Allocation Changed")
		self.assertEqual(allocation.container_count, 9)
		self.assertIn("now 3 B/Ls, 9 containers", self.get_alerts(allocation)[0])

	def test_landed_rise_alerts_after_the_first_read(self):
		self.tanesw.expected["_TMRN01"] = (2, 0)
		self.run_watch()
		self.assertEqual(self.get_alerts(self.get_allocation()), [])

		self.tanesw.expected["_TMRN01"] = (5, 1)
		self.run_watch()

		allocation = self.get_allocation()
		self.assertEqual(allocation.last_event, "Containers Landed")
		self.assertEqual(allocation.available_count, 4)
		self.assertIn("4 containers waiting for declaration", self.get_alerts(allocation)[0])

	def test_alerts_switch_off_keeps_records_without_alerts(self):
		set_test_icd_setting({"enable_tanesw_allocation_alerts": 0}, self.company)
		self.run_watch()
		self.tanesw.bills["_TMRN01"].append({"dlvrPlcCd": OUR_PLACE, "cntrCnt": 4})
		self.run_watch()

		allocation = self.get_allocation()
		self.assertEqual(allocation.container_count, 9)
		self.assertFalse(allocation.send_alerts)
		self.assertEqual(self.get_alerts(allocation), [])

	def test_unread_manifest_is_skipped(self):
		self.tanesw.add_manifest("_TMRN04", "_Test Vessel Four")
		self.tanesw.failing_mrns.add("_TMRN04")
		self.run_watch()

		self.assertTrue(frappe.db.exists(DOCTYPE, {"company": self.company, "mrn": "_TMRN01"}))
		self.assertFalse(frappe.db.exists(DOCTYPE, {"company": self.company, "mrn": "_TMRN04"}))

	def test_missing_delivery_place_code_fails_loudly(self):
		set_test_icd_setting({"tanesw_delivery_place_code": None}, self.company)

		self.assertRaises(frappe.ValidationError, self.run_watch)

	def test_run_now_refuses_user_without_the_role(self):
		frappe.get_doc("User", TEST_USER).remove_roles(TANESW_USER_ROLE)
		frappe.set_user(TEST_USER)

		self.assertRaises(frappe.PermissionError, vessel.run_now, self.company)

	def test_unchanged_allocation_is_only_stamped(self):
		self.run_watch()
		before = self.get_allocation()
		frappe.db.set_value(DOCTYPE, before.name, "last_seen", "2026-01-01 00:00:00", update_modified=False)
		self.run_watch()

		after = self.get_allocation()
		self.assertEqual(after.modified, before.modified)
		self.assertGreater(str(after.last_seen), "2026-01-01 00:00:00")

	def test_patch_is_safe_to_run_again(self):
		create_notifications()

		self.assertEqual(frappe.db.count("Notification", {"document_type": DOCTYPE}), 3)

	def test_scheduler_queues_only_companies_with_read_sync(self):
		set_test_icd_setting({"tanesw_id": "_TID", "tanesw_password": "_TPWD"}, self.company)
		with patch.object(frappe, "enqueue") as enqueue:
			vessel.enqueue_allocation_watches()
		self.assertIn(self.company, [call.kwargs["company"] for call in enqueue.call_args_list])

		set_test_icd_setting({"enable_tanesw_read_sync": 0}, self.company)
		with patch.object(frappe, "enqueue") as enqueue:
			vessel.enqueue_allocation_watches()
		self.assertNotIn(self.company, [call.kwargs["company"] for call in enqueue.call_args_list])

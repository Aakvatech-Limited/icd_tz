from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from icd_tz.patches.create_tanesw_user_role import TANESW_USER_ROLE
from icd_tz.tanesw.api import carry_in
from icd_tz.tanesw.api.carry_in import DOCTYPE, CarryinSender, get_submit_payload
from icd_tz.tanesw.api.outage import Outage, TANeSWUnreachable
from icd_tz.tests.utils import get_test_company, set_test_icd_setting

OUR_PLACE = "_TICD01"
CRN = "_TCRN01"
BASE_NO = "_TCRI01"
VESSEL_CRN, VESSEL_BASE_NO = "_TCRN00", "_TCRI00"


class FakeTANeSW:
	"""Stands in for the four TANeSW carry-in calls and records what was sent"""

	def __init__(self):
		self.sent = []
		self.read = []
		# by container, as before; by_vehicle puts the carry-in under the vessel's CRN with truck rows
		self.by_vehicle = None

	def get_carry_in_list(self, client, **kwargs):
		if not self.by_vehicle:
			return {"wrhsCriList": {"content": [{"crn": CRN, "criBaseNo": BASE_NO, "wrhsCd": OUR_PLACE}]}}

		if kwargs.get("crn"):
			return {"wrhsCriList": {"content": []}}

		return {
			"wrhsCriList": {
				"content": [
					{"crn": "_TCRN99", "criBaseNo": "_TOTHER", "wrhsCd": "_TOTHERICD"},
					{"crn": VESSEL_CRN, "criBaseNo": VESSEL_BASE_NO, "wrhsCd": OUR_PLACE},
				]
			}
		}

	def get_carry_in_detail(self, client, crn, warehouse_code, base_no):
		self.read.append((crn, base_no))
		detail = {"criBaseNo": base_no, "wrhsCd": warehouse_code, "aprvDt": "20261201"}
		if self.by_vehicle:
			detail.update(self.by_vehicle)

		return {"wrhsCriImp": {"content": detail}}

	def validate_carry_in_container(self, client, warehouse_code, container_no, crn=""):
		return {"wrhsCriImpCntrDtl": {"content": {"cntrNo": container_no, "cntrSizeCd": "22G1"}}}

	def register_carry_in(self, client, payload):
		self.sent.append(("register", payload))
		return {}

	def submit_carry_in(self, client, payload):
		self.sent.append(("submit", payload))
		return {"cgmeCriBlMDto": {"content": {"prcssStatCd": "A01"}}}


class TestTANeSWCarryIn(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		set_test_icd_setting(
			{
				"enable_tanesw_carry_in_reports": 1,
				"tanesw_delivery_place_code": OUR_PLACE,
				"tanesw_user_role": TANESW_USER_ROLE,
			},
			self.company,
		)
		self.reception = frappe.get_doc(
			"Container Reception",
			frappe.db.get_value("Container Reception", {"company": self.company, "docstatus": 1}),
		)
		frappe.db.delete(DOCTYPE, {"container_reception": self.reception.name})
		self.tanesw = FakeTANeSW()
		for name in (
			"get_carry_in_list",
			"get_carry_in_detail",
			"validate_carry_in_container",
			"register_carry_in",
			"submit_carry_in",
		):
			patcher = patch.object(carry_in, name, getattr(self.tanesw, name))
			patcher.start()
			self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.db.rollback()

	def queue(self):
		with patch.object(frappe, "enqueue") as enqueue:
			carry_in.on_reception_submit(self.reception)
		return enqueue

	def get_record(self):
		return frappe.get_doc(DOCTYPE, {"container_reception": self.reception.name})

	def run_report(self):
		self.queue()
		record = self.get_record()
		record.db_set("crn", CRN)
		CarryinSender(record.name).run()
		return self.get_record()

	def test_nothing_is_queued_with_writes_off(self):
		set_test_icd_setting({"enable_tanesw_carry_in_reports": 0}, self.company)

		self.assertFalse(self.queue().called)
		self.assertFalse(frappe.db.exists(DOCTYPE, {"container_reception": self.reception.name}))

	def test_other_writes_on_do_not_queue_this_report(self):
		set_test_icd_setting(
			{
				"enable_tanesw_carry_in_reports": 0,
				"enable_tanesw_stripping_reports": 1,
				"enable_tanesw_carry_out_reports": 1,
				"enable_tanesw_inspection_bookings": 1,
				"enable_tanesw_transfer_declarations": 1,
			},
			self.company,
		)

		self.assertFalse(self.queue().called)
		self.assertFalse(frappe.db.exists(DOCTYPE, {"container_reception": self.reception.name}))

	def test_submitted_reception_is_queued(self):
		enqueue = self.queue()

		record = self.get_record()
		self.assertEqual(record.status, "Queued")
		self.assertEqual(record.container_no, self.reception.container_no)
		self.assertEqual(enqueue.call_args.kwargs["name"], record.name)
		self.assertTrue(enqueue.call_args.kwargs["enqueue_after_commit"])

	def test_report_does_not_wait_behind_the_long_syncs(self):
		job = self.queue().call_args.kwargs

		self.assertEqual(job["queue"], "short")
		# TANeSW can be slow: the report keeps the time limit it had on the long queue
		self.assertEqual(job["timeout"], 1500)

	def test_carry_in_is_registered_and_submitted(self):
		record = self.run_report()

		self.assertEqual(record.status, "Reported")
		self.assertEqual((record.cri_base_no, record.warehouse_code), (BASE_NO, OUR_PLACE))
		self.assertIn("A01", record.submission_response)
		(_, registered), (_, submitted) = self.tanesw.sent
		self.assertEqual(registered["criCntrRList"][0]["cntrNo"], self.reception.container_no)
		self.assertEqual(submitted["criBaseNo"], BASE_NO)
		self.assertEqual(submitted["aprvDt"], "2026-12-01")

	def by_vehicle(self, unit="V", status=None):
		self.truck_row = {
			"vhclNo": "_TTRUCK",
			"trlrNo": "_TTRAILER",
			"drvrLcneNo": "_TLIC01",
			"cntrInfo": f"_TOTHER0000001 (22G1), {self.reception.container_no} (45G1, _TSEAL)",
			"prcssStatCd": status,
		}
		self.tanesw.by_vehicle = {
			"crioPrcssUtCd": unit,
			"wrhsCriVhclList": [
				{"vhclNo": "_TOTHERTRUCK", "cntrInfo": "_TOTHER0000002 (22G1)"},
				self.truck_row,
			],
		}

	def test_container_unit_is_reported_in_the_container_list(self):
		self.run_report()

		(_, registered), (_, submitted) = self.tanesw.sent
		self.assertEqual(registered["crioPrcssUtCd"], "C")
		self.assertNotIn("criVhclRList", registered)
		self.assertEqual(submitted["crioPrcssUtCd"], "C")

	def test_vehicle_unit_reports_the_truck_row_tanesw_gave(self):
		self.by_vehicle()

		record = self.run_report()

		self.assertEqual(record.status, "Reported")
		self.assertEqual((record.crn, record.cri_base_no), (VESSEL_CRN, VESSEL_BASE_NO))
		(_, registered), (_, submitted) = self.tanesw.sent
		self.assertEqual(registered["criVhclRList"], [self.truck_row])
		self.assertNotIn("criCntrRList", registered)
		self.assertEqual(
			(submitted["crn"], submitted["criBaseNo"], submitted["crioPrcssUtCd"]),
			(VESSEL_CRN, VESSEL_BASE_NO, "V"),
		)

	def test_the_best_pick_match_names_the_carry_in(self):
		self.by_vehicle()
		frappe.get_doc(
			{
				"doctype": "Best Pick Match",
				"company": self.company,
				"carry_in_base_no": VESSEL_BASE_NO,
				"crn": VESSEL_CRN,
				"mrn": frappe.db.get_value("Manifest", self.reception.manifest, "mrn"),
				"container_no": self.reception.container_no,
				"status": "Matched",
			}
		).insert(ignore_permissions=True)

		record = self.run_report()

		self.assertEqual(record.status, "Reported")
		self.assertEqual(self.tanesw.read, [(VESSEL_CRN, VESSEL_BASE_NO)])

	def test_a_truck_row_already_reported_is_not_sent_again(self):
		self.by_vehicle(status="D06")

		record = self.run_report()

		self.assertEqual(record.status, "Failed")
		self.assertEqual(self.tanesw.sent, [])

	def test_a_carry_in_by_bl_is_left_to_the_portal(self):
		self.by_vehicle(unit="B")

		record = self.run_report()

		self.assertEqual(record.status, "Failed")
		self.assertIn("TANeSW portal", record.message)
		self.assertEqual(self.tanesw.sent, [])

	def test_the_reception_shows_a_failed_report(self):
		self.by_vehicle(unit="B")
		record = self.run_report()

		status = carry_in.get_reception_status(self.reception.name)

		self.assertEqual((status.name, status.status), (record.name, "Failed"))
		self.assertIn("TANeSW portal", status.message)

	def test_the_report_status_needs_read_access_to_the_reception(self):
		self.run_report()
		frappe.set_user("Guest")
		self.addCleanup(frappe.set_user, "Administrator")

		self.assertRaises(frappe.PermissionError, carry_in.get_reception_status, self.reception.name)

	def test_a_lost_register_answer_does_not_register_again(self):
		self.by_vehicle()

		def lost(client, payload):
			# TANeSW saved the row, but its answer never came back
			self.truck_row["prcssStatCd"] = "A01"
			raise TANeSWUnreachable("TANeSW did not answer")

		with patch.object(carry_in, "register_carry_in", lost):
			record = self.run_report()
		self.assertEqual((record.status, record.cri_base_no), ("Waiting for TANeSW", VESSEL_BASE_NO))

		CarryinSender(record.name).run()

		self.assertEqual(self.get_record().status, "Reported")
		self.assertEqual([step for step, _ in self.tanesw.sent], ["submit"])

	def test_a_lost_submit_answer_is_reported_without_sending_again(self):
		self.by_vehicle()

		def lost(client, payload):
			# TANeSW took the submit, but its answer never came back
			self.truck_row["prcssStatCd"] = "A04"
			raise TANeSWUnreachable("TANeSW did not answer")

		with patch.object(carry_in, "submit_carry_in", lost):
			record = self.run_report()
		self.assertEqual(record.status, "Waiting for TANeSW")

		CarryinSender(record.name).run()

		record = self.get_record()
		self.assertEqual(record.status, "Reported")
		self.assertIn("already has", record.message)
		self.assertEqual([step for step, _ in self.tanesw.sent], ["register"])

	def test_a_returned_row_is_registered_again(self):
		self.by_vehicle()

		def refused(client, payload):
			raise frappe.ValidationError("TANeSW returned HTTP 500")

		with patch.object(carry_in, "register_carry_in", refused):
			record = self.run_report()
		self.truck_row["prcssStatCd"] = "D09"

		CarryinSender(record.name).run()

		self.assertEqual(self.get_record().status, "Reported")
		self.assertEqual([step for step, _ in self.tanesw.sent], ["register", "submit"])

	def test_failure_is_kept_and_logged(self):
		with patch.object(
			carry_in, "get_carry_in_list", lambda client, **kwargs: {"wrhsCriList": {"content": []}}
		):
			record = self.run_report()

		self.assertEqual(record.status, "Failed")
		self.assertIn("no carry-in waiting", record.message)
		self.assertTrue(
			frappe.db.exists(
				"Error Log",
				{"reference_doctype": "Container Reception", "reference_name": self.reception.name},
			)
		)

	def test_a_queued_report_is_not_sent_once_writes_are_off(self):
		self.queue()
		set_test_icd_setting({"enable_tanesw_carry_in_reports": 0}, self.company)
		record = self.get_record()
		record.db_set("crn", CRN)
		CarryinSender(record.name).run()
		record = self.get_record()

		self.assertEqual(record.status, "Failed")
		self.assertEqual(self.tanesw.sent, [])

	def test_failed_report_can_be_sent_again(self):
		with patch.object(
			carry_in, "get_carry_in_list", lambda client, **kwargs: {"wrhsCriList": {"content": []}}
		):
			record = self.run_report()

		with patch.object(frappe, "enqueue") as enqueue:
			carry_in.report_again(record.name)

		self.assertEqual(self.get_record().status, "Queued")
		self.assertTrue(enqueue.called)
		self.assertRaises(frappe.ValidationError, carry_in.report_again, record.name)

	def test_submit_payload_keeps_only_portal_fields(self):
		payload = get_submit_payload({"criBaseNo": BASE_NO, "trsfEndDt": "2026-12-05 00:00:00", "extra": 1})

		self.assertNotIn("extra", payload)
		self.assertEqual(payload["trsfEndDt"], "2026-12-05")
		self.assertEqual(payload["srchCntrNo"], "")

	def test_resend_after_a_failed_submit_does_not_register_again(self):
		def failing_submit(client, payload):
			raise frappe.ValidationError("TANeSW returned HTTP 500")

		with patch.object(carry_in, "submit_carry_in", failing_submit):
			record = self.run_report()
		self.assertEqual((record.status, record.is_registered), ("Failed", 1))

		CarryinSender(record.name).run()

		self.assertEqual(self.get_record().status, "Reported")
		self.assertEqual([step for step, _ in self.tanesw.sent], ["register", "submit"])

	def test_outage_waits_and_is_resent_after_the_pause(self):
		def unreachable(client, **kwargs):
			raise TANeSWUnreachable("TANeSW did not answer")

		with patch.object(carry_in, "get_carry_in_list", unreachable):
			record = self.run_report()
		self.assertEqual(record.status, "Waiting for TANeSW")

		with patch.object(Outage, "is_paused", True), patch.object(frappe, "enqueue") as enqueue:
			carry_in.resend_waiting_carry_ins()
		self.assertFalse(enqueue.called)

		with patch.object(frappe, "enqueue") as enqueue:
			carry_in.resend_waiting_carry_ins()
		self.assertEqual(enqueue.call_args.kwargs["name"], record.name)

	def test_waiting_report_stays_waiting_while_carry_ins_are_off(self):
		def unreachable(client, **kwargs):
			raise TANeSWUnreachable("TANeSW did not answer")

		with patch.object(carry_in, "get_carry_in_list", unreachable):
			record = self.run_report()
		set_test_icd_setting({"enable_tanesw_carry_in_reports": 0}, self.company)

		with patch.object(frappe, "enqueue") as enqueue:
			carry_in.resend_waiting_carry_ins()

		self.assertNotIn(record.name, [call.kwargs.get("name") for call in enqueue.call_args_list])
		self.assertEqual(self.get_record().status, "Waiting for TANeSW")

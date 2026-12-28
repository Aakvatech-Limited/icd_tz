from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from icd_tz.patches.create_tanesw_user_role import TANESW_USER_ROLE
from icd_tz.tanesw.api import carry_out
from icd_tz.tanesw.api.carry_out import DOCTYPE, CarryoutSender, get_header_payload
from icd_tz.tanesw.api.outage import Outage, TANeSWUnreachable
from icd_tz.tests.utils import get_test_company, set_test_icd_setting

OUR_PLACE = "_TICD01"
CRN = "_TCRN01"
BASE_NO = "_TCRO01"


class FakeTANeSW:
	"""Stands in for the four TANeSW carry-out calls and records what was sent"""

	def __init__(self, container_no: str):
		# the first carry-out of the CRN at our ICD holds another container
		self.containers = {"_TCRO98": "_TOTHERBOX", BASE_NO: container_no}
		self.sent = []

	def get_carry_out_list(self, client, **kwargs):
		return {
			"wrhsCroList": {
				"content": [
					{"crn": CRN, "croBaseNo": "_TCRO99", "wrhsCd": "_TOTHER"},
					{"crn": CRN, "croBaseNo": "_TCRO98", "wrhsCd": OUR_PLACE},
					{"crn": CRN, "croBaseNo": BASE_NO, "wrhsCd": OUR_PLACE},
				]
			}
		}

	def get_carry_out_detail(self, client, base_no, crn, warehouse_code, mrn=None):
		detail = {
			"croBaseNo": base_no,
			"wrhsCd": warehouse_code,
			"aprvDt": "2026-12-01 00:00:00",
			"xptdCroCntrRList": [{"cntrNo": self.containers.get(base_no), "cntrSizeCd": "22G1"}],
		}
		return {"wrhsCro": {"content": detail}}

	def register_carry_out(self, client, payload):
		self.sent.append(("register", payload))
		return {}

	def submit_carry_out(self, client, payload):
		self.sent.append(("submit", payload))
		return {"cgmeCroBlMDto": {"content": {"prcssStatCd": "A01"}}}


class TestTANeSWCarryOut(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		set_test_icd_setting(
			{
				"enable_tanesw_carry_out_reports": 1,
				"tanesw_delivery_place_code": OUR_PLACE,
				"tanesw_user_role": TANESW_USER_ROLE,
			},
			self.company,
		)
		self.gate_pass = frappe.get_doc(
			"Gate Pass", frappe.db.get_value("Gate Pass", {"company": self.company, "docstatus": 1})
		)
		frappe.db.delete(DOCTYPE, {"gate_pass": self.gate_pass.name})
		self.tanesw = FakeTANeSW(self.gate_pass.container_no)
		for name in ("get_carry_out_list", "get_carry_out_detail", "register_carry_out", "submit_carry_out"):
			patcher = patch.object(carry_out, name, getattr(self.tanesw, name))
			patcher.start()
			self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.db.rollback()

	def queue(self):
		with patch.object(frappe, "enqueue") as enqueue:
			carry_out.on_gate_out_confirmed(self.gate_pass)
		return enqueue

	def get_record(self):
		return frappe.get_doc(DOCTYPE, {"gate_pass": self.gate_pass.name})

	def run_report(self):
		self.queue()
		record = self.get_record()
		record.db_set("crn", CRN)
		CarryoutSender(record.name).run()
		return self.get_record()

	def test_nothing_is_queued_with_writes_off(self):
		set_test_icd_setting({"enable_tanesw_carry_out_reports": 0}, self.company)

		self.assertFalse(self.queue().called)
		self.assertFalse(frappe.db.exists(DOCTYPE, {"gate_pass": self.gate_pass.name}))

	def test_other_writes_on_do_not_queue_this_report(self):
		set_test_icd_setting(
			{
				"enable_tanesw_carry_in_reports": 1,
				"enable_tanesw_stripping_reports": 1,
				"enable_tanesw_carry_out_reports": 0,
				"enable_tanesw_inspection_bookings": 1,
				"enable_tanesw_transfer_declarations": 1,
			},
			self.company,
		)

		self.assertFalse(self.queue().called)
		self.assertFalse(frappe.db.exists(DOCTYPE, {"gate_pass": self.gate_pass.name}))

	def test_confirmed_gate_pass_is_queued_once(self):
		enqueue = self.queue()

		record = self.get_record()
		self.assertEqual(record.status, "Queued")
		self.assertEqual(record.container_no, self.gate_pass.container_no)
		self.assertEqual(enqueue.call_args.kwargs["name"], record.name)
		self.assertTrue(enqueue.call_args.kwargs["enqueue_after_commit"])
		self.assertFalse(self.queue().called)

	def test_gate_out_confirmation_queues_the_carry_out(self):
		self.gate_pass.workflow_state = "Gate Out Confirmed"
		with (
			patch.object(type(self.gate_pass), "validate_pending_payments"),
			patch.object(type(self.gate_pass), "update_container_status"),
			patch("icd_tz.icd_tz.doctype.gate_pass.gate_pass.queue_delivery"),
			patch.object(frappe, "enqueue"),
		):
			self.gate_pass.on_update_after_submit()

		self.assertTrue(frappe.db.exists(DOCTYPE, {"gate_pass": self.gate_pass.name}))

	def test_gate_pass_not_confirmed_queues_nothing(self):
		self.gate_pass.workflow_state = "Approved"
		with patch.object(type(self.gate_pass), "validate_pending_payments"):
			self.gate_pass.on_update_after_submit()

		self.assertFalse(frappe.db.exists(DOCTYPE, {"gate_pass": self.gate_pass.name}))

	def test_carry_out_is_registered_and_submitted(self):
		record = self.run_report()

		# the carry-out holding the container, not the first one at our ICD
		self.assertEqual(record.status, "Reported")
		self.assertEqual((record.cro_base_no, record.warehouse_code), (BASE_NO, OUR_PLACE))
		self.assertIn("A01", record.submission_response)
		(_, registered), (_, submitted) = self.tanesw.sent
		row = registered["croCntrRList"][0]
		self.assertEqual((row["cntrNo"], row["cntrSizeCd"]), (self.gate_pass.container_no, "22G1"))
		self.assertEqual(row["vhclNo"], self.gate_pass.truck)
		self.assertEqual(submitted["aprvDt"], "2026-12-01")
		self.assertNotIn("xptdCroCntrRList", submitted)

	def test_container_on_no_carry_out_fails(self):
		self.tanesw.containers[BASE_NO] = "_TOTHERBOX"
		record = self.run_report()

		self.assertEqual(record.status, "Failed")
		self.assertIn("no carry-out waiting", record.message)
		self.assertTrue(
			frappe.db.exists(
				"Error Log", {"reference_doctype": "Gate Pass", "reference_name": self.gate_pass.name}
			)
		)

	def test_no_waiting_carry_out_fails(self):
		with patch.object(carry_out, "get_carry_out_list", lambda client, **kwargs: {}):
			record = self.run_report()

		self.assertEqual(record.status, "Failed")
		self.assertIn("no carry-out waiting", record.message)

	def test_a_queued_report_is_not_sent_once_writes_are_off(self):
		self.queue()
		set_test_icd_setting({"enable_tanesw_carry_out_reports": 0}, self.company)
		record = self.get_record()
		record.db_set("crn", CRN)
		CarryoutSender(record.name).run()
		record = self.get_record()

		self.assertEqual(record.status, "Failed")
		self.assertEqual(self.tanesw.sent, [])

	def test_failed_report_can_be_sent_again(self):
		self.tanesw.containers[BASE_NO] = "_TOTHERBOX"
		record = self.run_report()

		with patch.object(frappe, "enqueue") as enqueue:
			carry_out.report_again(record.name)

		self.assertEqual(self.get_record().status, "Queued")
		self.assertTrue(enqueue.called)
		self.assertRaises(frappe.ValidationError, carry_out.report_again, record.name)

	def test_resend_after_a_failed_submit_does_not_register_again(self):
		def failing_submit(client, payload):
			raise frappe.ValidationError("TANeSW returned HTTP 500")

		with patch.object(carry_out, "submit_carry_out", failing_submit):
			record = self.run_report()
		self.assertEqual((record.status, record.is_registered, record.cro_base_no), ("Failed", 1, BASE_NO))

		CarryoutSender(record.name).run()

		self.assertEqual(self.get_record().status, "Reported")
		self.assertEqual([step for step, _ in self.tanesw.sent], ["register", "submit"])

	def test_outage_waits_and_is_resent_after_the_pause(self):
		def unreachable(client, **kwargs):
			raise TANeSWUnreachable("TANeSW did not answer")

		with patch.object(carry_out, "get_carry_out_list", unreachable):
			record = self.run_report()
		self.assertEqual(record.status, "Waiting for TANeSW")

		with patch.object(Outage, "is_paused", True), patch.object(frappe, "enqueue") as enqueue:
			carry_out.resend_waiting_carry_outs()
		self.assertFalse(enqueue.called)

		with patch.object(frappe, "enqueue") as enqueue:
			carry_out.resend_waiting_carry_outs()
		self.assertEqual(enqueue.call_args.kwargs["name"], record.name)

	def test_header_payload_drops_detail_lists(self):
		payload = get_header_payload({"croBaseNo": BASE_NO, "aprvDt": "20261201", "wrhsCroCntrLst": []})

		self.assertEqual(payload, {"croBaseNo": BASE_NO, "aprvDt": "2026-12-01"})

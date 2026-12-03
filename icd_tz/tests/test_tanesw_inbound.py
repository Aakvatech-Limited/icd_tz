from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from icd_tz.tanesw import inbound
from icd_tz.tanesw.api.client import TANeSWNotFound
from icd_tz.tanesw.api.outage import TANeSWUnreachable
from icd_tz.tanesw.inbound import DOCTYPE, Inbound
from icd_tz.tests.utils import get_test_company, set_test_icd_setting

OUR_PLACE = "_TICD01"
INBOUND_NO = "_TSTD10"


class FakeTANeSW:
	"""Stands in for the carry-in list at our ICD and the Simple Transfers behind it"""

	def __init__(self, container_no: str):
		self.carry_ins = [
			{"reffNo": INBOUND_NO, "wrhsCd": OUR_PLACE},
			{"reffNo": "_TSTD11", "wrhsCd": OUR_PLACE},
			{"reffNo": "_TDCL01", "wrhsCd": OUR_PLACE},
		]
		self.transfers = {
			INBOUND_NO: {
				"dclrNo": INBOUND_NO,
				"prcssStatCd": "D06",
				"crn": "_TCRN10",
				"mrn": "_TMRN10",
				"dptrWrhsCd": "_TOTHERICD",
				"dstnWrhsCd": OUR_PLACE,
				"trsfStrtDt": "2026-01-01 00:00:00",
				"trsfSimplCntrRList": [
					{"cntrNo": container_no, "cntrSizeCd": "22G1"},
					{"cntrNo": "_TNOTHERE"},
				],
			},
			# a transfer away from us that TANeSW also lists
			"_TSTD11": {"dclrNo": "_TSTD11", "dptrWrhsCd": OUR_PLACE, "dstnWrhsCd": "_TOTHERICD"},
		}
		self.read = []

	def get_carry_in_list(self, client, **kwargs):
		return {"wrhsCriList": {"content": self.carry_ins, "totalPages": 1}}

	def get_simple_transfer(self, client, declaration_no):
		self.read.append(declaration_no)
		return {"trsfSimpl": {"content": self.transfers.get(declaration_no) or {}}}


class TestInboundTransferSync(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		set_test_icd_setting(
			{"enable_tanesw_read_sync": 1, "tanesw_delivery_place_code": OUR_PLACE}, self.company
		)
		self.received = frappe.db.get_value(
			"Container Reception", {"company": self.company, "docstatus": 1}, "container_no"
		)
		self.tanesw = FakeTANeSW(self.received)
		for name in ("get_carry_in_list", "get_simple_transfer"):
			patcher = patch.object(inbound, name, getattr(self.tanesw, name))
			patcher.start()
			self.addCleanup(patcher.stop)

		frappe.get_doc(
			{"doctype": "Transfer Declaration", "company": self.company, "declaration_no": "_TDCL01"}
		).insert()

	def tearDown(self):
		frappe.db.rollback()

	def run_sync(self) -> list[str]:
		return Inbound(self.company).run("2026-01-01", "2026-12-31")

	def get_transfer(self):
		return frappe.get_doc(DOCTYPE, {"company": self.company, "declaration_no": INBOUND_NO})

	def test_transfer_to_our_icd_is_recorded(self):
		self.run_sync()

		transfer = self.get_transfer()
		self.assertEqual((transfer.direction, transfer.status), ("Inbound", "D06"))
		self.assertEqual(
			(transfer.from_warehouse_code, transfer.to_warehouse_code), ("_TOTHERICD", OUR_PLACE)
		)
		self.assertEqual([row.container_no for row in transfer.containers], [self.received, "_TNOTHERE"])

	def test_received_containers_are_marked(self):
		self.run_sync()

		statuses = {row.container_no: row.status for row in self.get_transfer().containers}
		self.assertEqual(statuses, {self.received: "Received", "_TNOTHERE": "Expected"})

	def test_our_own_declarations_and_outbound_transfers_are_left_out(self):
		self.run_sync()

		self.assertNotIn("_TDCL01", self.tanesw.read)
		self.assertFalse(frappe.db.exists(DOCTYPE, {"company": self.company, "declaration_no": "_TSTD11"}))

	def test_sync_again_updates_instead_of_duplicating(self):
		self.run_sync()
		self.tanesw.transfers[INBOUND_NO]["prcssStatCd"] = "G07"
		self.run_sync()

		self.assertEqual(frappe.db.count(DOCTYPE, {"company": self.company, "declaration_no": INBOUND_NO}), 1)
		self.assertEqual(self.get_transfer().status, "G07")

	def test_reference_that_is_not_a_simple_transfer_is_skipped_quietly(self):
		read = self.tanesw.get_simple_transfer

		def not_found(client, declaration_no):
			if declaration_no == "_TSTD11":
				frappe.throw("TANeSW resource not found", exc=TANeSWNotFound)
			return read(client, declaration_no)

		errors = frappe.db.count("Error Log")
		with patch.object(inbound, "get_simple_transfer", not_found):
			names = self.run_sync()

		self.assertEqual(len(names), 1)
		self.assertEqual(frappe.db.count("Error Log"), errors)

	def test_one_failing_reference_does_not_stop_the_others(self):
		read = self.tanesw.get_simple_transfer

		def failing(client, declaration_no):
			if declaration_no == "_TSTD11":
				raise frappe.ValidationError("TANeSW returned HTTP 500")
			return read(client, declaration_no)

		with patch.object(inbound, "get_simple_transfer", failing):
			names = self.run_sync()

		self.assertEqual(len(names), 1)

	def test_outage_stops_the_run_quietly(self):
		def unreachable(client, **kwargs):
			raise TANeSWUnreachable("TANeSW did not answer")

		with patch.object(inbound, "get_carry_in_list", unreachable):
			inbound.run_inbound_transfer_sync(self.company)

		self.assertFalse(frappe.db.exists(DOCTYPE, {"company": self.company, "declaration_no": INBOUND_NO}))

	def test_scheduler_queues_one_job_per_read_sync_company(self):
		with (
			patch.object(inbound, "get_read_sync_companies", return_value=[self.company]),
			patch.object(frappe, "enqueue") as enqueue,
		):
			inbound.enqueue_inbound_transfer_syncs()

		self.assertEqual(enqueue.call_args.kwargs["company"], self.company)
		self.assertTrue(enqueue.call_args.kwargs["deduplicate"])

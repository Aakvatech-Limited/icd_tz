import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from icd_tz.patches.create_tanesw_user_role import TANESW_USER_ROLE
from icd_tz.tanesw.api import transfer, transfer_declaration
from icd_tz.tanesw.api.transfer import get_write_result
from icd_tz.tanesw.api.transfer_declaration import DOCTYPE, DeclarationSender
from icd_tz.tests.utils import get_test_company, set_test_icd_setting

MRN = "_TMRN01"
DECLARATION_NO = "_TDCL01"
TEST_USER = "tanesw-declarations@example.com"
CONTAINER = {"cntrNo": "_TCNT001", "cntrSizeCd": "22G1", "crn": "_TCRN01", "mblNo": "_TBL01"}


class FakeTANeSW:
	"""Stands in for the TANeSW transfer declaration calls and records what was sent"""

	def __init__(self):
		self.sent = []
		self.check_messages = []

	def get_available_containers(self, client, mrn, declaration_no=""):
		return {"cntrLstData": {"content": [CONTAINER, {"cntrNo": "_TCNT002"}]}}

	def get_declaration_template(self, client, mrn):
		return {"trsfIcdDcla": {"content": {"dptrWrhsCd": "_TPORT", "arvlWrhsCd": "_TICD01"}}}

	def check_containers(self, client, payload):
		self.sent.append(("check", payload))
		return self.check_messages

	def save_declaration(self, client, payload):
		self.sent.append(("save", payload))
		return {"dclrNo": DECLARATION_NO, "prcssStatCd": "A01"}

	def submit_declaration(self, client, payload):
		self.sent.append(("submit", payload))
		return {"dclrNo": DECLARATION_NO, "prcssStatCd": "A04"}

	def delete_declaration(self, client, declaration_no):
		self.sent.append(("delete", declaration_no))
		return {}


class TestTransferDeclaration(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		set_test_icd_setting(
			{
				"enable_tanesw_transfer_declarations": 1,
				"tanesw_user_role": TANESW_USER_ROLE,
			},
			self.company,
		)
		self.tanesw = FakeTANeSW()
		for name in (
			"get_available_containers",
			"get_declaration_template",
			"check_containers",
			"save_declaration",
			"submit_declaration",
			"delete_declaration",
		):
			patcher = patch.object(transfer_declaration, name, getattr(self.tanesw, name))
			patcher.start()
			self.addCleanup(patcher.stop)

		sync = patch.object(transfer_declaration.MirrorSync, "sync_transfer_declaration")
		self.sync_transfer_declaration = sync.start()
		self.addCleanup(sync.stop)

		self.doc = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"company": self.company,
				"mrn": MRN,
				"transfer_start_date": "2026-12-04",
				"transfer_end_date": "2026-12-10",
				"vehicles": [
					{"driver_name": "_Test Driver", "driver_license": "_TLIC01", "driving_type": "OWN"}
				],
			}
		).insert()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def declaration(self) -> DeclarationSender:
		return DeclarationSender(self.doc.name)

	def add_container(self):
		transfer_declaration.add_containers(self.doc.name, [CONTAINER])

	def test_available_containers_leave_out_those_on_the_declaration(self):
		self.assertEqual(len(transfer_declaration.get_containers(self.doc.name)), 2)

		self.add_container()

		self.assertEqual(
			[row["cntrNo"] for row in transfer_declaration.get_containers(self.doc.name)], ["_TCNT002"]
		)

	def test_containers_are_checked_and_kept_with_their_tanesw_row(self):
		self.add_container()

		row = frappe.get_doc(DOCTYPE, self.doc.name).containers[0]
		self.assertEqual((row.container_no, row.container_size), ("_TCNT001", "22G1"))
		self.assertEqual(json.loads(row.tanesw_row)["crn"], "_TCRN01")
		self.assertEqual(self.tanesw.sent[0][1]["cagDclrTpCd"], "CDD")

	def test_refused_containers_are_not_added(self):
		self.tanesw.check_messages = [{"msg": "Container already declared"}]

		self.assertRaises(frappe.ValidationError, self.add_container)
		self.assertEqual(frappe.get_doc(DOCTYPE, self.doc.name).containers, [])

	def test_save_keeps_the_declaration_number(self):
		self.add_container()
		transfer_declaration.save_to_tanesw(self.doc.name)

		doc = frappe.get_doc(DOCTYPE, self.doc.name)
		self.assertEqual((doc.declaration_no, doc.status), (DECLARATION_NO, "A01"))
		_, payload = self.tanesw.sent[-1]
		self.assertEqual(payload["dptrWrhsCd"], "_TPORT")
		self.assertEqual(payload["trsfIcdCntrRList"], [CONTAINER])
		self.assertEqual(payload["trsfIcdVhclRList"][0]["drvrLcneNo"], "_TLIC01")

	def test_submit_needs_containers(self):
		self.assertRaises(frappe.ValidationError, transfer_declaration.submit_to_tanesw, self.doc.name)
		self.assertEqual(self.tanesw.sent, [])

	def test_submit_sends_and_reads_back_the_declaration(self):
		self.add_container()
		transfer_declaration.submit_to_tanesw(self.doc.name)

		self.assertEqual(self.tanesw.sent[-1][0], "submit")
		self.assertEqual(frappe.db.get_value(DOCTYPE, self.doc.name, "declaration_no"), DECLARATION_NO)
		self.sync_transfer_declaration.assert_called_once_with(DECLARATION_NO)

	def test_failed_read_back_keeps_the_declaration_number(self):
		self.add_container()
		self.sync_transfer_declaration.side_effect = frappe.ValidationError("TANeSW returned HTTP 500")
		transfer_declaration.submit_to_tanesw(self.doc.name)

		self.assertEqual(frappe.db.get_value(DOCTYPE, self.doc.name, "declaration_no"), DECLARATION_NO)
		self.assertTrue(
			frappe.db.exists("Error Log", {"reference_doctype": DOCTYPE, "reference_name": self.doc.name})
		)

	def test_writes_off_sends_nothing(self):
		set_test_icd_setting({"enable_tanesw_transfer_declarations": 0}, self.company)

		self.assertRaises(frappe.ValidationError, transfer_declaration.save_to_tanesw, self.doc.name)
		self.assertEqual(self.tanesw.sent, [])

	def test_other_writes_on_do_not_send_a_declaration(self):
		set_test_icd_setting(
			{
				"enable_tanesw_carry_in_reports": 1,
				"enable_tanesw_stripping_reports": 1,
				"enable_tanesw_carry_out_reports": 1,
				"enable_tanesw_inspection_bookings": 1,
				"enable_tanesw_transfer_declarations": 0,
			},
			self.company,
		)

		self.assertRaises(frappe.ValidationError, transfer_declaration.save_to_tanesw, self.doc.name)
		self.assertEqual(self.tanesw.sent, [])

	def test_submitted_declaration_can_no_longer_change(self):
		frappe.db.set_value(DOCTYPE, self.doc.name, "status", "D06")

		self.assertRaises(frappe.ValidationError, transfer_declaration.save_to_tanesw, self.doc.name)
		doc = frappe.get_doc(DOCTYPE, self.doc.name)
		doc.transfer_end_date = "2026-12-20"
		self.assertRaises(frappe.ValidationError, doc.save)

	def test_sync_still_updates_a_submitted_declaration(self):
		frappe.db.set_value(DOCTYPE, self.doc.name, "status", "D06")
		doc = frappe.get_doc(DOCTYPE, self.doc.name)
		doc.status = "G07"
		doc.flags.from_tanesw = True
		doc.save()

		self.assertEqual(frappe.db.get_value(DOCTYPE, self.doc.name, "status"), "G07")

	def test_delete_removes_it_here_and_on_tanesw(self):
		frappe.db.set_value(DOCTYPE, self.doc.name, "declaration_no", DECLARATION_NO)
		transfer_declaration.delete_on_tanesw(self.doc.name)

		self.assertEqual(self.tanesw.sent, [("delete", DECLARATION_NO)])
		self.assertFalse(frappe.db.exists(DOCTYPE, self.doc.name))

	def test_vehicle_needs_number_and_c45_unless_own(self):
		self.doc.append(
			"vehicles", {"driver_name": "_T", "driver_license": "_TLIC02", "driving_type": "VEHC"}
		)

		self.assertRaises(frappe.ValidationError, self.doc.save)

	def test_user_without_the_role_is_refused(self):
		if not frappe.db.exists("User", TEST_USER):
			frappe.get_doc(
				{"doctype": "User", "email": TEST_USER, "first_name": "Declarations", "send_welcome_email": 0}
			).insert()
		frappe.set_user(TEST_USER)

		self.assertRaises(frappe.PermissionError, transfer_declaration.save_to_tanesw, self.doc.name)

	def test_tanesw_validation_errors_are_raised(self):
		response = {
			transfer.DECLARATION_RESULT: {
				"content": {"error": True, "indvErrList": [{"errMsg": "Transfer period is closed"}]}
			}
		}

		with self.assertRaises(frappe.ValidationError) as raised:
			get_write_result(response)
		self.assertIn("Transfer period is closed", str(raised.exception))

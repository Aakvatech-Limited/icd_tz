from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from icd_tz.patches.create_tanesw_user_role import TANESW_USER_ROLE
from icd_tz.tanesw.api import declaration_change
from icd_tz.tanesw.api.declaration_change import (
	DOCTYPE,
	ChangeSender,
	get_vehicle_row,
	is_removed_by_our_change,
)
from icd_tz.tests.utils import get_test_company, set_test_icd_setting

MRN = "_TMRN30"
DECLARATION_NO = "_TDCL30"
CHANGE_NO = "_TAMD30"
KEPT, REMOVED = "_TCNT301", "_TCNT302"
VEHICLE = {"drvrNm": "Juma", "drvrLcneNo": "_TLIC1", "drivTpCd": "VEHC", "c45No": "_TC45", "vhclNo": "_TT1"}


class FakeTANeSW:
	"""Stands in for the TANeSW amendment and cancellation calls and records what was sent"""

	def __init__(self):
		self.sent = []
		self.status = "A04"
		self.start = {
			"dclrNo": DECLARATION_NO,
			"mrn": MRN,
			"crn": "_TCRN30",
			"cgmeDclrAmdMDto": {"dclrAmdItmRList": []},
			"trsfIcdCntrRList": [{"cntrNo": KEPT, "cntrSizeCd": "22G1"}, {"cntrNo": REMOVED}],
			"trsfIcdVhclRList": [VEHICLE],
		}

	def get_amendment_start(self, client, declaration_no):
		return {"trsfIcdAmdInit": {"content": self.start}}

	def get_cancellation_start(self, client, declaration_no):
		return {"trsfIcdCnclDcla": {"content": self.start}}

	def save_amendment(self, client, payload):
		self.sent.append(("save", payload))
		return {"cgmeDclrAmdMDto": {"amdDclrNo": CHANGE_NO, "prcssStatCd": "A01"}}

	def submit_amendment(self, client, payload):
		self.sent.append(("submit", payload))
		return {"cgmeDclrAmdMDto": {"amdDclrNo": CHANGE_NO, "prcssStatCd": "A04"}}

	def save_cancellation(self, client, payload):
		self.sent.append(("save", payload))
		return {"cnclDclrNo": "_TCNL30", "prcssStatCd": "A01"}

	def delete_cancellation(self, client, cancellation_no):
		self.sent.append(("delete", cancellation_no))
		return {}

	def get_amendment(self, client, amendment_no):
		return {"trsfIcdAmdDcla": {"content": {"cgmeDclrAmdMDto": {"prcssStatCd": self.status}}}}


class TestTransferDeclarationChange(FrappeTestCase):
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
			"get_amendment_start",
			"get_cancellation_start",
			"save_amendment",
			"submit_amendment",
			"save_cancellation",
			"delete_cancellation",
			"get_amendment",
		):
			patcher = patch.object(declaration_change, name, getattr(self.tanesw, name))
			patcher.start()
			self.addCleanup(patcher.stop)

		sync = patch.object(declaration_change.MirrorSync, "sync_transfer_declaration")
		self.sync_transfer_declaration = sync.start()
		self.addCleanup(sync.stop)

		frappe.db.delete("Transfer Declaration", {"declaration_no": DECLARATION_NO})
		self.declaration = frappe.get_doc(
			{
				"doctype": "Transfer Declaration",
				"company": self.company,
				"declaration_no": DECLARATION_NO,
				"mrn": MRN,
				"status": "D06",
			}
		)
		self.declaration.flags.from_tanesw = True
		self.declaration.insert(ignore_permissions=True)

	def tearDown(self):
		frappe.db.rollback()

	def start(self, change_type="Amendment"):
		name = declaration_change.start_change(self.declaration.name, change_type)
		change = frappe.get_doc(DOCTYPE, name)
		change.reason = "Wrong truck"
		change.save()
		return change

	def test_change_is_loaded_from_the_approved_declaration(self):
		change = self.start()

		self.assertEqual(
			(change.company, change.mrn, change.declaration_no), (self.company, MRN, DECLARATION_NO)
		)
		self.assertEqual([row.container_no for row in change.containers], [KEPT, REMOVED])
		self.assertEqual(change.vehicles[0].vehicle_no, "_TT1")

	def test_only_an_approved_declaration_without_an_open_change_can_change(self):
		self.start()
		self.assertRaises(
			frappe.ValidationError, declaration_change.start_change, self.declaration.name, "Cancellation"
		)

		self.declaration.db_set("status", "A04")
		frappe.db.delete(DOCTYPE, {"transfer_declaration": self.declaration.name})
		self.assertRaises(
			frappe.ValidationError, declaration_change.start_change, self.declaration.name, "Amendment"
		)

	def test_amendment_marks_removed_containers_and_new_vehicles(self):
		change = self.start()
		change.containers[1].is_removed = 1
		change.append("vehicles", {"driver_name": "Ali", "driver_license": "_TLIC2", "driving_type": "OWN"})
		change.save()

		declaration_change.save_to_tanesw(change.name)

		((_, payload),) = self.tanesw.sent
		self.assertEqual([row["dtlAmdTpCd"] for row in payload["afCntrRList"]], ["O", "D"])
		self.assertEqual([row["dtlAmdTpCd"] for row in payload["afVhclRList"]], ["O", "A"])
		self.assertEqual(len(payload["bfVhclRList"]), 1)
		self.assertEqual((payload["reffDclrNo"], payload["amdRsn"]), (DECLARATION_NO, "Wrong truck"))
		change.reload()
		self.assertEqual((change.change_no, change.status), (CHANGE_NO, "A01"))

	def test_edited_vehicle_is_changed(self):
		change = self.start()
		change.vehicles[0].vehicle_no = "_TT9"

		self.assertEqual(get_vehicle_row(change.vehicles[0])["dtlAmdTpCd"], "C")
		self.assertEqual(get_vehicle_row(change.vehicles[0])["vhclNo"], "_TT9")

	def test_submit_needs_a_saved_change_and_reads_back_the_approval(self):
		change = self.start()
		self.assertRaises(frappe.ValidationError, declaration_change.submit_to_tanesw, change.name)

		declaration_change.save_to_tanesw(change.name)
		self.tanesw.status = "D06"
		declaration_change.submit_to_tanesw(change.name)

		self.assertEqual(frappe.db.get_value(DOCTYPE, change.name, "status"), "D06")
		self.sync_transfer_declaration.assert_called_once_with(DECLARATION_NO)
		self.assertRaises(frappe.ValidationError, declaration_change.save_to_tanesw, change.name)

	def test_cancellation_sends_the_comment_and_deletes_its_draft(self):
		change = self.start("Cancellation")
		declaration_change.save_to_tanesw(change.name)
		((_, payload),) = self.tanesw.sent
		self.assertEqual((payload["reffDclrNo"], payload["cnclCn"]), (DECLARATION_NO, "Wrong truck"))

		declaration_change.delete_on_tanesw(change.name)

		self.assertEqual(self.tanesw.sent[-1], ("delete", "_TCNL30"))
		self.assertFalse(frappe.db.exists(DOCTYPE, change.name))

	def test_writes_off_sends_nothing(self):
		change = self.start()
		set_test_icd_setting({"enable_tanesw_transfer_declarations": 0}, self.company)

		self.assertRaises(frappe.ValidationError, declaration_change.save_to_tanesw, change.name)
		self.assertEqual(self.tanesw.sent, [])

	def test_other_writes_on_do_not_send_a_change(self):
		change = self.start()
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

		self.assertRaises(frappe.ValidationError, declaration_change.save_to_tanesw, change.name)
		self.assertEqual(self.tanesw.sent, [])

	def test_scheduled_read_back_follows_submitted_changes(self):
		change = self.start()
		change.db_set({"change_no": CHANGE_NO, "status": "A04"})
		self.tanesw.status = "D09"

		declaration_change.refresh_submitted_changes(self.company)

		self.assertEqual(frappe.db.get_value(DOCTYPE, change.name, "status"), "D09")
		self.sync_transfer_declaration.assert_not_called()

	def test_removed_container_is_ours_only_once_approved(self):
		change = self.start()
		change.containers[1].is_removed = 1
		change.save()
		self.assertFalse(is_removed_by_our_change(self.company, MRN, REMOVED))

		change.db_set("status", "D06")
		self.assertTrue(is_removed_by_our_change(self.company, MRN, REMOVED))
		self.assertFalse(is_removed_by_our_change(self.company, MRN, KEPT))

		change.db_set("change_type", "Cancellation")
		self.assertTrue(is_removed_by_our_change(self.company, MRN, KEPT))

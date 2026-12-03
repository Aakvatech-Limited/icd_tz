from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from icd_tz.patches.create_tanesw_user_role import TANESW_USER_ROLE
from icd_tz.tanesw import sync
from icd_tz.tanesw.api.client import get_read_sync_companies
from icd_tz.tanesw.api.outage import Outage
from icd_tz.tanesw.sync import MirrorSync
from icd_tz.tests.utils import get_test_company, set_test_icd_setting

MRN = "_T26TZDL001"
TEST_USER = "tanesw-sync@example.com"
TRANSFER = {
	"dclrNo": "_TDCL0001",
	"mrn": MRN,
	"crn": "_TCRN0001",
	"prcssStatCd": "A",
	"dptrWrhsCd": "WTTZDL008",
	"arvlWrhsCd": "WTTZDL099",
	"trsfStrtDt": "2026-11-30 08:00:00",
	"trsfIcdCntrRList": [
		{"cntrNo": "_TBOX0000001", "cntrSizeCd": "22G1", "sealNo": "S1", "mblNo": "_TBL01"},
		{"cntrNo": "_TBOX0000002", "cntrSizeCd": "45G1", "sealNo": "S2", "mblNo": "_TBL01"},
	],
}
BOOKING = {
	"tansadInfo": {"tansadDt": "2026-11-28", "coNm": "Test Consignee", "sltvRsltCd": "R"},
	"blInfo": {"mrn": MRN, "mblNo": "_TBL01", "blGwght": 21000},
	"cntrInfo": [{"cntrNo": "_TBOX0000001", "cntrSzCd": "22G1", "cntrGwght": 21000}],
}


def fake_search(client, page=0, **kwargs):
	return {"trsfIcdDclaTrgtList": {"content": [{"dclrNo": TRANSFER["dclrNo"]}] if page == 0 else []}}


@patch.object(sync, "search_transfers", fake_search)
@patch.object(sync, "get_transfer_detail", lambda client, number: {"trsfIcdDcla": {"content": TRANSFER}})
@patch.object(sync, "get_booking_detail", lambda client, tansad_no: BOOKING)
class TestTANeSWSync(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		set_test_icd_setting(
			{"enable_tanesw_read_sync": 1, "tanesw_user_role": TANESW_USER_ROLE}, self.company
		)
		self.sync = MirrorSync(self.company)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_allocation_fills_allocation_and_containers(self):
		names = self.sync.sync_transfer_declarations("2026-11-01", "2026-11-30")

		allocation = frappe.get_doc("Transfer Declaration", names[0])
		self.assertEqual(allocation.company, self.company)
		self.assertEqual(allocation.place_of_destination, "WTTZDL099")
		self.assertEqual(str(allocation.transfer_start_date), "2026-11-30")
		self.assertEqual(
			[row.container_no for row in allocation.containers], ["_TBOX0000001", "_TBOX0000002"]
		)
		self.assertEqual(frappe.parse_json(allocation.containers[0].tanesw_row)["cntrNo"], "_TBOX0000001")

		containers = frappe.get_all(
			"TANeSW Container",
			filters={"mrn": MRN, "company": self.company},
			fields=["container_no", "transfer_declaration", "crn"],
			order_by="container_no",
		)
		self.assertEqual(len(containers), 2)
		self.assertEqual(containers[0].transfer_declaration, allocation.name)
		self.assertEqual(containers[0].crn, "_TCRN0001")

	def test_sync_again_updates_instead_of_duplicating(self):
		self.sync.sync_transfer_declarations("2026-11-01", "2026-11-30")
		self.sync.sync_transfer_declarations("2026-11-01", "2026-11-30")

		self.assertEqual(frappe.db.count("Transfer Declaration", {"declaration_no": TRANSFER["dclrNo"]}), 1)
		self.assertEqual(frappe.db.count("TANeSW Container", {"mrn": MRN}), 2)

	def test_declaration_is_read_by_tansad(self):
		declaration = self.sync.sync_declaration("_TTANSAD01")

		self.assertEqual(declaration.company, self.company)
		self.assertEqual(declaration.consignee_name, "Test Consignee")
		self.assertEqual(declaration.mrn, MRN)
		self.assertEqual(declaration.containers[0].container_no, "_TBOX0000001")
		self.assertTrue(declaration.last_synced)

	def test_disabled_read_sync_refuses(self):
		set_test_icd_setting({"enable_tanesw_read_sync": 0}, self.company)
		self.sync = MirrorSync(self.company)

		self.assertRaises(frappe.ValidationError, self.sync.client.check_read_allowed)

	def as_test_user(self, *roles: str):
		if not frappe.db.exists("User", TEST_USER):
			frappe.get_doc(
				{"doctype": "User", "email": TEST_USER, "first_name": "Sync", "send_welcome_email": 0}
			).insert()
		user = frappe.get_doc("User", TEST_USER)
		user.remove_roles(*frappe.get_roles(TEST_USER))
		user.add_roles(*roles)
		frappe.set_user(TEST_USER)

	def test_allocation_without_mrn_is_refused(self):
		detail = {**TRANSFER, "mrn": None}
		with patch.object(
			sync, "get_transfer_detail", lambda client, number: {"trsfIcdDcla": {"content": detail}}
		):
			self.assertRaises(frappe.ValidationError, self.sync.sync_transfer_declaration, TRANSFER["dclrNo"])

		self.assertFalse(frappe.db.exists("Transfer Declaration", {"declaration_no": TRANSFER["dclrNo"]}))

	def test_endpoints_refuse_user_without_the_role(self):
		self.as_test_user()

		self.assertRaises(frappe.PermissionError, sync.sync_declaration, self.company, "_TTANSAD01")
		self.assertRaises(
			frappe.PermissionError, sync.sync_transfer_declarations, self.company, "2026-11-01", "2026-11-30"
		)

	def test_endpoints_refuse_when_read_sync_is_off(self):
		set_test_icd_setting({"enable_tanesw_read_sync": 0}, self.company)

		self.assertRaises(frappe.ValidationError, sync.sync_declaration, self.company, "_TTANSAD01")
		self.assertRaises(
			frappe.ValidationError,
			sync.run_transfer_declaration_sync,
			self.company,
			"2026-11-01",
			"2026-11-30",
		)

	def test_endpoints_sync_for_a_tanesw_user(self):
		self.as_test_user(TANESW_USER_ROLE)

		name = sync.sync_declaration(self.company, "_TTANSAD01")
		self.assertEqual(frappe.db.get_value("Customs Declaration", name, "tansad_no"), "_TTANSAD01")

		with patch.object(frappe, "enqueue") as enqueue:
			sync.sync_transfer_declarations(self.company, "2026-11-01", "2026-11-30")
		self.assertIs(enqueue.call_args.args[0], sync.run_transfer_declaration_sync)

		sync.run_transfer_declaration_sync(
			**{key: enqueue.call_args.kwargs[key] for key in ("company", "date_from", "date_to")}
		)
		self.assertTrue(frappe.db.exists("Transfer Declaration", {"declaration_no": TRANSFER["dclrNo"]}))

	def test_tanesw_user_reads_but_cannot_create(self):
		self.sync.sync_declaration("_TTANSAD01")
		self.as_test_user(TANESW_USER_ROLE)

		self.assertTrue(frappe.has_permission("Customs Declaration", "read"))
		self.assertFalse(frappe.has_permission("Customs Declaration", "create"))
		self.assertFalse(frappe.has_permission("Customs Declaration", "write"))

	def test_scheduled_sync_runs_for_companies_with_a_login(self):
		set_test_icd_setting({"tanesw_id": "_TID", "tanesw_password": "_TPWD"}, self.company)
		with patch.object(frappe, "enqueue") as enqueue:
			sync.enqueue_transfer_declaration_syncs()

		companies = [call.kwargs["company"] for call in enqueue.call_args_list]
		self.assertIn(self.company, companies)

	def test_scheduled_sync_skips_a_company_without_a_login(self):
		set_test_icd_setting({"tanesw_id": None}, self.company)
		self.assertNotIn(self.company, get_read_sync_companies())

	def test_scheduled_sync_skips_a_paused_company(self):
		set_test_icd_setting({"tanesw_id": "_TID", "tanesw_password": "_TPWD"}, self.company)
		with patch.object(Outage, "is_paused", True):
			self.assertNotIn(self.company, get_read_sync_companies())

	def test_one_failing_declaration_does_not_stop_the_others(self):
		def get_detail(client, number):
			if number == "_TDCL_BAD":
				raise frappe.ValidationError("TANeSW returned HTTP 500")
			return {"trsfIcdDcla": {"content": TRANSFER}}

		def search(client, page=0, **kwargs):
			rows = [{"dclrNo": "_TDCL_BAD"}, {"dclrNo": TRANSFER["dclrNo"]}]
			return {"trsfIcdDclaTrgtList": {"content": rows if page == 0 else []}}

		with (
			patch.object(sync, "get_transfer_detail", get_detail),
			patch.object(sync, "search_transfers", search),
		):
			names = self.sync.sync_transfer_declarations("2026-11-01", "2026-11-30")

		self.assertEqual(len(names), 1)
		self.assertTrue(
			frappe.db.exists("Error Log", {"reference_doctype": "Company", "reference_name": self.company})
		)

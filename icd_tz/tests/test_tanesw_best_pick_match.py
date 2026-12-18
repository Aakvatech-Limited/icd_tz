from unittest.mock import patch

import frappe
from frappe.model.document import Document
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from icd_tz.tanesw import best_pick
from icd_tz.tanesw.best_pick import DOCTYPE, BestPickMatcher, get_containers
from icd_tz.tests.test_port_expenses import BOX_20, BOX_40, make_manifest, set_discharge_date
from icd_tz.tests.utils import get_test_company, set_test_icd_setting

test_ignore = ["Company", "Cost Center"]

OUR_PLACE = "_TICD01"
MRN = "_TEST-MRN-EXP"
BASE_NO = "_TCRI50"
TRUCK, LICENSE = "T 123 ABC", "_TLIC50"
UNPAID = "icd_tz.icd_tz.doctype.container_movement_order.container_movement_order.get_unpaid_port_charges"


class FakeTANeSW:
	"""Stands in for the carry-ins TANeSW expects at our ICD, with the truck rows of the terminal handover"""

	def __init__(self):
		self.trucks = [
			{"vhclNo": TRUCK, "drvrLcneNo": LICENSE, "drvrNm": "Juma", "cntrInfo": f"{BOX_20} (22G1, SEAL9)"}
		]

	def get_carry_in_list(self, client, **kwargs):
		self.report_status = kwargs.get("report_status")
		return {
			"wrhsCriList": {
				"content": [
					{"criBaseNo": BASE_NO, "crn": "_TCRN50", "wrhsCd": OUR_PLACE, "mrn": MRN},
					{"criBaseNo": "_TOTHER", "crn": "_TCRN51", "wrhsCd": "_TOTHERICD", "mrn": MRN},
				]
			}
		}

	def get_carry_in_detail(self, client, crn, warehouse_code, base_no):
		return {"wrhsCriImp": {"content": {"mrn": MRN, "wrhsCriVhclList": self.trucks}}}


class TestBestPickMatch(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		set_test_icd_setting(
			{
				"enable_tanesw_read_sync": 1,
				"enable_tanesw_icd_link": 1,
				"tanesw_delivery_place_code": OUR_PLACE,
			},
			self.company,
		)
		manifest = make_manifest()
		manifest.submit()
		self.manifest = manifest.name
		set_discharge_date(self.manifest, BOX_20, add_days(nowdate(), -4))
		frappe.db.delete(DOCTYPE, {"company": self.company})
		self.tanesw = FakeTANeSW()
		for name in ("get_carry_in_list", "get_carry_in_detail"):
			patcher = patch.object(best_pick, name, getattr(self.tanesw, name))
			patcher.start()
			self.addCleanup(patcher.stop)
		# the transport masters of the orders are not on the test site
		for target, value in ((UNPAID, []),):
			patcher = patch(target, return_value=value)
			patcher.start()
			self.addCleanup(patcher.stop)
		links = patch.object(Document, "_validate_links")
		links.start()
		self.addCleanup(links.stop)

	def tearDown(self):
		frappe.db.rollback()

	def make_order(self, truck=TRUCK, license_no=LICENSE) -> str:
		order = frappe.get_doc(
			{
				"doctype": "Container Movement Order",
				"company": self.company,
				"manifest": self.manifest,
				"best_pick": 1,
				"truck": truck,
				"trailer": "_TTRL",
				"driver": "_TDRV",
				"driver_license": license_no,
				"transporter": "_TSUP",
				"movement_date": nowdate(),
				"icd_time_in": "08:00:00",
				"port_time_out": "07:00:00",
				"status": "Pending",
				"docstatus": 1,
			}
		)
		order.db_insert()
		return order.name

	def run_match(self):
		BestPickMatcher(self.company).run()
		return frappe.get_doc(DOCTYPE, {"company": self.company, "container_no": BOX_20})

	def test_containers_are_read_from_the_truck_row(self):
		self.assertEqual(
			get_containers(f"{BOX_20} (22G1, SEAL9), {BOX_40}"), [(BOX_20, "SEAL9"), (BOX_40, None)]
		)

	def test_one_fitting_order_gets_the_container(self):
		order = self.make_order()

		match = self.run_match()

		self.assertEqual((match.status, match.movement_order), ("Matched", order))
		self.assertEqual(self.tanesw.report_status, "N,P")
		self.assertEqual(frappe.db.get_value("Container Movement Order", order, "container_no"), BOX_20)
		self.assertEqual(frappe.db.count(DOCTYPE, {"company": self.company}), 1)

	def test_no_order_waits_and_matches_on_a_later_run(self):
		self.assertEqual(self.run_match().status, "Waiting")

		order = self.make_order(truck="t123-abc")

		self.assertEqual(self.run_match().movement_order, order)

	def test_a_carry_in_read_before_its_manifest_matches_once_the_manifest_arrives(self):
		# the carry-in is read while the MRN has no Manifest yet
		frappe.db.set_value("Manifest", self.manifest, "mrn", "_TEST-MRN-LATER")
		match = self.run_match()

		self.assertEqual((match.status, match.manifest), ("Waiting", None))
		self.assertIn("No manifest", match.message)

		# the Manifest of the MRN arrives
		frappe.db.set_value("Manifest", self.manifest, "mrn", MRN)
		order = self.make_order()
		match = self.run_match()

		self.assertEqual(
			(match.status, match.manifest, match.movement_order), ("Matched", self.manifest, order)
		)

	def test_several_orders_wait_for_a_user_and_never_take_the_oldest(self):
		first, second = self.make_order(), self.make_order()

		match = self.run_match()

		self.assertEqual(match.status, "Needs Selection")
		self.assertEqual(match.candidate_orders.split("\n"), [first, second])
		self.assertFalse(frappe.db.get_value("Container Movement Order", first, "container_no"))

		best_pick.set_on_order(match.name, second)

		self.assertEqual(frappe.db.get_value(DOCTYPE, match.name, "movement_order"), second)
		self.assertEqual(frappe.db.get_value("Container Movement Order", second, "container_no"), BOX_20)

	def test_another_drivers_order_never_fits(self):
		self.make_order(license_no="_TOTHERLIC")

		self.assertEqual(self.run_match().status, "Waiting")

	def test_only_a_candidate_order_can_be_chosen(self):
		self.make_order(), self.make_order()
		match = self.run_match()

		self.assertRaises(frappe.ValidationError, best_pick.set_on_order, match.name, "NOT-AN-ORDER")

	def test_refused_container_is_kept_as_failed(self):
		order = self.make_order()

		with patch(UNPAID, return_value=["Shore"]):
			match = self.run_match()

		self.assertEqual(match.status, "Failed")
		self.assertIn(order, match.message)
		self.assertFalse(frappe.db.get_value("Container Movement Order", order, "container_no"))
		self.assertEqual(self.run_match().status, "Matched")

	def test_scheduler_runs_only_with_the_switch_on(self):
		with (
			patch.object(best_pick, "get_read_sync_companies", return_value=[self.company]),
			patch.object(frappe, "enqueue") as enqueue,
		):
			best_pick.enqueue_best_pick_matches()
			self.assertEqual(enqueue.call_args.kwargs["company"], self.company)

			set_test_icd_setting({"enable_tanesw_icd_link": 0}, self.company)
			enqueue.reset_mock()
			best_pick.enqueue_best_pick_matches()
			self.assertFalse(enqueue.called)

from unittest.mock import patch

import frappe
from frappe.model.document import Document
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from icd_tz.tanesw import best_pick
from icd_tz.tanesw.best_pick import DOCTYPE, ORDER, BestPickMatcher
from icd_tz.tests.test_port_expenses import BOX_20, make_manifest, set_discharge_date
from icd_tz.tests.test_tanesw_best_pick_match import LICENSE, OUR_PLACE, UNPAID, FakeTANeSW
from icd_tz.tests.utils import get_test_company, set_test_icd_setting

test_ignore = ["Company", "Cost Center"]

# a plate of its own: the test site may hold Vehicles of the Best Pick test plate
TRUCK = "T 987 ZZZ"
TRAILER = "T 456 DEF"
TRANSPORTER = "_TSUP"


class TestTANeSWHandoverOrder(FrappeTestCase):
	"""No open Best Pick order fits the truck: a draft Movement Order is made from the handover"""

	def setUp(self):
		self.company = get_test_company()
		set_test_icd_setting(
			{
				"enable_tanesw_read_sync": 1,
				"enable_tanesw_icd_link": 1,
				"enable_tanesw_handover_orders": 1,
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
		self.tanesw.trucks[0].update({"vhclNo": TRUCK, "trlrNo": TRAILER})
		for name in ("get_carry_in_list", "get_carry_in_detail"):
			patcher = patch.object(best_pick, name, getattr(self.tanesw, name))
			patcher.start()
			self.addCleanup(patcher.stop)
		for patcher in (patch(UNPAID, return_value=[]), patch.object(Document, "_validate_links")):
			patcher.start()
			self.addCleanup(patcher.stop)

		frappe.db.delete("Vehicle", {"name": ("like", "\\_T%")})
		frappe.db.delete("Driver", {"name": ("like", "\\_T%")})
		self.make_vehicle("_TTRUCK", "(T987ZZZ)", is_truck=1)
		self.make_vehicle("_TTRAILER", TRAILER, is_trailer=1)
		self.make_driver("_TDRIVER", LICENSE)

	def tearDown(self):
		frappe.db.rollback()

	def run_match(self):
		BestPickMatcher(self.company).run()
		return frappe.get_doc(DOCTYPE, {"company": self.company, "container_no": BOX_20})

	def make_order(self) -> str:
		order = frappe.get_doc(
			{
				"doctype": ORDER,
				"company": self.company,
				"manifest": self.manifest,
				"best_pick": 1,
				"truck": TRUCK,
				"trailer": "_TTRL",
				"driver": "_TDRV",
				"driver_license": LICENSE,
				"transporter": TRANSPORTER,
				"movement_date": nowdate(),
				"icd_time_in": "08:00:00",
				"port_time_out": "07:00:00",
				"status": "Pending",
				"docstatus": 1,
			}
		)
		order.db_insert()
		return order.name

	def make_vehicle(self, name, plate, owner=TRANSPORTER, **flags):
		frappe.get_doc(
			{"doctype": "Vehicle", "name": name, "license_plate": plate, "vehicle_owner": owner, **flags}
		).db_insert()

	def make_driver(self, name, license_no):
		frappe.get_doc(
			{
				"doctype": "Driver",
				"name": name,
				"full_name": "Test Driver",
				"license_number": license_no,
				"status": "Active",
			}
		).db_insert()

	def get_drafts(self) -> list[str]:
		return frappe.get_all(ORDER, filters={"container_no": BOX_20, "docstatus": 0}, pluck="name")

	def test_a_handover_no_order_fits_makes_a_draft_order(self):
		match = self.run_match()

		self.assertEqual(self.get_drafts(), [match.movement_order])
		self.assertEqual(match.status, "Waiting")
		self.assertIn("Draft Movement Order", match.message)
		order = frappe.get_doc(ORDER, match.movement_order)
		self.assertEqual(
			(order.truck, order.trailer, order.driver, order.transporter, order.manifest, order.best_pick),
			("_TTRUCK", "_TTRAILER", "_TDRIVER", TRANSPORTER, self.manifest, 0),
		)

	def test_a_handover_read_before_its_manifest_gets_a_draft_once_the_manifest_arrives(self):
		mrn = frappe.db.get_value("Manifest", self.manifest, "mrn")
		frappe.db.set_value("Manifest", self.manifest, "mrn", "_TEST-MRN-LATER")

		match = self.run_match()

		self.assertIn("No manifest", match.message)
		self.assertEqual(self.get_drafts(), [])

		frappe.db.set_value("Manifest", self.manifest, "mrn", mrn)
		match = self.run_match()

		self.assertEqual(self.get_drafts(), [match.movement_order])
		self.assertEqual(
			frappe.db.get_value("Container Movement Order", match.movement_order, "manifest"), self.manifest
		)

	def test_a_later_run_keeps_the_one_draft(self):
		first = self.run_match().movement_order

		self.assertEqual(self.run_match().movement_order, first)
		self.assertEqual(self.get_drafts(), [first])

	def test_the_submitted_draft_is_matched(self):
		order = self.run_match().movement_order
		frappe.db.set_value(ORDER, order, "docstatus", 1)

		match = self.run_match()

		self.assertEqual((match.status, match.movement_order), ("Matched", order))

	def test_an_open_best_pick_order_is_filled_and_no_draft_is_made(self):
		order = self.make_order()

		self.assertEqual(self.run_match().movement_order, order)
		self.assertEqual(self.get_drafts(), [])

	def test_nothing_is_made_with_the_switch_off(self):
		set_test_icd_setting({"enable_tanesw_handover_orders": 0}, self.company)

		match = self.run_match()

		self.assertEqual(self.get_drafts(), [])
		self.assertIn("No open Best Pick order", match.message)

	def test_an_unregistered_truck_makes_nothing_and_says_what_to_fix(self):
		frappe.db.delete("Vehicle", {"name": "_TTRUCK"})

		match = self.run_match()

		self.assertEqual(self.get_drafts(), [])
		self.assertIn("is not registered", match.message)

	def test_a_truck_under_two_transporters_makes_nothing(self):
		self.make_vehicle("_TTRUCK2", TRUCK, owner="_TSUP2", is_truck=1)

		match = self.run_match()

		self.assertEqual(self.get_drafts(), [])
		self.assertIn("more than one", match.message)

	def test_an_unknown_driver_makes_nothing(self):
		frappe.db.delete("Driver", {"name": "_TDRIVER"})

		self.run_match()

		self.assertEqual(self.get_drafts(), [])

	def test_a_disabled_vehicle_is_not_used(self):
		frappe.db.set_value("Vehicle", "_TTRUCK", "disabled", 1)

		self.run_match()

		self.assertEqual(self.get_drafts(), [])
		self.assertEqual(frappe.db.count(DOCTYPE, {"company": self.company}), 1)

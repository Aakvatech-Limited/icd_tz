from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from icd_tz.patches.create_tanesw_user_role import TANESW_USER_ROLE
from icd_tz.tanesw.api import container
from icd_tz.tanesw.api.container import DOCTYPE, ContainerTracker, get_milestones
from icd_tz.tests.utils import get_test_company, get_test_icd_setting, set_test_icd_setting

OUR_PLACE = "_TICD01"
MRN = "_TMRN01"
CRN = "_TCRN01"
BOX = "_TBOX0000001"
TEST_USER = "tanesw-containers@example.com"


def event(code: str, day: int, warehouse: str = "_TPORT", name: str = "", number: str | None = None) -> dict:
	return {
		"cagTrkngPrcssCd": code,
		"cagTrkngPrcssCdNm": name or code,
		"prcssDt": f"{add_days(nowdate(), day)} 10:00:00",
		"wrhsCd": warehouse,
		"dclrNo": number,
	}


DISCHARGE = event("B21", -10)
DECLARE = event("F03", -9)
PORT_GATE_OUT = event("C61", -8, name="Gate Out Confirm")
OUR_CARRY_IN = event("C03", -7, OUR_PLACE, "Carry In Report Approved")


class FakeTANeSW:
	"""Stands in for the B/L, cargo search and container history calls, and counts the history calls"""

	def __init__(self):
		self.events = [DISCHARGE]
		self.event_code = "B21"
		self.history_calls = 0

	def get_bills_for_delivery_place(self, client, mrn, delivery_place_code):
		return [{"mblNo": "_TBL01", "crn": CRN, "cntrCnt": 1}] if mrn == MRN else []

	def search_crn(self, client, container_no=None, bl_no=None):
		item = {"cntrNo": BOX, "cntrSizeCd": "22G1", "cagTrkngPrcssCd": self.event_code}
		return {"trkngDtl": {"content": [{"crn": CRN, "blCntrLst": [item]}]}}

	def get_container_history(self, client, crn, container_no):
		self.history_calls += 1
		return {"trkngCntrDtl": {"content": {"cntrNo": container_no, "cntrPrcssLst": self.events}}}

	def move(self, *events: dict):
		self.events = [*self.events, *events]
		self.event_code = events[-1]["cagTrkngPrcssCd"]


class TestTANeSWContainerMilestones(FrappeTestCase):
	def test_status_follows_the_events(self):
		cases = (
			([], "Not Discharged"),
			([DISCHARGE], "At Terminal"),
			([DISCHARGE, DECLARE, PORT_GATE_OUT], "In Transit"),
			([DISCHARGE, PORT_GATE_OUT, OUR_CARRY_IN], "Received at ICD"),
		)
		for events, status in cases:
			self.assertEqual(get_milestones(events, OUR_PLACE)["status"], status)

	def test_exit_at_our_icd_completes_tracking(self):
		exit_event = event("C62", -2, OUR_PLACE, "Gate Out")
		milestones = get_milestones([DISCHARGE, PORT_GATE_OUT, OUR_CARRY_IN, exit_event], OUR_PLACE)

		self.assertEqual(milestones["status"], "Left ICD")
		self.assertEqual(milestones["tracking_complete"], 1)
		self.assertEqual(str(milestones["gate_out_on"])[:10], str(add_days(nowdate(), -8)))

	def test_carry_in_at_another_icd_is_a_diversion(self):
		other = event("C03", -6, "_TOTHERICD", "Carry In Report Approved")
		milestones = get_milestones([DISCHARGE, PORT_GATE_OUT, other], OUR_PLACE)

		self.assertEqual(milestones["status"], "Diverted")
		self.assertEqual(milestones["diverted_to"], "_TOTHERICD")
		self.assertEqual(milestones["tracking_complete"], 1)

	def test_carry_out_approval_is_not_an_exit(self):
		approval = event("C50", -3, OUR_PLACE, "Carry Out Report Approved")
		milestones = get_milestones([DISCHARGE, PORT_GATE_OUT, OUR_CARRY_IN, approval], OUR_PLACE)

		self.assertEqual(milestones["status"], "Received at ICD")

	def test_simple_transfer_leaves_our_icd(self):
		transfer = event("F21", -4, OUR_PLACE, "Simple Transfer Declaration Approved", "_TSTD01")
		other = event("C03", -3, "_TOTHERICD", "Carry In Report Approved")
		milestones = get_milestones([DISCHARGE, PORT_GATE_OUT, OUR_CARRY_IN, transfer, other], OUR_PLACE)

		self.assertEqual(milestones["status"], "Left ICD")
		self.assertIsNone(milestones["diverted_to"])
		self.assertEqual(milestones["transfer"]["dclrNo"], "_TSTD01")
		self.assertEqual(milestones["transfer_destination"]["wrhsCd"], "_TOTHERICD")
		self.assertEqual(milestones["tracking_complete"], 1)

	def test_simple_transfer_stays_open_until_the_destination_carry_in(self):
		transfer = event("F21", -4, OUR_PLACE, "Simple Transfer Declaration Approved", "_TSTD01")
		exit_event = event("C62", -3, OUR_PLACE, "Gate Out")
		milestones = get_milestones([DISCHARGE, PORT_GATE_OUT, OUR_CARRY_IN, transfer, exit_event], OUR_PLACE)

		self.assertEqual(milestones["status"], "Left ICD")
		self.assertEqual(milestones["tracking_complete"], 0)


class TestTANeSWContainerTracker(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		set_test_icd_setting(
			{
				"enable_tanesw_read_sync": 1,
				"tanesw_delivery_place_code": OUR_PLACE,
				"tanesw_user_role": TANESW_USER_ROLE,
				"tanesw_container_tracking_days": 45,
			},
			self.company,
		)
		self.set_port_storage_bands()
		self.allocation = self.make_vessel_allocation(MRN, add_days(nowdate(), -12))

		self.tanesw = FakeTANeSW()
		for name in ("get_bills_for_delivery_place", "search_crn", "get_container_history"):
			patcher = patch.object(container, name, getattr(self.tanesw, name))
			patcher.start()
			self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def set_port_storage_bands(self):
		settings_doc = get_test_icd_setting(self.company)
		settings_doc.port_storage_days = []
		for cargo_type, free, single in (("Local", 5, 12), ("Transit", 15, 22)):
			for charge, start, end in (
				("Free", 1, free),
				("Single", free + 1, single),
				("Double", single + 1, 999),
			):
				settings_doc.append(
					"port_storage_days",
					{"cargo_type": cargo_type, "charge": charge, "from": start, "to": end},
				)
		for row in settings_doc.port_storage_days:
			row.db_insert()
		frappe.clear_document_cache("ICD Setting", settings_doc.name)

	def make_vessel_allocation(self, mrn: str, arrival_date: str):
		allocation = frappe.get_doc(
			{
				"doctype": "Vessel Allocation",
				"company": self.company,
				"mrn": mrn,
				"vessel_name": "_Test Vessel",
				"arrival_date": arrival_date,
			}
		)
		allocation.insert(ignore_permissions=True)
		return allocation

	def run_tracker(self):
		ContainerTracker(self.company).run()

	def get_container(self):
		return frappe.get_doc(DOCTYPE, {"company": self.company, "mrn": MRN, "container_no": BOX})

	def test_container_is_recorded_with_its_vessel(self):
		self.run_tracker()

		record = self.get_container()
		self.assertEqual(record.status, "At Terminal")
		self.assertEqual(record.crn, CRN)
		self.assertEqual(record.vessel_allocation, self.allocation.name)
		self.assertEqual(record.container_size, "22G1")

	def test_history_is_read_again_only_when_the_event_changes(self):
		self.run_tracker()
		self.run_tracker()
		self.assertEqual(self.tanesw.history_calls, 1)

		self.tanesw.move(DECLARE, PORT_GATE_OUT)
		self.run_tracker()

		self.assertEqual(self.tanesw.history_calls, 2)
		self.assertEqual(self.get_container().status, "In Transit")

	def test_port_storage_counts_from_discharge_on_local_bands(self):
		self.run_tracker()

		record = self.get_container()
		self.assertEqual(record.cargo_type, "Local")
		self.assertEqual(record.port_days, 11)
		self.assertEqual(record.free_days, 5)
		self.assertEqual(record.free_days_left, 0)
		self.assertEqual(record.port_storage_charge, "Single")

	def test_port_storage_stops_at_receipt(self):
		self.tanesw.move(PORT_GATE_OUT, OUR_CARRY_IN)
		self.run_tracker()

		record = self.get_container()
		self.assertEqual(record.status, "Received at ICD")
		self.assertEqual(record.port_days, 4)
		self.assertEqual(record.port_storage_charge, "Free")
		self.assertEqual(record.free_days_left, 0)

	def test_simple_transfer_is_recorded(self):
		transfer = event("F21", -4, OUR_PLACE, "Simple Transfer Declaration Approved", "_TSTD01")
		self.tanesw.move(PORT_GATE_OUT, OUR_CARRY_IN, transfer)
		self.run_tracker()

		self.assertEqual(self.get_container().status, "Left ICD")
		record = frappe.get_doc("Container Transfer", {"company": self.company, "container_no": BOX})
		self.assertEqual(record.declaration_no, "_TSTD01")
		self.assertEqual(record.from_warehouse_code, OUR_PLACE)
		self.assertEqual(record.status, "Approved")

	def test_transfer_gets_its_destination_on_a_later_run(self):
		transfer = event("F21", -4, OUR_PLACE, "Simple Transfer Declaration Approved", "_TSTD01")
		self.tanesw.move(PORT_GATE_OUT, OUR_CARRY_IN, transfer)
		self.run_tracker()
		self.tanesw.move(event("C03", -2, "_TOTHERICD", "Carry In Report Approved"))
		self.run_tracker()

		record = frappe.get_doc("Container Transfer", {"company": self.company, "container_no": BOX})
		self.assertEqual(record.status, "Received at Destination")
		self.assertEqual(record.to_warehouse_code, "_TOTHERICD")
		self.assertEqual(self.get_container().tracking_complete, 1)

	def test_diverted_container_counts_no_port_days(self):
		self.tanesw.move(PORT_GATE_OUT, event("C03", -6, "_TOTHERICD", "Carry In Report Approved"))
		self.run_tracker()

		record = self.get_container()
		self.assertEqual(record.status, "Diverted")
		self.assertEqual(record.port_days, 0)
		self.assertFalse(record.port_storage_charge)

	def test_vessel_outside_the_tracking_days_is_skipped(self):
		frappe.db.set_value(
			"Vessel Allocation", self.allocation.name, "arrival_date", add_days(nowdate(), -60)
		)
		self.run_tracker()

		self.assertFalse(frappe.db.exists(DOCTYPE, {"company": self.company, "mrn": MRN}))

	def test_run_now_refuses_user_without_the_role(self):
		if not frappe.db.exists("User", TEST_USER):
			frappe.get_doc(
				{"doctype": "User", "email": TEST_USER, "first_name": "Containers", "send_welcome_email": 0}
			).insert()
		frappe.set_user(TEST_USER)

		self.assertRaises(frappe.PermissionError, container.run_now, self.company)

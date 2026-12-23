from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from icd_tz.patches.create_tanesw_container_reallocation_notifications import execute as create_notifications
from icd_tz.patches.create_tanesw_user_role import TANESW_USER_ROLE
from icd_tz.tanesw.api import container
from icd_tz.tanesw.api.container import DOCTYPE, ContainerTracker, get_milestones
from icd_tz.tests.test_port_expenses import BOX_20, make_manifest
from icd_tz.tests.utils import get_test_company, get_test_icd_setting, set_test_icd_setting

OUR_PLACE = "_TICD01"
MRN = "_TMRN01"
CRN = "_TCRN01"
OTHER_CRN = "_TCRN99"
# the cargo references of the two house B/Ls of a consolidated container: the B/L's followed by digits
HOUSE_CRNS = (f"{CRN}001", f"{CRN}002")
BOX = "_TBOX0000001"
OTHER_BOX = "_TBOX0000002"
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
		self.crn_detail_calls = 0
		self.boxes = [BOX]
		# a manifest of another country has a B/L of the same number
		self.bl_shared = False
		# the container is shared by two house B/Ls: TANeSW lists it under each house B/L's reference
		self.consolidated = False
		self.house_rows_list_containers = False

	def get_bills_for_delivery_place(self, client, mrn, delivery_place_code):
		return [{"mblNo": "_TBL01", "crn": CRN, "cntrCnt": 1}] if mrn == MRN else []

	def get_items(self) -> list[dict]:
		return [
			{"cntrNo": box, "cntrSizeCd": "22G1", "cagTrkngPrcssCd": self.event_code} for box in self.boxes
		]

	def search_crn(self, client, container_no=None, bl_no=None):
		if self.consolidated:
			items = self.get_items() if self.house_rows_list_containers else []
			return {
				"trkngDtl": {"content": [{"crn": crn, "blCntrLst": items} for crn in reversed(HOUSE_CRNS)]}
			}
		if self.bl_shared:
			# TANeSW then gives one row per manifest, with no containers in either
			return {
				"trkngDtl": {"content": [{"crn": CRN, "blCntrLst": []}, {"crn": OTHER_CRN, "blCntrLst": []}]}
			}
		return {"trkngDtl": {"content": [{"crn": CRN, "blCntrLst": self.get_items()}]}}

	def get_crn_history(self, client, crn):
		self.crn_detail_calls += 1
		listed = crn in HOUSE_CRNS if self.consolidated else crn == CRN
		return {"trkngDtl": {"content": {"crn": crn, "blCntrLst": self.get_items() if listed else []}}}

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
				"enable_tanesw_allocation_alerts": 1,
			},
			self.company,
		)
		if not frappe.db.exists("User", TEST_USER):
			frappe.get_doc(
				{"doctype": "User", "email": TEST_USER, "first_name": "Containers", "send_welcome_email": 0}
			).insert()
		frappe.get_doc("User", TEST_USER).add_roles(TANESW_USER_ROLE)
		create_notifications()
		# the test site has no outgoing Email Account
		sendmail = patch.object(frappe, "sendmail")
		self.sendmail = sendmail.start()
		self.addCleanup(sendmail.stop)
		self.set_port_storage_bands()
		self.allocation = self.make_vessel_allocation(MRN, add_days(nowdate(), -12))

		self.tanesw = FakeTANeSW()
		for name in (
			"get_bills_for_delivery_place",
			"search_crn",
			"get_crn_history",
			"get_container_history",
		):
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

	def test_bl_number_shared_with_another_manifest_is_still_tracked(self):
		self.tanesw.bl_shared = True

		self.run_tracker()

		record = self.get_container()
		self.assertEqual(record.status, "At Terminal")
		self.assertEqual(record.crn, CRN)
		self.assertEqual(record.vessel_allocation, self.allocation.name)

	def test_shared_bl_container_is_not_removed_on_the_next_run(self):
		self.tanesw.bl_shared = True
		self.run_tracker()
		self.run_tracker()

		self.assertFalse(frappe.db.exists("Container Reallocation", {"container_no": BOX}))
		self.assertEqual(frappe.db.count(DOCTYPE, {"mrn": MRN, "container_no": BOX}), 1)

	def test_consolidated_container_is_tracked_once_under_its_first_house_bl(self):
		self.tanesw.consolidated = True

		self.run_tracker()

		self.assertEqual(frappe.db.count(DOCTYPE, {"mrn": MRN, "container_no": BOX}), 1)
		record = self.get_container()
		self.assertEqual(record.crn, HOUSE_CRNS[0])
		self.assertEqual(record.status, "At Terminal")

	def test_consolidated_container_is_not_removed_on_the_next_run(self):
		self.tanesw.consolidated = True
		self.run_tracker()
		self.run_tracker()

		self.assertFalse(frappe.db.exists("Container Reallocation", {"container_no": BOX}))

	def test_house_bls_that_list_their_containers_need_no_detail(self):
		self.tanesw.consolidated = True
		self.tanesw.house_rows_list_containers = True

		self.run_tracker()

		self.assertEqual(self.get_container().crn, HOUSE_CRNS[0])
		self.assertEqual(self.tanesw.crn_detail_calls, 0)

	def make_vessel_manifest(self):
		manifest = make_manifest()
		frappe.db.set_value("Manifest", manifest.name, "mrn", MRN)
		return manifest

	def test_container_found_later_but_on_the_manifest_is_not_added(self):
		self.make_vessel_manifest()
		self.run_tracker()
		frappe.db.delete("Container Reallocation", {"container_no": BOX_20})

		# the tracker had not found this container: it was on the vessel's manifest all along
		self.tanesw.boxes = [BOX, BOX_20]
		self.run_tracker()

		self.assertTrue(frappe.db.exists(DOCTYPE, {"mrn": MRN, "container_no": BOX_20}))
		# no Container Reallocation, so no alert and no manifest update
		self.assertFalse(frappe.db.exists("Container Reallocation", {"container_no": BOX_20}))

	def test_container_tanesw_adds_off_the_manifest_is_still_added(self):
		self.make_vessel_manifest()
		self.run_tracker()
		frappe.db.delete("Container Reallocation", {"container_no": OTHER_BOX})

		self.tanesw.boxes = [BOX, OTHER_BOX]
		self.run_tracker()

		self.assertTrue(
			frappe.db.exists("Container Reallocation", {"container_no": OTHER_BOX, "change_type": "Added"})
		)

	def test_crn_detail_is_read_only_when_the_search_lists_no_containers(self):
		self.run_tracker()

		self.assertEqual(self.tanesw.crn_detail_calls, 0)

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
		record = frappe.get_doc("Container Transfer", {"company": self.company, "declaration_no": "_TSTD01"})
		self.assertEqual((record.status, record.from_warehouse_code), ("D06", OUR_PLACE))
		self.assertEqual([(row.container_no, row.status) for row in record.containers], [(BOX, "Approved")])

	def test_transfer_gets_its_destination_on_a_later_run(self):
		transfer = event("F21", -4, OUR_PLACE, "Simple Transfer Declaration Approved", "_TSTD01")
		self.tanesw.move(PORT_GATE_OUT, OUR_CARRY_IN, transfer)
		self.run_tracker()
		self.tanesw.move(event("C03", -2, "_TOTHERICD", "Carry In Report Approved"))
		self.run_tracker()

		record = frappe.get_doc("Container Transfer", {"company": self.company, "declaration_no": "_TSTD01"})
		self.assertEqual(len(record.containers), 1)
		self.assertEqual(record.containers[0].status, "Received at Destination")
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
		frappe.get_doc("User", TEST_USER).remove_roles(TANESW_USER_ROLE)
		frappe.set_user(TEST_USER)

		self.assertRaises(frappe.PermissionError, container.run_now, self.company)

	def get_changes(self) -> list[tuple]:
		changes = frappe.get_all(
			"Container Reallocation",
			filters={"company": self.company, "mrn": MRN},
			fields=["container_no", "change_type", "new_place_code"],
			order_by="creation",
			as_list=True,
		)
		return [tuple(change) for change in changes]

	def get_alerts(self) -> list[str]:
		return frappe.get_all(
			"Notification Log",
			filters={"document_type": "Container Reallocation", "for_user": TEST_USER},
			pluck="subject",
			order_by="creation",
		)

	def test_first_run_records_no_change(self):
		self.tanesw.boxes = [BOX, OTHER_BOX]
		self.run_tracker()

		self.assertEqual(self.get_changes(), [])

	def test_new_container_on_a_tracked_vessel_is_added(self):
		self.run_tracker()
		self.tanesw.boxes = [BOX, OTHER_BOX]
		self.run_tracker()

		self.assertEqual(self.get_changes(), [(OTHER_BOX, "Added", None)])
		self.assertIn(OTHER_BOX, self.get_alerts()[0])
		self.assertIn(TEST_USER, self.sendmail.call_args.kwargs["recipients"])

	def test_container_off_our_bills_is_removed_once(self):
		self.tanesw.boxes = [BOX, OTHER_BOX]
		self.run_tracker()
		self.tanesw.boxes = [BOX]
		self.run_tracker()
		self.run_tracker()

		self.assertEqual(self.get_changes(), [(OTHER_BOX, "Removed", None)])
		self.assertTrue(frappe.db.get_value(DOCTYPE, {"container_no": OTHER_BOX}, "is_reallocated"))
		self.assertEqual(len(self.get_alerts()), 1)

	def test_container_our_own_change_removed_is_not_a_reallocation(self):
		self.tanesw.boxes = [BOX, OTHER_BOX]
		self.run_tracker()
		self.tanesw.boxes = [BOX]
		with patch.object(container, "is_removed_by_our_change", return_value=True):
			self.run_tracker()

		self.assertEqual(self.get_changes(), [])
		self.assertEqual(self.get_alerts(), [])
		self.assertTrue(frappe.db.get_value(DOCTYPE, {"container_no": OTHER_BOX}, "is_reallocated"))

	def test_removed_container_back_on_our_bills_is_added(self):
		self.tanesw.boxes = [BOX, OTHER_BOX]
		self.run_tracker()
		self.tanesw.boxes = [BOX]
		self.run_tracker()
		self.tanesw.boxes = [BOX, OTHER_BOX]
		self.run_tracker()

		self.assertEqual(
			[change[:2] for change in self.get_changes()], [(OTHER_BOX, "Removed"), (OTHER_BOX, "Added")]
		)
		self.assertFalse(frappe.db.get_value(DOCTYPE, {"container_no": OTHER_BOX}, "is_reallocated"))

	def test_received_container_is_not_removed(self):
		self.tanesw.move(PORT_GATE_OUT, OUR_CARRY_IN)
		self.run_tracker()
		self.tanesw.boxes = []
		self.run_tracker()

		self.assertEqual(self.get_changes(), [])

	def test_removed_container_carried_in_elsewhere_is_diverted(self):
		self.run_tracker()
		self.tanesw.boxes = []
		self.tanesw.move(PORT_GATE_OUT, event("C03", -2, "_TOTHERICD", "Carry In Report Approved"))
		self.run_tracker()
		self.run_tracker()

		self.assertEqual(self.get_changes(), [(BOX, "Removed", None), (BOX, "Diverted", "_TOTHERICD")])
		self.assertIn("_TOTHERICD", self.get_alerts()[-1])

	def test_alerts_off_records_without_alerting(self):
		set_test_icd_setting({"enable_tanesw_allocation_alerts": 0}, self.company)
		self.run_tracker()
		self.tanesw.boxes = [BOX, OTHER_BOX]
		self.run_tracker()

		self.assertEqual(len(self.get_changes()), 1)
		self.assertEqual(self.get_alerts(), [])

	def test_patch_creates_the_three_notifications_once(self):
		create_notifications()

		self.assertEqual(
			frappe.db.count("Notification", {"document_type": "Container Reallocation", "event": "New"}), 3
		)

import io
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from openpyxl import Workbook

from icd_tz.icd_tz.api.container_expense import validate_no_moved_containers
from icd_tz.icd_tz.api.port_expenses import get_manifest_containers
from icd_tz.icd_tz.api.purchase_order import validate_no_unmarked_moves
from icd_tz.icd_tz.doctype.container_movement_order.container_movement_order import get_manifest_details
from icd_tz.patches.create_tanesw_charged_container_notification import NAME, execute
from icd_tz.tanesw import manifest_sync
from icd_tz.tanesw.api import container as tanesw_container
from icd_tz.tanesw.manifest_sync import (
	ALREADY_RECEIVED,
	FAILED,
	NO_MANIFEST,
	PENDING,
	TRANSFER_APPROVED,
	UPDATED,
	get_unmarked_moves,
	update_from_reallocation,
	update_from_transfer,
)
from icd_tz.tests.test_port_expenses import BOX_20, BOX_40, M_BL_NO, get_container, make_manifest
from icd_tz.tests.utils import get_test_company, set_test_icd_setting

test_ignore = ["Company", "Cost Center"]

MRN = "_TEST-MRN-EXP"
NEW_BOX, NEW_BILL = "TGHU5000005", "_TBILL55"
NEW_CONSIGNEE = "_Test Manifest Sync Consignee"


def get_tanesw_excel() -> bytes:
	"""The 5-sheet TANeSW manifest: our two boxes on our bill, and a new box on a bill of its own"""

	workbook = Workbook()
	workbook.remove(workbook.active)
	sheets = {
		1: [[MRN, "_Test Vessel", "CALL", "V-900", None, None, "UID"]],
		2: [
			[M_BL_NO, "C", BOX_20, "20", None, None, None, "FCL", 10, "PK", 12000, "KG"],
			[NEW_BILL, "C", NEW_BOX, "40", "SEAL5", None, None, "FCL", 5, "PK", 9000, "KG"],
		],
		3: [],
		4: [[NEW_BILL, "IM", "BL", "TZDAR", "_TOTHERICD", None, "CNSHA", 1] + [None] * 22 + [NEW_CONSIGNEE]],
		5: [],
	}
	for number, rows in sheets.items():
		sheet = workbook.create_sheet(f"Sheet ({number})")
		sheet.append(["title"])
		sheet.append([])
		sheet.append(["header"])
		for row in rows:
			# every column the Manifest reads, as on the real file
			sheet.append(row + [""] * (45 - len(row)))

	content = io.BytesIO()
	workbook.save(content)
	return content.getvalue()


class TestManifestSync(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		set_test_icd_setting({"enable_tanesw_manifest_sync": 1}, self.company)
		enqueue = patch.object(manifest_sync.frappe, "enqueue")
		self.enqueue = enqueue.start()
		self.addCleanup(enqueue.stop)
		excel = patch.object(manifest_sync, "get_manifest_excel", return_value=get_tanesw_excel())
		self.excel = excel.start()
		self.addCleanup(excel.stop)
		client = patch.object(manifest_sync, "TANeSWClient")
		client.start()
		self.addCleanup(client.stop)
		frappe.db.delete("Container Reallocation", {"company": self.company})
		frappe.db.delete("Container Transfer", {"company": self.company})
		manifest = make_manifest()
		manifest.submit()
		self.manifest = manifest.name

	def tearDown(self):
		frappe.db.rollback()

	def make_reallocation(
		self, container_no: str, change_type: str, apply: bool = True, new_place: str | None = None
	) -> str:
		doc = frappe.get_doc(
			{
				"doctype": "Container Reallocation",
				"company": self.company,
				"container_no": container_no,
				"change_type": change_type,
				"mrn": MRN,
				"new_place": new_place,
			}
		)
		doc.insert(ignore_permissions=True)
		if apply:
			update_from_reallocation(doc.name)
		return doc.name

	def make_transfer(
		self, direction: str, container_no: str, status: str = TRANSFER_APPROVED, apply: bool = True
	) -> str:
		doc = frappe.get_doc(
			{
				"doctype": "Container Transfer",
				"company": self.company,
				"declaration_no": f"_TDCL-{direction}",
				"direction": direction,
				"status": status,
				"to_warehouse_code": "_TEST-ICD",
				"mrn": MRN,
				"containers": [{"container_no": container_no, "transferred_on": frappe.utils.now_datetime()}],
			}
		)
		doc.insert(ignore_permissions=True)
		if apply:
			update_from_transfer(doc.name)
		return doc.name

	def get_row(self, container_no: str):
		return frappe.db.get_value(
			"Containers Detail",
			{"parent": self.manifest, "container_no": container_no},
			["tanesw_status", "tanesw_reference_type", "tanesw_reference"],
			as_dict=True,
		)

	def get_icd_status(self, container_no: str) -> str:
		return frappe.db.get_value("ICD Container", get_container(self.manifest, container_no), "status")

	def receive(self, container_no: str):
		reception = frappe.new_doc("Container Reception")
		reception.update({"manifest": self.manifest, "container_no": container_no, "docstatus": 1})
		reception.db_insert()

	def test_a_new_reallocation_is_pending_and_queued(self):
		name = self.make_reallocation(BOX_20, "Removed")

		self.enqueue.assert_called()
		self.assertEqual(self.enqueue.call_args.kwargs["name"], name)

	def test_no_reallocation_is_pending_with_the_sync_off(self):
		set_test_icd_setting({"enable_tanesw_manifest_sync": 0}, self.company)
		doc = frappe.get_doc(
			{
				"doctype": "Container Reallocation",
				"company": self.company,
				"container_no": BOX_20,
				"change_type": "Removed",
				"mrn": MRN,
			}
		).insert(ignore_permissions=True)

		self.assertFalse(doc.manifest_update)
		self.enqueue.assert_not_called()

	def test_a_removed_box_is_marked_and_kept(self):
		name = self.make_reallocation(BOX_20, "Removed")

		self.assertEqual(
			self.get_row(BOX_20),
			{
				"tanesw_status": "Removed",
				"tanesw_reference_type": "Container Reallocation",
				"tanesw_reference": name,
			},
		)
		self.assertEqual(self.get_icd_status(BOX_20), "Removed")
		reallocation = frappe.get_doc("Container Reallocation", name)
		self.assertEqual((reallocation.manifest_update, reallocation.manifest), (UPDATED, self.manifest))
		self.assertEqual(frappe.db.count("Containers Detail", {"parent": self.manifest}), 2)

	def test_a_diverted_box_leaves_orders_and_port_charges(self):
		self.make_reallocation(BOX_20, "Diverted")

		self.assertEqual([row.container_no for row in get_manifest_details(self.manifest)], [BOX_40])
		self.assertEqual([row.container_no for row in get_manifest_containers(self.manifest)], [BOX_40])
		self.assertEqual(self.get_icd_status(BOX_20), "Diverted")

	def test_a_received_box_is_not_marked(self):
		self.receive(BOX_20)

		name = self.make_reallocation(BOX_20, "Removed")

		self.assertEqual(
			frappe.db.get_value("Container Reallocation", name, "manifest_update"), ALREADY_RECEIVED
		)
		self.assertFalse(self.get_row(BOX_20).tanesw_status)

	def test_no_manifest_waits_for_one(self):
		frappe.db.set_value("Manifest", self.manifest, "mrn", "_TEST-MRN-OTHER")

		name = self.make_reallocation(BOX_20, "Removed")

		self.assertEqual(frappe.db.get_value("Container Reallocation", name, "manifest_update"), NO_MANIFEST)

	def test_submitted_port_charges_are_listed_for_the_alert(self):
		item = frappe.new_doc("Purchase Order Item")
		item.update(
			{
				"parent": "_T-PO-MOVED",
				"parenttype": "Purchase Order",
				"parentfield": "items",
				"icd_container": get_container(self.manifest, BOX_20),
				"docstatus": 1,
			}
		)
		item.db_insert()

		name = self.make_reallocation(BOX_20, "Removed")

		self.assertEqual(
			frappe.db.get_value("Container Reallocation", name, "charged_documents"),
			"Purchase Order: _T-PO-MOVED",
		)

	def test_the_page_refuses_an_order_for_a_move_not_yet_applied(self):
		self.make_reallocation(BOX_20, "Diverted", apply=False, new_place="Other ICD")
		rows = [{"containers": [{"icd_container": get_container(self.manifest, BOX_20)}]}]

		with self.assertRaisesRegex(frappe.ValidationError, "Please wait a few minutes or refresh"):
			validate_no_unmarked_moves(rows)

	def test_a_transferred_box_leaves_the_expense_rows(self):
		self.make_transfer("Outbound", BOX_20)

		self.assertNotIn(BOX_20, [row.container_no for row in get_manifest_containers(self.manifest)])

	def make_order_for_moved_box(self, action: str):
		self.make_reallocation(BOX_20, "Removed")
		order = self.make_order(BOX_40, BOX_20)
		order._action = action
		return order

	def make_order(self, *container_nos: str):
		order = frappe.new_doc("Purchase Order")
		order.company = get_test_company()
		for idx, container_no in enumerate(container_nos, start=1):
			order.append("items", {"idx": idx, "icd_container": get_container(self.manifest, container_no)})

		return order

	def test_a_moved_box_cannot_be_submitted(self):
		order = self.make_order_for_moved_box("submit")

		with self.assertRaisesRegex(frappe.ValidationError, "Remove rows 2"):
			validate_no_moved_containers(order)

		order.items = order.items[:1]
		validate_no_moved_containers(order)

	def test_saving_a_moved_box_warns(self):
		order = self.make_order_for_moved_box("save")
		order.set("__islocal", 0)
		frappe.clear_messages()
		validate_no_moved_containers(order)

		self.assertIn("Remove rows 2", str(frappe.get_message_log()))

	def test_a_new_order_for_a_moved_box_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Remove rows 2"):
			validate_no_moved_containers(self.make_order_for_moved_box("save"))

	def test_the_refusal_says_where_the_box_went(self):
		self.make_reallocation(BOX_20, "Diverted", apply=False, new_place="Other ICD")
		order = self.make_order(BOX_40, BOX_20)

		with self.assertRaisesRegex(frappe.ValidationError, "Diverted to Other ICD"):
			validate_no_moved_containers(order)

	def test_a_transferred_box_is_refused(self):
		self.make_transfer("Outbound", BOX_20)
		order = self.make_order(BOX_40, BOX_20)

		with self.assertRaisesRegex(frappe.ValidationError, "Transferred"):
			validate_no_moved_containers(order)

	def test_a_box_given_back_is_expected_again(self):
		self.make_reallocation(BOX_20, "Removed")

		self.make_reallocation(BOX_20, "Added")

		self.assertEqual(self.get_row(BOX_20).tanesw_status, "Added")
		self.assertEqual(self.get_icd_status(BOX_20), "Pending")
		self.excel.assert_not_called()

	def test_an_added_box_joins_the_manifest_with_its_records(self):
		self.make_reallocation(NEW_BOX, "Added")

		row = frappe.db.get_value(
			"Containers Detail",
			{"parent": self.manifest, "container_no": NEW_BOX},
			["m_bl_no", "container_size", "tanesw_status", "docstatus"],
			as_dict=True,
		)
		self.assertEqual(
			row, {"m_bl_no": NEW_BILL, "container_size": "40", "tanesw_status": "Added", "docstatus": 1}
		)
		self.assertTrue(frappe.db.exists("Master BL", {"parent": self.manifest, "m_bl_no": NEW_BILL}))
		self.assertTrue(frappe.db.exists("Consignee", NEW_CONSIGNEE))
		master_bl = frappe.db.get_value("ICD Master BL", {"manifest": self.manifest, "m_bl_no": NEW_BILL})
		self.assertEqual(
			frappe.db.get_value(
				"ICD Container", get_container(self.manifest, NEW_BOX), ["master_bl", "status"]
			),
			(master_bl, "Pending"),
		)

	def test_a_box_missing_on_tanesw_fails(self):
		name = self.make_reallocation("ZZZU9999999", "Added")

		self.assertEqual(frappe.db.get_value("Container Reallocation", name, "manifest_update"), FAILED)

	def test_an_outbound_transfer_marks_the_received_box(self):
		self.receive(BOX_20)

		name = self.make_transfer("Outbound", BOX_20)

		self.assertEqual(self.get_row(BOX_20).tanesw_status, "Transferred Out")
		self.assertEqual(self.get_icd_status(BOX_20), "Transferred")
		row = frappe.get_doc("Container Transfer", name).containers[0]
		self.assertEqual((row.manifest_update, row.manifest), (UPDATED, self.manifest))

	def test_an_inbound_transfer_waits_for_approval(self):
		name = self.make_transfer("Inbound", NEW_BOX, status="D01")

		self.assertFalse(frappe.get_doc("Container Transfer", name).containers[0].manifest_update)
		self.excel.assert_not_called()

	def test_an_approved_inbound_transfer_adds_the_box(self):
		self.make_transfer("Inbound", NEW_BOX)

		self.assertEqual(self.get_row(NEW_BOX).tanesw_status, "Transferred In")
		self.assertTrue(get_container(self.manifest, NEW_BOX))

	def test_the_dashboard_counts_tanesw_changes(self):
		self.make_reallocation(BOX_20, "Diverted")

		data = frappe.get_doc("Manifest", self.manifest).get_dashboard_data()

		self.assertEqual(data["tanesw_statuses"]["Diverted"], 1)
		self.assertEqual(data["pending_containers"], 1)

	def test_a_pending_reallocation_keeps_its_status_while_tanesw_is_out(self):
		with patch.object(manifest_sync, "read_tanesw_rows", side_effect=manifest_sync.TANeSWUnreachable):
			name = self.make_reallocation(NEW_BOX, "Added")

		self.assertEqual(frappe.db.get_value("Container Reallocation", name, "manifest_update"), PENDING)

	def test_patch_creates_the_charged_container_alert_once(self):
		execute()
		execute()

		self.assertEqual(frappe.db.count("Notification", {"name": NAME}), 1)
		self.assertEqual(frappe.db.get_value("Notification", NAME, "value_changed"), "charged_documents")

	# moved containers the ICD Container does not show yet, labelled on the Port Expenses page

	def test_a_move_not_yet_applied_is_labelled(self):
		self.make_reallocation(BOX_20, "Diverted", apply=False)

		self.assertEqual(
			get_unmarked_moves(self.manifest),
			[{"container_no": BOX_20, "label": "Diverted", "went_to": "not traced yet"}],
		)

	def test_a_move_already_applied_is_not_labelled(self):
		self.make_reallocation(BOX_20, "Removed")

		self.assertEqual(self.get_icd_status(BOX_20), "Removed")
		self.assertEqual(get_unmarked_moves(self.manifest), [])

	def test_a_box_added_back_is_not_labelled(self):
		self.make_reallocation(BOX_20, "Removed", apply=False)
		frappe.db.set_value(
			"Container Reallocation", {"container_no": BOX_20}, "creation", "2026-01-01 00:00:00"
		)
		self.make_reallocation(BOX_20, "Added", apply=False)

		self.assertEqual(get_unmarked_moves(self.manifest), [])

	def test_an_outbound_transfer_not_yet_applied_is_labelled(self):
		self.make_transfer("Outbound", BOX_40, apply=False)
		self.make_transfer("Inbound", BOX_20, apply=False)

		self.assertEqual(
			get_unmarked_moves(self.manifest),
			[{"container_no": BOX_40, "label": "Transferred", "went_to": "_TEST-ICD"}],
		)


class TestVesselTracking(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		enqueue = patch.object(tanesw_container.frappe, "enqueue")
		self.enqueue = enqueue.start()
		self.addCleanup(enqueue.stop)
		self.allocation = frappe.get_doc(
			{
				"doctype": "Vessel Allocation",
				"company": self.company,
				"mrn": MRN,
				"vessel_name": "_Test Vessel",
			}
		).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.db.rollback()

	def test_one_vessel_is_queued_for_a_read_sync_company(self):
		with patch.object(tanesw_container, "get_read_sync_companies", return_value=[self.company]):
			tanesw_container.enqueue_vessel_tracking(self.company, MRN)

		kwargs = self.enqueue.call_args.kwargs
		self.assertEqual(kwargs["allocation"], self.allocation.name)
		self.assertEqual(kwargs["job_id"], f"tanesw_vessel_tracking:{self.company}:{MRN}")

	def test_nothing_is_queued_without_read_sync(self):
		with patch.object(tanesw_container, "get_read_sync_companies", return_value=[]):
			tanesw_container.enqueue_vessel_tracking(self.company, MRN)

		self.enqueue.assert_not_called()

	def test_nothing_is_queued_for_a_vessel_not_allocated_to_us(self):
		with patch.object(tanesw_container, "get_read_sync_companies", return_value=[self.company]):
			tanesw_container.enqueue_vessel_tracking(self.company, "_TEST-MRN-UNKNOWN")

		self.enqueue.assert_not_called()

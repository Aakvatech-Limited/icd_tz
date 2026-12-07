import io
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate
from openpyxl import Workbook

from icd_tz.tanesw import auto_manifest
from icd_tz.tanesw.auto_manifest import enqueue_manifest_creations, run_manifest_creation
from icd_tz.tests.utils import get_test_company, get_test_icd_setting, set_test_icd_setting

test_ignore = ["Company", "Cost Center"]

MRN = "_TEST-MRN-AUTO"
BILL, BOX = "_TBILLAUTO1", "TGHU7000007"
TERMINAL = "_TTERMINAL1"


def get_tanesw_excel(icd_code: str) -> bytes:
	"""The 5-sheet TANeSW manifest with one box on one bill delivered to our ICD"""

	workbook = Workbook()
	workbook.remove(workbook.active)
	sheets = {
		1: [[MRN, "_Test Auto Vessel", "CALL", "V-901", None, "21/09/2026", "UID"]],
		2: [[BILL, "C", BOX, "20", "SEAL7", None, None, "FCL", 10, "PK", 12000, "KG"]],
		3: [],
		4: [[BILL, "IM", "BL", "TZDAR", icd_code, None, "CNSHA", 1]],
		5: [],
	}
	for number, rows in sheets.items():
		sheet = workbook.create_sheet(f"Sheet ({number})")
		sheet.append(["title"])
		sheet.append([])
		sheet.append(["header"])
		for row in rows:
			sheet.append(row + [""] * (45 - len(row)))

	content = io.BytesIO()
	workbook.save(content)
	return content.getvalue()


class TestAutoManifest(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		settings = get_test_icd_setting(self.company)
		settings.set("tanesw_terminal_ports", [{"terminal_code": TERMINAL, "port": "TEAGTL"}])
		settings.db_update_all()
		set_test_icd_setting(
			{"enable_tanesw_auto_create_manifest": 1, "enable_tanesw_auto_submit_manifest": 0}, self.company
		)

		self.excel = self.patch("get_manifest_excel", return_value=get_tanesw_excel(settings.icd_code))
		self.detail = self.patch("get_mrn_detail", return_value={"mrn": MRN, "trmnlCd": TERMINAL})
		self.patch("TANeSWClient")
		self.enqueue = self.patch_frappe("enqueue")

		frappe.db.delete("Manifest", {"mrn": MRN})
		frappe.db.delete("Vessel Allocation", {"mrn": MRN})
		self.allocation = frappe.get_doc(
			{
				"doctype": "Vessel Allocation",
				"company": self.company,
				"mrn": MRN,
				"vessel_name": "_Test Auto Vessel",
				"arrival_date": nowdate(),
			}
		).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.db.rollback()

	def patch(self, name: str, **kwargs):
		patcher = patch.object(auto_manifest, name, **kwargs)
		self.addCleanup(patcher.stop)
		return patcher.start()

	def patch_frappe(self, name: str):
		patcher = patch.object(auto_manifest.frappe, name)
		self.addCleanup(patcher.stop)
		return patcher.start()

	def get_allocation(self):
		return frappe.get_doc("Vessel Allocation", self.allocation.name)

	def get_manifest(self):
		return frappe.get_doc("Manifest", self.get_allocation().manifest)

	def test_a_new_allocation_queues_its_manifest(self):
		self.assertEqual(self.enqueue.call_args.kwargs["allocation"], self.allocation.name)

	def test_nothing_is_queued_with_the_switch_off(self):
		set_test_icd_setting({"enable_tanesw_auto_create_manifest": 0}, self.company)
		self.enqueue.reset_mock()
		frappe.get_doc({"doctype": "Vessel Allocation", "company": self.company, "mrn": f"{MRN}-2"}).insert(
			ignore_permissions=True
		)

		self.enqueue.assert_not_called()

	def test_the_manifest_is_created_from_the_tanesw_excel(self):
		run_manifest_creation(self.allocation.name)

		manifest = self.get_manifest()
		self.assertEqual(manifest.docstatus, 0)
		self.assertEqual(manifest.mrn, MRN)
		self.assertEqual(manifest.port, "TEAGTL")
		self.assertEqual([row.container_no for row in manifest.containers], [BOX])
		self.assertEqual(
			frappe.db.get_value("File", {"file_url": manifest.manifest}, "attached_to_name"), manifest.name
		)
		self.assertEqual(self.excel.call_args.args[2], self.detail.return_value)

	def test_an_existing_manifest_is_linked_not_downloaded_again(self):
		run_manifest_creation(self.allocation.name)
		first = self.get_allocation().manifest
		self.allocation.db_set("manifest", None)

		run_manifest_creation(self.allocation.name)

		self.assertEqual(self.get_allocation().manifest, first)
		self.assertEqual(self.excel.call_count, 1)

	def test_auto_submit_submits_when_the_port_is_found(self):
		set_test_icd_setting({"enable_tanesw_auto_submit_manifest": 1}, self.company)

		run_manifest_creation(self.allocation.name)

		self.assertEqual(self.get_manifest().docstatus, 1)
		self.assertFalse(self.get_allocation().manifest_message)

	def test_auto_submit_keeps_a_draft_when_the_terminal_has_no_port(self):
		set_test_icd_setting({"enable_tanesw_auto_submit_manifest": 1}, self.company)
		self.detail.return_value = {"mrn": MRN, "trmnlCd": "_TUNKNOWN"}

		run_manifest_creation(self.allocation.name)

		manifest = self.get_manifest()
		self.assertEqual(manifest.docstatus, 0)
		self.assertFalse(manifest.port)
		self.assertIn("_TUNKNOWN", self.get_allocation().manifest_message)

	def test_a_failed_download_keeps_its_reason_and_logs_it_once(self):
		self.excel.side_effect = frappe.ValidationError("Excel not ready")
		errors = frappe.db.count("Error Log", {"reference_name": self.allocation.name})

		run_manifest_creation(self.allocation.name)
		run_manifest_creation(self.allocation.name)

		allocation = self.get_allocation()
		self.assertFalse(allocation.manifest)
		self.assertIn("Excel not ready", allocation.manifest_message)
		self.assertEqual(frappe.db.count("Error Log", {"reference_name": self.allocation.name}), errors + 1)

	def test_the_scheduler_retries_recent_allocations_without_a_manifest(self):
		old = frappe.get_doc(
			{
				"doctype": "Vessel Allocation",
				"company": self.company,
				"mrn": f"{MRN}-OLD",
				"arrival_date": add_days(nowdate(), -400),
			}
		).insert(ignore_permissions=True)
		self.enqueue.reset_mock()

		with patch.object(auto_manifest, "get_read_sync_companies", return_value=[self.company]):
			enqueue_manifest_creations()

		queued = {call.kwargs["allocation"] for call in self.enqueue.call_args_list}
		self.assertIn(self.allocation.name, queued)
		self.assertNotIn(old.name, queued)

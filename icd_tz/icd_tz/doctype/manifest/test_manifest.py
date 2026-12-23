# Copyright (c) 2024, elius mgani and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from icd_tz.icd_tz.api.accounting_dimensions import get_bl_consignees
from icd_tz.icd_tz.doctype.manifest.manifest import get_clean_phone
from icd_tz.tests.utils import create_manifest, get_test_company


def make_manifest(containers, hbl_containers=()):
	manifest = frappe.new_doc("Manifest")
	for row in containers:
		manifest.append("containers", {"type_of_container": "C", **row})
	for container_no in hbl_containers:
		manifest.append("hbl_containers", {"container_no": container_no})
	return manifest


class TestManifest(IntegrationTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_a_manifest_without_a_file_is_rejected(self):
		manifest = frappe.get_doc({"doctype": "Manifest", "company": get_test_company()})
		self.assertRaises(frappe.ValidationError, manifest.insert)

	def test_the_manifest_file_cannot_be_removed_later(self):
		manifest = create_manifest()
		manifest.manifest = ""

		self.assertRaises(frappe.ValidationError, manifest.save)

	def test_submitting_without_a_port_is_rejected(self):
		manifest = create_manifest()
		manifest.db_set("port", "")
		manifest.reload()

		self.assertRaises(frappe.ValidationError, manifest.submit)

	def test_submitting_creates_a_consignee_for_every_master_bill(self):
		manifest = create_manifest()
		manifest.master_bl[0].consignee_name = "ICD Test Manifest Consignee"
		manifest.save()
		manifest.submit()

		self.assertTrue(frappe.db.exists("Consignee", "ICD Test Manifest Consignee"))


class TestManifestDashboard(IntegrationTestCase):
	"""The reception progress card counts each container by its freight"""

	def test_an_lcl_container_without_house_bills_counts_as_lcl(self):
		manifest = make_manifest(
			[
				{"container_no": "FCLU0000001", "freight_indicator": "FCL"},
				{"container_no": "LCLU0000001", "freight_indicator": "LCL"},
			]
		)

		data = manifest.get_dashboard_data()

		self.assertEqual((data["total_fcl"], data["total_lcl"]), (1, 1))

	def test_a_container_with_house_bills_counts_as_lcl(self):
		manifest = make_manifest(
			[{"container_no": "HBLU0000001", "freight_indicator": "FCL"}], hbl_containers=["HBLU0000001"]
		)

		self.assertEqual(manifest.get_dashboard_data()["total_lcl"], 1)


class TestUniqueMRN(IntegrationTestCase):
	"""One Draft or submitted Manifest per MRN in a company"""

	MRN = "_TEST-MRN-UNIQUE"

	def setUp(self):
		self.company = get_test_company()
		frappe.db.delete("Manifest", {"mrn": ("like", f"{self.MRN}%")})

	def tearDown(self):
		frappe.db.rollback()

	def new_manifest(self, mrn: str | None = None, company: str | None = None):
		return frappe.get_doc(
			{
				"doctype": "Manifest",
				"company": company or self.company,
				"mrn": mrn or self.MRN,
				"manifest": "/private/files/_test_unique_mrn.xlsx",
				"port": "TEAGTL",
			}
		)

	def test_a_second_manifest_of_the_mrn_is_refused(self):
		first = self.new_manifest().insert(ignore_permissions=True)

		with self.assertRaisesRegex(frappe.ValidationError, first.name):
			self.new_manifest().insert(ignore_permissions=True)

	def test_a_duplicate_draft_made_before_the_check_cannot_be_submitted(self):
		first = self.new_manifest().insert(ignore_permissions=True)
		duplicate = self.new_manifest()
		duplicate.name = f"{self.MRN}-OLD"
		duplicate.db_insert()

		with self.assertRaisesRegex(frappe.ValidationError, first.name):
			duplicate.submit()

	def test_a_cancelled_manifest_does_not_block(self):
		first = self.new_manifest().insert(ignore_permissions=True)
		first.db_set("docstatus", 2)

		self.new_manifest().insert(ignore_permissions=True)

	def test_the_same_mrn_in_another_company_is_allowed(self):
		self.new_manifest().insert(ignore_permissions=True)

		self.new_manifest(company="_Test Other ICD Company").validate_unique_mrn()

	def test_a_manifest_without_mrn_is_not_checked(self):
		self.new_manifest().insert(ignore_permissions=True)
		manifest = self.new_manifest()
		manifest.mrn = None

		manifest.validate_unique_mrn()

	def test_the_company_is_set_before_the_check(self):
		first = self.new_manifest().insert(ignore_permissions=True)
		manifest = self.new_manifest()
		manifest.company = None

		with patch.object(frappe.defaults, "get_user_default", return_value=self.company):
			self.assertRaisesRegex(
				frappe.ValidationError, first.name, manifest.insert, ignore_permissions=True
			)


class TestConsigneePhone(IntegrationTestCase):
	"""A consignee phone from TANeSW is cleaned so the Consignee can be created"""

	CONSIGNEE = "_Test Phone Consignee"

	def tearDown(self):
		frappe.db.rollback()

	def test_characters_a_phone_field_refuses_are_removed(self):
		self.assertEqual(get_clean_phone("TEL:+255715722625"), "+255715722625")
		self.assertEqual(get_clean_phone(" 255-222 122255 "), "255-222 122255")

	def test_a_value_with_no_valid_number_gives_none(self):
		for value in (None, "", "N/A", "TEL:", "1" * 21):
			self.assertIsNone(get_clean_phone(value), value)

	def test_the_consignee_is_created_with_the_clean_number(self):
		frappe.db.delete("Consignee", {"consignee_name": self.CONSIGNEE})
		manifest = frappe.new_doc("Manifest")
		manifest.append("master_bl", {"consignee_name": self.CONSIGNEE, "consignee_tel": "TEL:+255715722625"})

		manifest.create_consignees()

		self.assertEqual(frappe.db.get_value("Consignee", self.CONSIGNEE, "consignee_tel"), "+255715722625")


class TestConsigneeSpelling(FrappeTestCase):
	"""One consignee spelt in two cases, or with a line break, is one Consignee: the database sees one name"""

	CONSIGNEE = "_TEST CASE CONSIGNEE PLOT NO.1"

	def setUp(self):
		frappe.db.delete("Consignee", {"consignee_name": self.CONSIGNEE})

	def tearDown(self):
		frappe.db.rollback()

	def make_manifest(self, *spellings):
		manifest = frappe.new_doc("Manifest")
		for index, name in enumerate(spellings):
			manifest.append("master_bl", {"m_bl_no": f"_TBL{index}", "consignee_name": name})
		return manifest

	def test_two_cases_in_one_manifest_make_one_consignee(self):
		manifest = self.make_manifest(self.CONSIGNEE, "_Test Case Consignee plot no.1")

		manifest.create_consignees()

		self.assertEqual(frappe.db.count("Consignee", {"consignee_name": self.CONSIGNEE}), 1)

	def test_a_consignee_saved_in_another_case_is_not_created_again(self):
		self.make_manifest(self.CONSIGNEE).create_consignees()

		self.make_manifest("_test case consignee plot no.1", self.CONSIGNEE + "\n").create_consignees()

		self.assertEqual(frappe.db.count("Consignee", {"consignee_name": self.CONSIGNEE}), 1)

	def test_a_line_break_is_not_kept_in_the_consignee_name(self):
		self.make_manifest(self.CONSIGNEE + "\n").create_consignees()

		self.assertTrue(frappe.db.exists("Consignee", self.CONSIGNEE))

	def test_every_spelling_links_to_the_saved_consignee(self):
		manifest = self.make_manifest(self.CONSIGNEE, "_Test Case Consignee plot no.1", self.CONSIGNEE + "\n")
		manifest.create_consignees()

		self.assertEqual(set(get_bl_consignees(manifest).values()), {self.CONSIGNEE})

	def test_spacing_inside_a_name_makes_a_separate_consignee(self):
		spaced = "_TEST CASE  CONSIGNEE PLOT NO.1"
		frappe.db.delete("Consignee", {"consignee_name": spaced})
		manifest = self.make_manifest(self.CONSIGNEE, spaced)

		manifest.create_consignees()

		self.assertEqual(list(get_bl_consignees(manifest).values()), [self.CONSIGNEE, spaced])

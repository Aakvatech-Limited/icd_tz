import json
from types import SimpleNamespace
from unittest import TestCase

import frappe

from icd_tz.icd_tz.doctype.container_reception.container_reception import validate_annotation


class TestEquipmentAnnotation(TestCase):
	def test_valid_shapes(self):
		for kind, points in (
			("Point", [[0.2, 0.3]]),
			("Rectangle", [[0.2, 0.3], [0.5, 0.6]]),
			("Ellipse", [[0.2, 0.3], [0.5, 0.6]]),
			("Polygon", [[0.2, 0.3], [0.5, 0.6], [0.8, 0.3]]),
		):
			row = SimpleNamespace(
				annotation_type=kind,
				annotation_geometry=json.dumps(points),
				position_x=0.2,
				position_y=0.3,
			)
			validate_annotation(row)
			self.assertEqual(json.loads(row.annotation_geometry), points)

	def test_invalid_shapes(self):
		for kind, geometry in (
			("Rectangle", "[[0.1,0.2],[0.1,0.5]]"),
			("Polygon", "[[0.1,0.2],[0.2,0.3]]"),
			("Ellipse", "[[0.1,0.2],[1.1,0.3]]"),
			("Polygon", "not-json"),
		):
			row = SimpleNamespace(
				annotation_type=kind,
				annotation_geometry=geometry,
				position_x=0.1,
				position_y=0.2,
			)
			with self.assertRaises(frappe.ValidationError):
				validate_annotation(row)


class TestEquipmentScene(TestCase):
	def test_size_type_templates(self):
		from icd_tz.icd_tz.doctype.container_reception.equipment_scene import equipment_view

		dry = equipment_view("22G1")
		reefer = equipment_view("45R1")
		open_top = equipment_view("42U1")
		self.assertEqual((dry["length"], dry["height"]), (20, 8.5))
		self.assertEqual((reefer["length"], reefer["height"]), (40, 9.5))
		self.assertNotEqual(dry["details"]["Front"], reefer["details"]["Front"])
		self.assertNotEqual(equipment_view("42G1")["details"]["Top"], open_top["details"]["Top"])

	def test_print_projects_shapes_and_escapes_marker_identity(self):
		from xml.etree import ElementTree

		from icd_tz.icd_tz.doctype.container_reception.equipment_scene import equipment_scene_svg

		row = SimpleNamespace(
			surface="Top",
			idx=1,
			severity="Major",
			annotation_type="Rectangle",
			annotation_geometry="[[0.2,0.3],[0.5,0.6]]",
			position_x=0.2,
			position_y=0.3,
		)
		svg = ElementTree.fromstring(equipment_scene_svg("Top", "22G1", [row]))
		ns = {"svg": "http://www.w3.org/2000/svg"}
		outline = svg.findall("svg:polygon", ns)[-1]
		self.assertEqual(outline.attrib["fill-opacity"], "0.2")
		self.assertEqual(len(outline.attrib["points"].split()), 4)
		self.assertEqual(svg.find("svg:text", ns).text, "1")

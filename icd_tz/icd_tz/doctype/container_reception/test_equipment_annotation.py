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
				annotation_type=kind, annotation_geometry=json.dumps(points),
				position_x=0.2, position_y=0.3,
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
				annotation_type=kind, annotation_geometry=geometry,
				position_x=0.1, position_y=0.2,
			)
			with self.assertRaises(frappe.ValidationError):
				validate_annotation(row)

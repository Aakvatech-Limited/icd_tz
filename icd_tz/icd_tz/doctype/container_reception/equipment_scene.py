"""Shared affine container scenes for Desk and EIR. Coordinates are schematic."""

import json
import math

from icd_tz.icd_tz.api.utils import ISO_SIZE_CODE, get_container_length

SURFACES = ("Top", "Bottom", "Front", "Rear", "Right Side", "Left Side")


def equipment_scene(surface, size):
	"""Return target origin and axes, plus decorative adjoining faces.

	The target's normalized orientation is unchanged by the visual refactor.
	"""
	length = min(216, 137 + 1.75 * (get_container_length(size) or 20))
	if surface in ("Front", "Rear"):
		origin, u, v, depth = [95, 45], [75, 18], [0, 76], [84, -29]
	elif surface in ("Top", "Bottom"):
		origin, u, v, depth = [30, 45], [length, -15], [42, 32], [0, 43]
	else:
		origin, u, v, depth = [22, 52], [length, 0], [0, 76], [38, -27]
	if surface in ("Rear", "Right Side", "Bottom"):
		# Keep the displayed origin on the upper left for existing records.
		depth = [-depth[0], depth[1]] if surface == "Rear" else depth
		if surface == "Rear":
			origin = [125, 45]
	return {"origin": origin, "u": u, "v": v, "depth": depth}


def project(scene, x, y):
	origin, u, v = (scene[key] for key in ("origin", "u", "v"))
	return [origin[i] + x * u[i] + y * v[i] for i in range(2)]


def outline_points(kind, points):
	if kind in ("Rectangle", "Ellipse"):
		(a, b), (c, d) = points
		if kind == "Rectangle":
			return [[a, b], [c, b], [c, d], [a, d]]
		return [
			[
				(a + c) / 2 + (c - a) / 2 * math.cos(i * math.tau / 32),
				(b + d) / 2 + (d - b) / 2 * math.sin(i * math.tau / 32),
			]
			for i in range(32)
		]
	return points if kind == "Polygon" else []


def equipment_scene_svg(surface, size, defects):
	scene = equipment_scene(surface, size)
	depth = scene["depth"]

	def xy(point):
		return ",".join(f"{n:.3f}" for n in point)

	def shifted(point):
		return [point[i] + depth[i] for i in range(2)]

	def polygon(points, fill, stroke="#475569", opacity=1):
		vertices = " ".join(xy(point) for point in points)
		return (
			f'<polygon points="{vertices}" fill="{fill}" '
			f'fill-opacity="{opacity}" stroke="{stroke}" stroke-width="1.5"/>'
		)

	a, b, c, d = [project(scene, x, y) for x, y in ((0, 0), (1, 0), (1, 1), (0, 1))]
	edge = (a, d) if depth[0] < 0 else (b, c)
	top_edge = (d, c) if depth[1] > 0 else (a, b)
	parts = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 190" width="100%" height="135">']
	parts.append(polygon([*top_edge, shifted(top_edge[1]), shifted(top_edge[0])], "#aab9c8"))
	parts.append(polygon([*edge, shifted(edge[1]), shifted(edge[0])], "#8295a7"))
	parts.append(polygon([a, b, c, d], "#dce5ed"))
	for line in equipment_view(size)["details"][surface]:
		projected = " ".join(xy(project(scene, *point)) for point in line)
		parts.append(f'<polyline points="{projected}" stroke="#9aaabc" fill="none"/>')
	for row in defects:
		if row.surface != surface:
			continue
		kind = row.annotation_type or "Point"
		points = [[row.position_x or 0, row.position_y or 0]]
		if kind != "Point":
			try:
				candidate = json.loads(row.annotation_geometry or "[]")
			except (TypeError, ValueError):
				candidate = []
			if (
				isinstance(candidate, list)
				and len(candidate) >= 2
				and all(
					isinstance(point, list)
					and len(point) == 2
					and all(type(n) in (int, float) and 0 <= n <= 1 for n in point)
					for point in candidate
				)
			):
				points = candidate
			else:
				kind = "Point"
			if kind in ("Rectangle", "Ellipse") and len(points) != 2:
				kind = "Point"
		color = {"Minor": "#b7791f", "Major": "#c45d16", "Critical": "#b91c1c"}.get(row.severity, "#475569")
		outline = outline_points(kind, points)
		if outline:
			parts.append(polygon([project(scene, *p) for p in outline], color, color, 0.2))
		x, y = project(scene, *points[0])
		parts.append(f'<circle cx="{x:.3f}" cy="{y:.3f}" r="9" fill="{color}" stroke="white"/>')
		parts.append(
			f'<text x="{x:.3f}" y="{y + 3:.3f}" fill="white" font-size="9" text-anchor="middle">{int(row.idx)}</text>'
		)
	return "".join(parts) + "</svg>"


def equipment_view(size):
	"""Schematic exterior templates. Face coordinates remain independent of equipment type."""
	code = str(size or "").strip().upper()
	iso = ISO_SIZE_CODE.fullmatch(code)
	kind = code[2] if iso else ""
	length = get_container_length(code) or 20
	height = 9.5 if (iso and code[1] in ("5", "6")) or "HC" in code else 8.5
	ribs = 12 if length < 30 else 22
	frame = [[0.04, 0.05], [0.96, 0.05], [0.96, 0.95], [0.04, 0.95], [0.04, 0.05]]
	corrugation = [[[i / ribs, 0.1], [i / ribs, 0.9]] for i in range(1, ribs)]
	doors = [frame] + [[[x, 0.06], [x, 0.94]] for x in (0.22, 0.46, 0.5, 0.54, 0.78)]
	details = {surface: [frame, *corrugation] for surface in SURFACES}
	details["Rear"] = doors
	details["Front"] = [frame, *[[[i / 7, 0.1], [i / 7, 0.9]] for i in range(1, 7)]]
	details["Bottom"] = [frame, *[[[i / ribs, 0], [i / ribs, 1]] for i in range(1, ribs)]]
	if kind == "R" or "REEFER" in code:
		details["Front"] = [frame, *[[[0.14, i / 10], [0.86, i / 10]] for i in range(2, 9)]]
		for surface in ("Left Side", "Right Side"):
			details[surface] = [frame]
	elif kind == "U" or "OPEN TOP" in code:
		details["Top"] = [frame, *[[[i / 6, 0], [i / 6, 1]] for i in range(1, 6)]]
	elif kind == "P" or "FLAT RACK" in code:
		for surface in ("Top", "Left Side", "Right Side"):
			details[surface] = [frame]
	return {"length": length, "height": height, "width": 8, "details": details}

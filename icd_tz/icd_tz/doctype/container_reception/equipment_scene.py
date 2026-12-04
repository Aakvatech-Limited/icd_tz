"""Shared affine container scenes for Desk and EIR. Coordinates are schematic."""

import json
import math


SURFACES = ("Top", "Bottom", "Front", "Rear", "Right Side", "Left Side")


def equipment_scene(surface, size):
	"""Return target origin and axes, plus decorative adjoining faces.

	The target's normalized orientation is unchanged by the visual refactor.
	"""
	length = 216 if any(n in str(size) for n in ("40", "45")) else 165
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
			[(a + c) / 2 + (c - a) / 2 * math.cos(i * math.tau / 32),
			 (b + d) / 2 + (d - b) / 2 * math.sin(i * math.tau / 32)]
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
		return (
			f'<polygon points="{" ".join(map(xy, points))}" fill="{fill}" '
			f'fill-opacity="{opacity}" stroke="{stroke}" stroke-width="1.5"/>'
		)

	a, b, c, d = [project(scene, x, y) for x, y in ((0, 0), (1, 0), (1, 1), (0, 1))]
	edge = (a, d) if depth[0] < 0 else (b, c)
	top_edge = (d, c) if depth[1] > 0 else (a, b)
	parts = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 190" width="100%" height="135">']
	parts.append(polygon([*top_edge, shifted(top_edge[1]), shifted(top_edge[0])], "#aab9c8"))
	parts.append(polygon([*edge, shifted(edge[1]), shifted(edge[0])], "#8295a7"))
	parts.append(polygon([a, b, c, d], "#dce5ed"))
	for i in range(1, 13):
		p, q = project(scene, i / 13, .05), project(scene, i / 13, .95)
		parts.append(f'<polyline points="{xy(p)} {xy(q)}" stroke="#9aaabc" fill="none"/>')
	for row in defects:
		if row.surface != surface:
			continue
		kind = row.annotation_type or "Point"
		points = json.loads(row.annotation_geometry or "[]") or [[row.position_x, row.position_y]]
		color = {"Minor": "#b7791f", "Major": "#c45d16", "Critical": "#b91c1c"}.get(row.severity, "#475569")
		outline = outline_points(kind, points)
		if outline:
			parts.append(polygon([project(scene, *p) for p in outline], color, color, .2))
		x, y = project(scene, *points[0])
		parts.append(f'<circle cx="{x:.3f}" cy="{y:.3f}" r="9" fill="{color}" stroke="white"/>')
		parts.append(f'<text x="{x:.3f}" y="{y+3:.3f}" fill="white" font-size="9" text-anchor="middle">{int(row.idx)}</text>')
	return "".join(parts) + "</svg>"


def equipment_scene_catalog():
	"""Static geometry only: no document data or permission bypass."""
	return {
		size: {surface: equipment_scene(surface, size) for surface in SURFACES}
		for size in ("20", "40")
	}

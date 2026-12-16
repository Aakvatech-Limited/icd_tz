import frappe
from frappe import _
from frappe.utils import cint, nowdate, strip_html

ORDER = "Container Movement Order"
SWITCH = "enable_tanesw_handover_orders"


def is_enabled(company: str) -> bool:
	return bool(cint(frappe.db.get_value("ICD Setting", {"company": company}, SWITCH)))


def make_draft_order(match, row: dict) -> tuple[str | None, str]:
	"""A draft Movement Order for a handover no open Best Pick order fits: (order, message) or (None, why)

	The terminal's handover names the container, truck, trailer and driver. TANeSW does not name the
	transporter: it is the truck's Vehicle Owner. Anything unclear makes nothing and says what to fix.
	The order stays a draft: the clerk adds the gate times and submits it, so every check of the
	Movement Order still runs.
	"""

	draft = frappe.db.get_value(
		ORDER, {"manifest": match.manifest, "container_no": match.container_no, "docstatus": 0}
	)
	if draft:
		return draft, get_draft_message(draft)

	transport, why = get_transport(match)
	if not transport:
		return None, why

	order = frappe.get_doc(
		{
			"doctype": ORDER,
			"company": match.company,
			"manifest": match.manifest,
			"movement_date": nowdate(),
			**transport,
			"container_no": row.get("container_no"),
			"m_bl_no": row.get("m_bl_no"),
			"size": row.get("container_size"),
			"freight_indicator": row.get("freight_indicator"),
			"cargo_type": row.get("cargo_type"),
		}
	)
	# ICD Time In and Port Time Out are not known until the truck is at our gate: the clerk adds them
	order.flags.ignore_mandatory = True
	try:
		# the job has no user: the order's own checks decide, and all of them run before it is written
		order.insert(ignore_permissions=True)
	except frappe.ValidationError as error:
		frappe.clear_messages()
		return None, _("Movement Order refused the handover of truck {0}: {1}").format(
			match.truck, strip_html(str(error))[:300]
		)

	# its unpaid port charge note is for a clerk saving the order, not for the job
	frappe.clear_messages()
	order.add_comment(
		"Comment",
		_("Made from TANeSW carry-in {0}: truck {1}, trailer {2}, driver licence {3}").format(
			match.carry_in_base_no, match.truck, match.trailer or "-", match.driver_license or "-"
		),
	)
	return order.name, get_draft_message(order.name)


def get_draft_message(order: str) -> str:
	return _(
		"Draft Movement Order {0} was made from the TANeSW handover: add ICD Time In and Port Time Out and submit it"
	).format(order)


def get_transport(match) -> tuple[dict | None, str]:
	"""The truck, trailer, driver and transporter of the handover as records: (values, '') or (None, why)"""

	trucks = get_vehicles(match.truck)
	if not trucks:
		return None, _(
			"Truck {0} is not registered: add it as a Vehicle with its transporter as owner"
		).format(match.truck)

	owners = {truck.vehicle_owner for truck in trucks if truck.vehicle_owner}
	if len(owners) != 1:
		return None, _(
			"Truck {0} has no Vehicle Owner, or is registered under more than one: keep one transporter"
		).format(match.truck)

	trailers = get_vehicles(match.trailer)
	if not trailers:
		return None, _("Trailer {0} is not registered: add it as a Vehicle").format(match.trailer or "-")

	drivers = get_drivers(match.driver_license)
	if len(drivers) != 1:
		return None, _("No single active Driver has licence {0} ({1}): register the driver once").format(
			match.driver_license or "-", match.driver_name or "-"
		)

	transporter = owners.pop()
	return {
		"transporter": transporter,
		"truck": pick(trucks, transporter, "is_truck"),
		"trailer": pick(trailers, transporter, "is_trailer"),
		"driver": drivers[0],
	}, ""


def get_vehicles(plate: str | None) -> list:
	"""Enabled Vehicles of a plate, however its spaces and brackets were typed"""

	from icd_tz.tanesw.best_pick import normalise

	plate = normalise(plate)
	if not plate:
		return []

	return [
		vehicle
		for vehicle in frappe.get_all(
			"Vehicle",
			filters={"disabled": 0},
			fields=["name", "license_plate", "vehicle_owner", "is_truck", "is_trailer"],
		)
		if normalise(vehicle.license_plate or vehicle.name) == plate
	]


def get_drivers(license_no: str | None) -> list[str]:
	from icd_tz.tanesw.best_pick import normalise

	license_no = normalise(license_no)
	if not license_no:
		return []

	return [
		driver.name
		for driver in frappe.get_all(
			"Driver", filters={"status": "Active"}, fields=["name", "license_number"]
		)
		if normalise(driver.license_number) == license_no
	]


def pick(vehicles: list, transporter: str, flag: str) -> str:
	"""The transporter's own record of a plate, one marked as a truck or trailer first"""

	return sorted(
		vehicles,
		key=lambda vehicle: (vehicle.vehicle_owner != transporter, not vehicle.get(flag), vehicle.name),
	)[0].name

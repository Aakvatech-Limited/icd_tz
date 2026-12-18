# Copyright (c) 2024, elius mgani and contributors
# For license information, please see license.txt

import json

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.query_builder import DocType
from frappe.utils import cint, get_link_to_form, getdate, nowdate, time_diff_in_hours
from frappe.utils.background_jobs import enqueue

from icd_tz.icd_tz.api.edi.codeco import attach_gate_in
from icd_tz.icd_tz.api.edi.delivery import queue_delivery
from icd_tz.icd_tz.api.transport_charges import validate_reception_transport_unpaid
from icd_tz.icd_tz.api.utils import (
	get_country_of_destination,
	get_icd_setting,
	validate_delivered_containers,
)
from icd_tz.icd_tz.doctype.container.container import daily_update_date_container_stay
from icd_tz.icd_tz.doctype.icd_container.icd_container import PENDING_STATUS, RECEIVED_STATUS
from icd_tz.tanesw.api.carry_in import on_reception_submit
from icd_tz.tanesw.reception_date import warn_reception_date

cr = DocType("Container Reception")


class ContainerReception(Document):
	def before_save(self):
		if not self.company:
			self.company = frappe.defaults.get_user_default("Company")

		if not self.posting_date:
			self.posting_date = nowdate()

		if self.m_bl_no and not self.shipping_line_code:
			shipping_line_code = frappe.db.get_value(
				"Master BL", {"parent": self.manifest, "m_bl_no": self.m_bl_no}, "shipping_agent_code"
			)

			if shipping_line_code:
				self.shipping_line_code = shipping_line_code

		self.set_received_date()

	def set_received_date(self):
		"""Received date is posting_date if it is past the settings threshold after ship_dc_date, otherwise ship_dc_date"""

		if not self.ship_dc_date or not self.posting_date:
			return

		self.received_date = get_received_date(self.posting_date, self.ship_dc_date, self.company)

	def validate(self):
		self.validate_container_no()
		self.validate_duplicate_cr()
		self.validate_equipment_condition()
		warn_reception_date(self)

	def validate_equipment_condition(self, submitting=False):
		if not self.company:
			self.company = frappe.defaults.get_user_default("Company")
		previous = self.get_doc_before_save()
		if previous and previous.equipment_condition_policy and previous.company == self.company:
			self.equipment_condition_policy = previous.equipment_condition_policy
			self.equipment_inspection_criteria = previous.equipment_inspection_criteria
		else:
			settings = get_icd_setting(self.company)
			mandatory = cint(settings.require_equipment_condition)
			self.equipment_inspection_criteria = settings.equipment_inspection_criteria
			if not self.equipment_condition_policy or (previous and previous.company != self.company):
				self.equipment_condition_required = mandatory
			self.equipment_condition_policy = "Mandatory" if mandatory else "Optional"

		surfaces = {
			"Top": "top",
			"Bottom": "bottom",
			"Front": "front",
			"Rear": "rear",
			"Right Side": "right_side",
			"Left Side": "left_side",
		}
		for row in self.get("equipment_defects", []):
			if row.surface not in surfaces or not row.condition:
				frappe.throw(_("Defect row {0}: select a surface and condition").format(row.idx))
			validate_annotation(row)
		self.equipment_defect_count = len(self.get("equipment_defects", []))
		for surface, field in surfaces.items():
			desired = {row.condition for row in self.equipment_defects if row.surface == surface}
			for row in list(self.get(field, [])):
				if row.equipment_generated and row.state not in desired and not row.reference:
					self.remove(row)
			states = {row.state for row in self.get(field, [])}
			for state in sorted(desired - states):
				self.append(field, {"state": state, "equipment_generated": 1})
		if self.equipment_condition_completed:
			statuses = [self.get(f"equipment_{field}_status") for field in surfaces.values()]
			if any(status not in ("Inspected", "Not Accessible") for status in statuses):
				frappe.throw(_("Record the assessment status of all six surfaces."))
			if "Not Accessible" in statuses and not (self.equipment_surface_remarks or "").strip():
				frappe.throw(_("Explain why any surface was not accessible."))
		if submitting:
			if self.equipment_condition_required and not self.equipment_condition_completed:
				frappe.throw(_("Complete the equipment condition assessment before submitting."))
			if (
				self.equipment_condition_policy == "Mandatory"
				and not self.equipment_condition_required
				and not (self.equipment_condition_exception or "").strip()
			):
				frappe.throw(_("Enter an exception reason for skipping the equipment condition assessment."))

	def validate_container_no(self):
		"""A best pick movement order names its container only once the driver has picked it"""

		if not self.container_no:
			frappe.throw(
				_(
					"Container No is missing, set the container on Movement Order {0} before receiving it"
				).format(get_link_to_form("Container Movement Order", self.movement_order)),
				title=_("Container Not Set"),
			)

	def before_submit(self):
		if not self.received_date:
			frappe.throw(
				"Received Date is missing, Please make sure Ship D/C Date and Posting Date are set to proceed..!"
			)

		if not self.clerk:
			frappe.throw("Clerk is missing, Please select clerk to proceed..!")

		self.validate_equipment_condition(submitting=True)
		attach_gate_in(self)

	def on_submit(self):
		self.create_mbl_container()
		if self.freight_indicator == "LCL":
			frappe.msgprint(
				_("Unpack container {0} on a Container Unpacking to create its HBL records").format(
					frappe.bold(self.container_no)
				),
				alert=True,
			)
		self.update_container_storage_days()
		self.update_cmo_status("Received")
		self.set_icd_container_status(RECEIVED_STATUS, self.posting_date, self.transporter)
		queue_delivery(self)
		on_reception_submit(self)

	def set_icd_container_status(self, status, received_date=None, transporter=None):
		"""Whether the port storage job still counts this container, and who is paid for bringing it

		Received once the box is in the yard, and back to pending if the receipt
		is cancelled, or the port would stop charging for a box still sitting in it.
		"""

		icd_container = frappe.db.get_value(
			"ICD Container", {"manifest": self.manifest, "container_no": self.container_no}
		)
		if icd_container:
			frappe.db.set_value(
				"ICD Container",
				icd_container,
				{"status": status, "received_date": received_date, "transporter": transporter},
				update_modified=False,
			)

	def before_cancel(self):
		validate_reception_transport_unpaid(self.manifest, self.container_no)
		self.validate_delivered_containers()
		self.cancel_linked_docs()

	def validate_delivered_containers(self):
		"""Cancelling cascades to the linked documents, a container that left must keep them"""

		validate_delivered_containers(
			frappe.db.get_all("Container", {"container_reception": self.name}, pluck="name")
		)

	def on_cancel(self):
		self.update_cmo_status()
		self.set_icd_container_status(PENDING_STATUS)

	def validate_duplicate_cr(self):
		"""Validate that there is no duplicate Container Reception based on Container Movement Order (CMO)"""
		if self.movement_order:
			duplicates = (
				frappe.qb.from_(cr)
				.select(cr.name)
				.where((cr.movement_order == self.movement_order) & (cr.name != self.name))
			).run(as_dict=True)

			if len(duplicates) > 0:
				url = get_link_to_form("Container Reception", duplicates[0].name)
				frappe.throw(
					f"Another Container Reception with the same Movement Order already exists: <a href='{url}'><b>{duplicates[0].name}</b></a>"
				)

	def create_mbl_container(self):
		"""Container record under the M BL, the box as it arrived"""

		container = self.new_container()
		container.container_count = self.container_count
		container.save(ignore_permissions=True)

		enqueue(method=daily_update_date_container_stay, container_id=container.name)

		return container.name

	def new_container(self):
		"""Unsaved Container carrying what every record made from this reception shares"""

		container = frappe.new_doc("Container")
		container.container_reception = self.name
		container.container_no = self.container_no
		container.size = self.size
		container.volume = self.volume
		container.weght = self.weight
		container.seal_no_1 = self.seal_no_1
		container.seal_no_2 = self.seal_no_2
		container.seal_no_3 = self.seal_no_3
		container.port_of_destination = self.port
		container.arrival_date = frappe.db.get_value("Manifest", self.manifest, "arrival_date")
		container.ship_dc_date = self.ship_dc_date
		container.received_date = self.received_date
		container.original_location = self.container_location
		container.current_location = self.container_location
		container.abbr_for_destination = self.abbr_for_destination
		container.place_of_destination = self.place_of_destination
		container.country_of_destination = self.country_of_destination
		container.manifest = self.manifest
		container.movement_order = self.movement_order
		container.m_bl_no = self.m_bl_no
		container.status = "In Yard"
		container.reset_container_dates()

		return container

	def update_container_storage_days(self):
		"""Update the storage days of the containers based on the current received date and m_bl_no"""

		records = (
			frappe.qb.from_(cr)
			.select(cr.name)
			.where(
				(cr.name != self.name)
				& (cr.m_bl_no == self.m_bl_no)
				& (cr.manifest == self.manifest)
				& (cr.received_date != self.received_date)
			)
		).run(as_dict=True)

		if len(records) == 0:
			return

		for record in records:
			frappe.db.set_value(
				"Container Reception", record.name, "received_date", self.received_date, update_modified=False
			)

			container_ids = frappe.db.get_all("Container", {"container_reception": record.name}, ["name"])
			if len(container_ids) == 0:
				continue

			for container_id in container_ids:
				container_doc = frappe.get_doc("Container", container_id)
				container_doc.arrival_date = self.ship_dc_date
				container_doc.received_date = self.received_date
				container_doc.reset_container_dates()
				container_doc.save(ignore_permissions=True)

				enqueue(method=daily_update_date_container_stay, container_id=container_doc.name)

	def cancel_linked_docs(self):
		container_id = frappe.db.get_value("Container", {"container_reception": self.name}, ["name"])

		if not container_id:
			return

		# Check for related documents and their invoice status
		error_messages = []
		docs_to_cancel = []

		# Check Service Order
		service_orders = frappe.db.get_all(
			"Service Order",
			filters={"container_id": container_id},
			fields=["name", "sales_invoice", "sales_order"],
		)

		sales_order_ids = []
		for service_order in service_orders:
			if service_order.sales_invoice:
				service_order_url = get_link_to_form("Service Order", service_order.name)
				invoice_url = get_link_to_form("Sales Invoice", service_order.sales_invoice)
				error_messages.append(
					f"Service Order <a href='{service_order_url}'>{service_order.name}</a> has invoice: <a href='{invoice_url}'>{service_order.sales_invoice}</a>"
				)
			else:
				if (
					not service_order.sales_invoice
					and service_order.sales_order
					and service_order.sales_order not in sales_order_ids
				):
					sales_order_ids.append(service_order.sales_order)

				docs_to_cancel.append({"doc_type": "Service Order", "doc_name": service_order.name})

		inspections = frappe.db.get_all(
			"Container Inspection", filters={"container_id": container_id}, pluck="name"
		)
		docs_to_cancel.extend({"doc_type": "Container Inspection", "doc_name": name} for name in inspections)

		# Check In Yard Container Booking
		bookings = frappe.db.get_all(
			"In Yard Container Booking",
			filters={"container_id": container_id},
			fields=["name", "s_sales_invoice", "cv_sales_invoice"],
		)

		for booking in bookings:
			invoice_links = []
			if booking.s_sales_invoice:
				invoice_links.append(("Stripping Charges", booking.s_sales_invoice))
			if booking.cv_sales_invoice:
				invoice_links.append(("Custom Verification Charges", booking.cv_sales_invoice))

			if len(invoice_links) > 0:
				booking_url = get_link_to_form("In Yard Container Booking", booking.name)
				error_messages.append(
					f"In Yard Container Booking <a href='{booking_url}'>{booking.name}</a> has the following invoices:"
				)
				for charge_type, invoice_id in invoice_links:
					invoice_url = get_link_to_form("Sales Invoice", invoice_id)
					error_messages.append(f"- {charge_type}: <a href='{invoice_url}'>{invoice_id}</a>")

			else:
				docs_to_cancel.append({"doc_type": "In Yard Container Booking", "doc_name": booking.name})

		# Check Gate Pass
		gate_passes = frappe.db.get_all("Gate Pass", filters={"container_id": container_id}, fields=["name"])

		if gate_passes:
			for gate_pass in gate_passes:
				docs_to_cancel.append({"doc_type": "Gate Pass", "doc_name": gate_pass.name})

		# Check Sales Orders and Sales Invoices using m_bl_no
		if self.m_bl_no:
			# Check Sales Invoices
			sales_invoices = frappe.db.get_all(
				"Sales Invoice", filters={"m_bl_no": self.m_bl_no, "docstatus": 0}, fields=["name"]
			)

			if sales_invoices:
				for sales_invoice in sales_invoices:
					docs_to_cancel.append({"doc_type": "Sales Invoice", "doc_name": sales_invoice.name})

			# Check and delete draft Sales Orders
			# TODO: finding a better way to handle sales order linked with sales invoices
			# sales_orders = frappe.db.get_all(
			# 	"Sales Order",
			# 	filters={"m_bl_no": self.m_bl_no, "name": ["in", sales_order_ids]},
			# 	fields=["name"]
			# )

			# for sales_order in sales_orders:
			# 	docs_to_cancel.append({"doc_type": "Sales Order", "doc_name": sales_order.name})

		# If there are any error messages, throw them to prevent cancellation
		if error_messages:
			error_html = "<br>".join(error_messages)
			error_message = f"<div>Cannot cancel Container Reception due to the following linked documents with invoices:</div><br>{error_html}<br><br><div>Please cancel these documents manually before proceeding.</div>"
			frappe.throw(error_message)

		# Cancel the linked documents
		count = 0
		for record in docs_to_cancel:
			frappe.publish_progress(count * 100 / len(docs_to_cancel), title="Canceling linked documents...")
			doc = frappe.get_doc(record["doc_type"], record["doc_name"])
			doc.flags.ignore_permissions = True

			if doc.doctype != "Sales Order":
				doc.flags.ignore_links = True

			if doc.docstatus == 1:
				try:
					doc.cancel()
					doc.reload()
				except Exception as e:
					frappe.log_error(title=f"Error while canceling {doc.doctype} {doc.name}", message=str(e))
					if doc.doctype == "Sales Order":
						doc.db_set("status", "Closed")
						continue
					else:
						raise e

			doc.delete()
			count += 1

		frappe.delete_doc("Container", container_id, ignore_permissions=True)

	def update_cmo_status(self, status="Pending"):
		if not self.movement_order:
			return

		doc = frappe.get_cached_doc("Container Movement Order", self.movement_order)
		doc.status = status
		doc.save(ignore_permissions=True)

	def correct_ship_dc_date(self, new_ship_dc_date):
		"""Correct a mistakenly filled Ship D/C Date, propagating it to the Container Movement Order,
		this Container Reception, and any Container records already created from it"""

		new_ship_dc_date = getdate(new_ship_dc_date)
		if new_ship_dc_date == getdate(self.ship_dc_date):
			frappe.throw("New Ship D/C Date is the same as the current Ship D/C Date")

		old_ship_dc_date = self.ship_dc_date
		new_received_date = get_received_date(self.posting_date, new_ship_dc_date, self.company)

		if self.movement_order:
			self.update_cmo_ship_dc_date(old_ship_dc_date, new_ship_dc_date)

		self.db_set("ship_dc_date", new_ship_dc_date, update_modified=False)
		self.db_set("received_date", new_received_date, update_modified=False)
		self.add_comment(
			"Comment",
			f"Ship D/C Date changed from <b>{old_ship_dc_date}</b> to <b>{new_ship_dc_date}</b>, "
			f"Received Date recalculated to <b>{new_received_date}</b>",
		)

		if self.docstatus == 1:
			self.update_containers_received_date(new_ship_dc_date, new_received_date)

	def update_cmo_ship_dc_date(self, old_ship_dc_date, new_ship_dc_date):
		frappe.db.set_value(
			"Container Movement Order",
			self.movement_order,
			"ship_dc_date",
			new_ship_dc_date,
			update_modified=False,
		)
		frappe.get_doc(
			{
				"doctype": "Comment",
				"comment_type": "Comment",
				"comment_email": frappe.session.user,
				"reference_doctype": "Container Movement Order",
				"reference_name": self.movement_order,
				"content": (
					f"Ship D/C Date changed from <b>{old_ship_dc_date}</b> to <b>{new_ship_dc_date}</b> "
					f"via Container Reception {get_link_to_form('Container Reception', self.name)}"
				),
			}
		).insert(ignore_permissions=True)

	def update_containers_received_date(self, new_ship_dc_date, new_received_date):
		container_ids = frappe.db.get_all("Container", {"container_reception": self.name}, ["name"])

		for container_id in container_ids:
			container_doc = frappe.get_doc("Container", container_id.name)
			container_doc.ship_dc_date = new_ship_dc_date
			container_doc.received_date = new_received_date
			container_doc.reset_container_dates()
			container_doc.save(ignore_permissions=True)

			enqueue(method=daily_update_date_container_stay, container_id=container_doc.name)


def get_received_date(posting_date, ship_dc_date, company: str):
	"""Received date is posting_date if it is past the settings threshold after ship_dc_date, otherwise ship_dc_date"""

	threshold_hours = get_icd_setting(company).received_date_threshold_hours
	hours_after_ship_dc_date = time_diff_in_hours(posting_date, ship_dc_date)
	if hours_after_ship_dc_date >= threshold_hours:
		return getdate(posting_date)

	return getdate(ship_dc_date)


@frappe.whitelist()
def update_ship_dc_date(container_reception, new_ship_dc_date):
	"""Correct the Ship D/C Date on a Container Reception and its linked Container Movement Order"""

	doc = frappe.get_doc("Container Reception", container_reception)
	doc.check_permission("write")
	doc.correct_ship_dc_date(new_ship_dc_date)


@frappe.whitelist()
def get_container_details(manifest, container_no):
	"""Get the details of a container based on the container no and manifest"""

	container = frappe.db.get_all(
		"Containers Detail", filters={"parent": manifest, "container_no": container_no}, fields=["*"]
	)

	if len(container) > 0:
		container_row = container[0]
		abbr_for_destination = frappe.db.get_value(
			"Master BL", {"parent": manifest, "m_bl_no": container_row.m_bl_no}, "place_of_destination"
		)
		container_row.update(get_destination_details(abbr_for_destination))

		return container_row


def get_destination_details(abbr_for_destination: str | None) -> dict:
	"""Country and destination group of a place of destination code, such as TZDAR"""

	country_code = str(abbr_for_destination)[:2]
	place_of_destination = {"TZ": "Local", "CD": "DRC"}.get(country_code, "Other")

	return {
		"abbr_for_destination": abbr_for_destination,
		"country_of_destination": get_country_of_destination(abbr_for_destination),
		"place_of_destination": place_of_destination,
	}


@frappe.whitelist()
def get_equipment_condition_default(company: str) -> dict:
	"""Return only the reception policy for a company accessible to the operator."""
	if not frappe.has_permission("Container Reception", "create"):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	frappe.get_doc("Company", company).check_permission("read")
	settings = get_icd_setting(company)
	return {
		"required": cint(settings.require_equipment_condition),
		"criteria": settings.equipment_inspection_criteria,
	}


def validate_annotation(row):
	"""Validate normalized geometry before it is used in diagrams or print."""

	def valid_point(point):
		return (
			isinstance(point, list)
			and len(point) == 2
			and all(type(value) in (int, float) and 0 <= value <= 1 for value in point)
		)

	kind = row.annotation_type or "Point"
	if kind == "Point":
		points = [[row.position_x, row.position_y]]
	else:
		try:
			points = json.loads(row.annotation_geometry or "[]")
		except (TypeError, ValueError):
			points = []
		if kind not in ("Rectangle", "Ellipse", "Polygon"):
			frappe.throw(_("Unknown annotation type."))
		if not isinstance(points, list) or not 2 <= len(points) <= 100:
			frappe.throw(_("Invalid annotation geometry."))
		if kind in ("Rectangle", "Ellipse") and len(points) != 2:
			frappe.throw(_("Rectangle or ellipse requires two corners."))
		if kind == "Polygon" and len(points) < 3:
			frappe.throw(_("Polygon requires at least three points."))
	if not all(valid_point(point) for point in points):
		frappe.throw(_("Annotation coordinates must be between zero and one."))
	if kind in ("Rectangle", "Ellipse") and (points[0][0] == points[1][0] or points[0][1] == points[1][1]):
		frappe.throw(_("Annotation area must have nonzero width and height."))
	row.position_x, row.position_y = points[0]
	row.annotation_type = kind
	row.annotation_geometry = json.dumps(points, separators=(",", ":"))


@frappe.whitelist()
def get_equipment_view(size: str | None = None) -> dict:
	from icd_tz.icd_tz.doctype.container_reception.equipment_scene import equipment_view

	if not frappe.has_permission("Container Reception", "read"):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	return equipment_view(size)

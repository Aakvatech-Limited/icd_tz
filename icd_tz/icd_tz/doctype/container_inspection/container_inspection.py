# Copyright (c) 2024, elius mgani and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_url_to_form, nowdate

from icd_tz.icd_tz.api.utils import (
	get_cargo_container_ids,
	get_delivered_containers,
	validate_cf_agent,
	validate_delivered_container,
	validate_draft_doc,
)


class ContainerInspection(Document):
	def before_cancel(self):
		validate_delivered_container(self.container_id, self.container_no, action="cancelled")

	def after_insert(self):
		self.update_in_yard_booking(value=self.name)
		self.update_container_status("At Inspection")

	def before_save(self):
		if not self.company:
			self.company = frappe.defaults.get_user_default("Company")

	def validate(self):
		validate_draft_doc("In Yard Container Booking", self.in_yard_container_booking)
		validate_cf_agent(self)
		self.set_additional_inspection()

		# container_id is fetched from the booking, so check only after it is resolved
		if self.is_new():
			validate_delivered_container(self.container_id, self.container_no)

		self.validate_duplicate_inspection()
		self.set_container_status()

	def set_container_status(self):
		"""An HBL container is loose cargo, so its status is always LCL"""

		if self.h_bl_no:
			self.container_status = "LCL"

	def set_additional_inspection(self):
		"""An inspection raised from an additional booking is itself an additional inspection"""

		if not self.in_yard_container_booking:
			return

		booking = frappe.db.get_value(
			"In Yard Container Booking",
			self.in_yard_container_booking,
			["container_id", "is_additional_booking"],
			as_dict=True,
		)

		self.is_additional_inspection = booking.is_additional_booking
		if not self.container_id:
			self.container_id = booking.container_id

	def validate_duplicate_inspection(self):
		"""Allow one inspection per container, a repeat one must come from an additional booking"""

		if self.is_additional_inspection == 1:
			return

		existing_inspections = frappe.db.get_all(
			"Container Inspection",
			filters={
				"container_id": self.container_id,
				"docstatus": ["!=", 2],
				"name": ["!=", self.name],
			},
			pluck="name",
		)
		if len(existing_inspections) == 0:
			return

		url = get_url_to_form("Container Inspection", existing_inspections[0])
		frappe.throw(
			f"Inspection <a href='{url}'><b>{existing_inspections[0]}</b></a> already exists for Container: "
			f"<b>{self.container_no}</b>.<br>If another inspection is needed, create an additional Booking "
			"from that Container Inspection record first."
		)

	def before_submit(self):
		mandatory_fields = ["inspector_name", "icd_official", "container_status"]
		if self.is_change_of_status:
			mandatory_fields += ["volume", "counted_packages"]

		missing = [self.meta.get_label(field) for field in mandatory_fields if not self.get(field)]
		if missing:
			frappe.throw(
				_("Set {0} before you submit the inspection").format(", ".join(map(frappe.bold, missing))),
				title=_("Missing Inspection Details"),
			)

	def on_submit(self):
		self.update_container_doc()
		if self.is_change_of_status:
			self.unpack_container()

	@property
	def is_change_of_status(self) -> bool:
		"""The consignee changed an FCL box to LCL, so it is unpacked and charged for the change"""

		return self.container_status == "LCL" and not self.h_bl_no

	def unpack_container(self):
		"""Split the box into the consignee's HBL record and the empty box left for the shipping line"""

		unpacking = frappe.new_doc("Container Unpacking")
		unpacking.update(
			{
				"container_id": self.container_id,
				"container_inspection": self.name,
				"clerk": self.icd_official,
				"unpacking_location": self.new_container_location,
			}
		)
		unpacking.insert(ignore_permissions=True)
		unpacking.submit()

	def on_trash(self):
		self.update_in_yard_booking()
		self.update_container_status("At Booking")

	def update_container_status(self, status):
		if not self.container_id:
			return

		frappe.db.set_value("Container", self.container_id, "status", status)

	def update_in_yard_booking(self, value=None):
		if not self.in_yard_container_booking:
			return

		frappe.db.set_value(
			"In Yard Container Booking", self.in_yard_container_booking, "container_inspection", value
		)

	def update_container_doc(self):
		if not self.container_id:
			return

		container_doc = frappe.get_doc("Container", self.container_id)
		if self.new_container_location:
			container_doc.current_location = self.new_container_location

		if self.c_and_f_company and not container_doc.c_and_f_company:
			container_doc.c_and_f_company = self.c_and_f_company

		if self.is_change_of_status:
			container_doc.has_change_of_status_charge = 1

		container_doc.last_inspection_date = nowdate()
		container_doc.save(ignore_permissions=True)


@frappe.whitelist()
def create_bulk_inspections(data):
	data = frappe.parse_json(data)

	filters = {"docstatus": 1}

	if data.get("m_bl_no"):
		filters["m_bl_no"] = data.get("m_bl_no")
		filters["h_bl_no"] = ["is", "not set"]
		filters["container_id"] = ["in", get_cargo_container_ids(data.get("m_bl_no"))]
	elif data.get("h_bl_no"):
		filters["h_bl_no"] = data.get("h_bl_no")

	bookings = frappe.db.get_all(
		"In Yard Container Booking",
		filters=filters,
		fields=[
			"name",
			"container_id",
			"inspection_date",
			"container_inspection",
			"is_additional_booking",
		],
	)
	if len(bookings) == 0:
		msg = ""
		if data.get("m_bl_no"):
			msg = f"M BL No: <b>{data.get('m_bl_no')}</b>"
		elif data.get("h_bl_no"):
			msg = f"H BL No: <b>{data.get('h_bl_no')}</b>"

		frappe.msgprint(f"No submitted Container Bookings found for {msg}")
		return

	container_ids = [booking.container_id for booking in bookings]
	inspected_containers = set(
		frappe.db.get_all(
			"Container Inspection",
			filters={"container_id": ["in", container_ids], "docstatus": ["!=", 2]},
			fields=["container_id"],
			pluck="container_id",
		)
	)
	delivered_containers = set(get_delivered_containers(container_ids))

	count = 0
	skipped = 0
	for booking in bookings:
		if booking.container_id in delivered_containers:
			skipped += 1
			continue

		if booking.container_inspection:
			skipped += 1
			continue

		# an additional booking always needs its own inspection
		if booking.is_additional_booking != 1 and booking.container_id in inspected_containers:
			skipped += 1
			continue

		doc = frappe.new_doc("Container Inspection")
		doc.in_yard_container_booking = booking.name
		doc.container_id = booking.container_id
		doc.inspector_name = data.get("inspector_name")
		doc.inspection_date = booking.inspection_date

		doc.flags.ignore_permissions = True
		doc.insert()
		doc.reload()

		if doc.get("name"):
			count += 1

	if skipped > 0:
		frappe.msgprint(
			f"Skipped <b>{skipped}</b> of <b>{len(bookings)}</b> Booking(s), they already have an Inspection "
			"or their containers have already been delivered"
		)

	return count


@frappe.whitelist()
def get_gate_in_reception(inspection: str) -> str | None:
	"""Resolve the gate-in record for an existing inspection, including HBL inspections."""
	doc = frappe.get_doc("Container Inspection", inspection)
	doc.check_permission("read")
	if not doc.container_id:
		return
	reception = frappe.db.get_value("Container", doc.container_id, "container_reception")
	if not reception:
		return
	return next(
		iter(
			frappe.get_list("Container Reception", filters={"name": reception, "docstatus": 1}, pluck="name")
		),
		None,
	)

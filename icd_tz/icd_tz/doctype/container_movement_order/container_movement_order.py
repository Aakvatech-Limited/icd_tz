# Copyright (c) 2024, elius mgani and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.query_builder import DocType
from frappe.query_builder.functions import IfNull
from frappe.utils import cint, escape_html, get_url_to_form

from icd_tz.icd_tz.api.port_expenses import get_unpaid_port_charges
from icd_tz.icd_tz.api.tanesw import get_discharge_date
from icd_tz.icd_tz.api.utils import validate_delivered_containers
from icd_tz.tanesw.manifest_sync import GONE_STATUSES

mf = DocType("Manifest")
mb = DocType("Master BL")
cd = DocType("Containers Detail")
cmo = DocType("Container Movement Order")

# filled after submit on a best pick order, once the driver has picked the container
CONTAINER_FIELDS = (
	"container_no",
	"m_bl_no",
	"size",
	"freight_indicator",
	"cargo_type",
	"ship_dc_date",
	"container_count",
)


class ContainerMovementOrder(Document):
	def before_insert(self):
		self.update_container_count()

	def before_save(self):
		if not self.company:
			self.company = frappe.defaults.get_user_default("Company")

		self.set_ship_dc_date()

	def validate(self):
		if self.container_no:
			self.validate_container()
			self.report_unpaid_port_charges()

	def before_submit(self):
		self.validate_best_pick()
		if self.container_no:
			self.validate_container_can_leave_port()

		self.status = "Pending"

	def validate_container(self):
		self.validate_container_is_in_manifest()
		self.validate_duplicate_cmo_per_container_number()

	def validate_container_can_leave_port(self):
		self.validate_ship_dc_date()
		self.validate_port_charges_are_paid()

	def validate_best_pick(self):
		"""A best pick order leaves for the port before anyone can say which container it brings"""

		if self.best_pick and self.container_no:
			frappe.throw(
				_(
					"Remove Container No or untick Based on Best Pick, a Best Pick order is submitted without a container"
				),
				title=_("Best Pick"),
			)

		if not self.best_pick and not self.container_no:
			frappe.throw(
				_("Container No is required, tick Based on Best Pick if the container is not known yet"),
				title=_("Best Pick"),
			)

	def before_update_after_submit(self):
		if not any(self.has_value_changed(fieldname) for fieldname in CONTAINER_FIELDS):
			return

		self.validate_container_can_be_set()
		self.validate_container()
		self.set_ship_dc_date()
		self.validate_container_can_leave_port()
		self.update_container_count()

	def validate_container_can_be_set(self):
		"""Only the container a best pick order brought is set after submit, and only once"""

		if not self.best_pick or self.get_doc_before_save().container_no or not self.container_no:
			frappe.throw(
				_(
					"Container details of a submitted Movement Order can only be set once, on a Best Pick order"
				),
				title=_("Best Pick"),
			)

	def on_update_after_submit(self):
		if self.has_value_changed("container_no"):
			self.update_container_has_order()

	def report_unpaid_port_charges(self):
		"""Say what the terminal is still owed, while the order can still wait

		Only while it is a draft: validate runs on submit as well, where the
		refusal says the same thing and saying it twice helps nobody.
		"""

		if self.docstatus != 0:
			return

		unpaid = get_unpaid_port_charges(self.manifest, self.container_no)
		if unpaid:
			frappe.msgprint(
				get_unpaid_charges_message(self.container_no, unpaid),
				title=_("Port Charges Not Paid"),
				indicator="orange",
			)

	def validate_port_charges_are_paid(self):
		"""The box cannot leave the port on charges nobody has settled"""

		unpaid = get_unpaid_port_charges(self.manifest, self.container_no)
		if unpaid:
			frappe.throw(
				get_unpaid_charges_message(self.container_no, unpaid),
				title=_("Port Charges Not Paid"),
			)

	def set_ship_dc_date(self):
		"""Discharge date of the container, a date already on the document is kept

		The discharge job has usually stored it on the ICD Container already, so
		TANeSW is asked only when it has not.
		"""

		if self.ship_dc_date or not self.manifest or not self.container_no:
			return

		self.ship_dc_date = frappe.db.get_value(
			"ICD Container", {"manifest": self.manifest, "container_no": self.container_no}, "ship_dc_date"
		) or get_discharge_date(self.container_no, self.m_bl_no)

	def validate_ship_dc_date(self):
		if not self.ship_dc_date:
			frappe.throw(
				"Ship D/C Date could not be fetched from TANeSW for Container: "
				f"<b>{self.container_no}</b>, Please fill it before submitting this document"
			)

	def on_submit(self):
		self.update_container_has_order()

	def before_cancel(self):
		self.validate_delivered_containers()
		self.validate_cmo_links()

	def validate_delivered_containers(self):
		"""A movement order of a container that has left the ICD must stay as it is"""

		validate_delivered_containers(
			frappe.db.get_all(
				"Container", {"manifest": self.manifest, "container_no": self.container_no}, pluck="name"
			)
		)

	def on_cancel(self):
		self.update_container_has_order(value=0)

	def validate_container_is_in_manifest(self):
		"""Validate that the container number is in the selected manifest"""

		if not frappe.db.exists(
			"Containers Detail", {"parent": self.manifest, "container_no": self.container_no}
		):
			frappe.throw(
				f"Container: {self.container_no} does not belong to the this Manifest: {self.manifest}"
			)

	def validate_duplicate_cmo_per_container_number(self):
		"""Validate the duplicate of cmo per container number"""
		duplicates = (
			frappe.qb.from_(cmo)
			.select(cmo.name.as_("cmo_id"))
			.where(
				(cmo.manifest == self.manifest)
				& (cmo.container_no == self.container_no)
				& (cmo.name != self.name)
			)
		).run(as_dict=True)
		if duplicates:
			url = get_url_to_form("Container Movement Order", duplicates[0].cmo_id)
			frappe.throw(
				f"Container: {self.container_no} already has a Movement Order: <a href='{url}'>{duplicates[0].cmo_id}</a>"
			)

	def update_container_has_order(self, value=1):
		"""Update the status of the container to Has Order"""
		if self.container_no:
			frappe.db.set_value(
				"Containers Detail",
				{"parent": self.manifest, "container_no": self.container_no},
				"has_order",
				value,
			)

	def update_container_count(self):
		"""Update the container count based on the manifest and m_bl_no"""

		if self.manifest and self.m_bl_no and not self.container_count:
			total_count = frappe.db.get_value(
				"Master BL", {"parent": self.manifest, "m_bl_no": self.m_bl_no}, "number_of_containers"
			)

			current_count = frappe.db.count(
				"Container Movement Order", {"manifest": self.manifest, "m_bl_no": self.m_bl_no}
			)

			self.container_count = f"{current_count + 1}/{total_count}"

	def validate_cmo_links(self):
		reception_records = frappe.db.get_all(
			"Container Reception",
			{"movement_order": self.name},
		)
		if len(reception_records) == 0:
			return

		frappe.throw(
			f"Do not cancel this Movement Order: {self.name}, It is linked with Container Reception: {reception_records[0].name}"
		)


def get_unpaid_charges_message(container_no: str, unpaid: list) -> str:
	"""The charges set off from the sentence so they are read at a glance"""

	chips = "".join(
		"<span style='background:#fff7ed;color:#9a3412;border:1px solid #fed7aa;"
		"border-radius:10px;padding:2px 10px;margin:0 6px 6px 0;display:inline-block'>"
		f"{escape_html(charge)}</span>"
		for charge in unpaid
	)
	sentence = _("Port Charges has not been paid yet for this container {0}:").format(
		f"<b>{escape_html(container_no or '')}</b>"
	)

	return f"<div>{sentence}</div><div style='margin-top:8px'>{chips}</div>"


@frappe.whitelist()
def get_manifest_details(manifest, m_bl_no=None):
	"""Containers of a manifest still to order: one TANeSW took off, diverted or sent away is left out"""

	query = (
		frappe.qb.from_(mf)
		.inner_join(cd)
		.on(mf.name == cd.parent)
		.inner_join(mb)
		.on(cd.m_bl_no == mb.m_bl_no)
		.select(
			mf.mrn,
			mf.vessel_name,
			mf.tpa_uid,
			mf.voyage_no,
			mf.arrival_date,
			mf.call_sign,
			mf.company,
			cd.container_no,
			cd.m_bl_no,
			cd.container_size,
			cd.freight_indicator,
			mb.cargo_classification.as_("cargo_type"),
		)
		.where(
			(mf.name == manifest)
			& (cd.has_order == 0)
			& (cd.parent == manifest)
			& (mb.parent == manifest)
			& IfNull(cd.tanesw_status, "").notin(GONE_STATUSES)
		)
	)

	if m_bl_no:
		query = query.where((mb.m_bl_no == m_bl_no) & (cd.m_bl_no == m_bl_no))

	details = query.run(as_dict=True)

	return details

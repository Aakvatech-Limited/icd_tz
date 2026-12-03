import frappe
from frappe.model.document import Document

from icd_tz.tanesw.manifest_sync import enqueue_update, is_manifest_sync_on, update_from_transfer


class ContainerTransfer(Document):
	"""A Simple Transfer between our ICD and another ICD, read from TANeSW: the ICD never files one"""

	def on_update(self):
		if is_manifest_sync_on(self.company):
			enqueue_update(update_from_transfer, self.name)


def on_doctype_update():
	frappe.db.add_unique(
		"Container Transfer",
		["company", "declaration_no"],
		constraint_name="unique_container_transfer_key",
	)

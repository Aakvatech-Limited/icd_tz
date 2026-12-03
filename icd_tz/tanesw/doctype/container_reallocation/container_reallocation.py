from frappe.model.document import Document

from icd_tz.tanesw.doctype.vessel_allocation.vessel_allocation import is_allocation_alerts_on
from icd_tz.tanesw.manifest_sync import PENDING, enqueue_update, is_manifest_sync_on, update_from_reallocation


class ContainerReallocation(Document):
	def before_insert(self):
		if is_manifest_sync_on(self.company):
			self.manifest_update = PENDING

	def validate(self):
		self.send_alerts = is_allocation_alerts_on(self.company)

	def after_insert(self):
		if self.manifest_update == PENDING:
			enqueue_update(update_from_reallocation, self.name)

from frappe.model.document import Document

from icd_tz.tanesw.doctype.vessel_allocation.vessel_allocation import is_allocation_alerts_on


class ContainerReallocation(Document):
	def validate(self):
		self.send_alerts = is_allocation_alerts_on(self.company)

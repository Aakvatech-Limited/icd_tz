import frappe
from frappe import _
from frappe.model.document import Document

from icd_tz.tanesw.doctype.transfer_declaration.transfer_declaration import EDITABLE_STATUSES


class TransferDeclarationChange(Document):
	def validate(self):
		# the TANeSW read-back writes every status, the ERP only changes TANeSW still takes edits on
		if not self.flags.from_tanesw and not self.is_new() and not self.is_editable:
			frappe.throw(
				_("{0} {1} in status {2} can no longer be changed").format(
					_(self.change_type), frappe.bold(self.change_no), frappe.bold(self.status)
				),
				title=_("Not Editable"),
			)

	@property
	def is_editable(self) -> bool:
		return (self.get_db_value("status") or "") in EDITABLE_STATUSES

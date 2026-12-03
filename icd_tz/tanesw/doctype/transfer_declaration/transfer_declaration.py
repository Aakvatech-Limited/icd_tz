import frappe
from frappe import _
from frappe.model.document import Document

# registered, received with an error, returned: TANeSW still takes changes in these
EDITABLE_STATUSES = ("", "A01", "A05", "D09")
OWN_DRIVER = "OWN"


class TransferDeclaration(Document):
	def validate(self):
		# the TANeSW sync writes every status, the ERP only declarations TANeSW still takes changes on
		if not self.flags.from_tanesw and not self.is_new() and not self.is_editable:
			frappe.throw(
				_("Declaration {0} in status {1} can no longer be changed").format(
					frappe.bold(self.declaration_no), frappe.bold(self.status)
				),
				title=_("Not Editable"),
			)
		self.validate_vehicles()

	@property
	def is_editable(self) -> bool:
		return (self.get_db_value("status") or "") in EDITABLE_STATUSES

	def validate_vehicles(self):
		"""The portal's checks: a licence once per vehicle, and a vehicle and C45 unless the drivers drive their own"""

		seen = set()
		for row in self.vehicles:
			key = (row.driver_license, row.vehicle_no)
			if key in seen:
				frappe.throw(
					_("Row {0}: licence {1} is already on this vehicle").format(row.idx, row.driver_license),
					title=_("Duplicate Vehicle"),
				)
			seen.add(key)

			if row.driving_type != OWN_DRIVER and not (row.vehicle_no and row.c45_no):
				frappe.throw(
					_("Row {0}: Vehicle No and C45 No are required unless the Driving Type is OWN").format(
						row.idx
					),
					title=_("Missing Vehicle"),
				)


def on_doctype_update():
	frappe.db.add_unique(
		"Transfer Declaration",
		["company", "declaration_no"],
		constraint_name="unique_transfer_declaration_key",
	)

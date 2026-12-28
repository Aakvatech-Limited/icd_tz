import frappe

from icd_tz.tanesw.api.client import WRITE_SWITCHES

OLD_SWITCH = "enable_tanesw_write_operations"


def execute():
	"""Each kind of TANeSW write now has its own switch: an ICD that had writes on keeps every kind on"""

	if not frappe.db.has_column("ICD Setting", OLD_SWITCH):
		return

	setting = frappe.qb.DocType("ICD Setting")
	names = frappe.qb.from_(setting).select(setting.name).where(setting[OLD_SWITCH] == 1).run(pluck=True)
	for name in names:
		frappe.db.set_value(
			"ICD Setting",
			name,
			{fieldname: 1 for fieldname, _label in WRITE_SWITCHES.values()},
			update_modified=False,
		)

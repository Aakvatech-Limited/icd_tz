import frappe

from icd_tz.patches.create_tanesw_user_role import TANESW_USER_ROLE

DETAILS = """<table>
<tr><td>Vessel</td><td><b>{{ doc.vessel_name or "" }}</b></td></tr>
<tr><td>MRN</td><td><b>{{ doc.mrn }}</b></td></tr>
<tr><td>Voyage</td><td><b>{{ doc.voyage_number or "" }}</b></td></tr>
<tr><td>Arrival</td><td><b>{{ frappe.utils.formatdate(doc.arrival_date) if doc.arrival_date else "" }}</b></td></tr>
<tr><td>B/Ls for Us</td><td><b>{{ doc.bl_count }}</b></td></tr>
<tr><td>Containers for Us</td><td><b>{{ doc.container_count }}</b></td></tr>
<tr><td>Landed</td><td><b>{{ doc.landed_count }}</b></td></tr>
<tr><td>Declared to Us</td><td><b>{{ doc.declared_count }}</b></td></tr>
<tr><td>Ready to Declare</td><td><b>{{ doc.available_count }}</b></td></tr>
</table>
<p><a href="{{ frappe.utils.get_url_to_form(doc.doctype, doc.name) }}">Open the Vessel Allocation</a></p>"""

NOTIFICATIONS = (
	{
		"name": "TANeSW New Vessel Allocation",
		"event": "New",
		"last_event": "New Allocation",
		"subject": "New vessel allocation: {{ doc.vessel_name or doc.mrn }}, "
		"{{ doc.bl_count }} B/Ls, {{ doc.container_count }} containers",
	},
	{
		"name": "TANeSW Vessel Allocation Changed",
		"event": "Value Change",
		"value_changed": "last_changed",
		"last_event": "Allocation Changed",
		"subject": "Vessel allocation changed: {{ doc.vessel_name or doc.mrn }}, "
		"now {{ doc.bl_count }} B/Ls, {{ doc.container_count }} containers",
	},
	{
		"name": "TANeSW Containers Ready to Declare",
		"event": "Value Change",
		"value_changed": "last_changed",
		"last_event": "Containers Landed",
		"subject": "Ready to declare: {{ doc.vessel_name or doc.mrn }}, "
		"{{ doc.available_count }} containers waiting for declaration",
	},
)


def execute():
	"""Create the three alerts of the Vessel Allocation watch, unless they exist

	Each sends an email and a bell notification to the TANeSW User role. They are not standard, so a
	System Manager can change the recipients, subject or message on the Notification itself.
	"""

	for values in NOTIFICATIONS:
		if frappe.db.exists("Notification", values["name"]):
			continue

		notification = frappe.get_doc(
			{
				"doctype": "Notification",
				"name": values["name"],
				"enabled": 1,
				"channel": "Email",
				"send_system_notification": 1,
				"document_type": "Vessel Allocation",
				"event": values["event"],
				"value_changed": values.get("value_changed"),
				"condition": f'doc.send_alerts and doc.last_event == "{values["last_event"]}"',
				"subject": values["subject"],
				"message": DETAILS,
				"recipients": [{"receiver_by_role": TANESW_USER_ROLE}],
			}
		)
		notification.insert()

import frappe

from icd_tz.patches.create_tanesw_user_role import TANESW_USER_ROLE

DETAILS = """<table>
<tr><td>Container</td><td><b>{{ doc.container_no }}</b></td></tr>
<tr><td>Vessel</td><td><b>{{ doc.vessel_name or "" }}</b></td></tr>
<tr><td>MRN</td><td><b>{{ doc.mrn or "" }}</b></td></tr>
<tr><td>B/L</td><td><b>{{ doc.bl_no or "" }}</b></td></tr>
<tr><td>New Place</td><td><b>{{ doc.new_place_code or "" }}</b></td></tr>
<tr><td>Moved On</td><td><b>{{ frappe.utils.format_datetime(doc.moved_on) if doc.moved_on else "" }}</b></td></tr>
</table>
<p><a href="{{ frappe.utils.get_url_to_form(doc.doctype, doc.name) }}">Open the Container Reallocation</a></p>"""

NOTIFICATIONS = (
	{
		"name": "TANeSW Container Removed from Allocation",
		"change_type": "Removed",
		"subject": "Container {{ doc.container_no }} taken off our allocation ({{ doc.vessel_name or doc.mrn }})",
	},
	{
		"name": "TANeSW Container Added to Allocation",
		"change_type": "Added",
		"subject": "Container {{ doc.container_no }} added to our allocation ({{ doc.vessel_name or doc.mrn }})",
	},
	{
		"name": "TANeSW Container Diverted",
		"change_type": "Diverted",
		"subject": "Container {{ doc.container_no }} diverted to {{ doc.new_place_code or 'another ICD' }}",
	},
)


def execute():
	"""Create the three alerts of the container reallocation tracking, unless they exist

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
				"document_type": "Container Reallocation",
				"event": "New",
				"condition": f'doc.send_alerts and doc.change_type == "{values["change_type"]}"',
				"subject": values["subject"],
				"message": DETAILS,
				"recipients": [{"receiver_by_role": TANESW_USER_ROLE}],
			}
		)
		notification.insert()

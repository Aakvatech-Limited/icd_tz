import frappe

from icd_tz.patches.create_tanesw_user_role import TANESW_USER_ROLE

NAME = "TANeSW Charged Container Not Coming"
DETAILS = """<table>
<tr><td>Container</td><td><b>{{ doc.container_no }}</b></td></tr>
<tr><td>Change</td><td><b>{{ doc.change_type }}</b></td></tr>
<tr><td>MRN</td><td><b>{{ doc.mrn or "" }}</b></td></tr>
<tr><td>Manifest</td><td><b>{{ doc.manifest or "" }}</b></td></tr>
<tr><td>Submitted Port Charges</td><td><b>{{ (doc.charged_documents or "").replace("\\n", ", ") }}</b></td></tr>
</table>
<p><a href="{{ frappe.utils.get_url_to_form(doc.doctype, doc.name) }}">Open the Container Reallocation</a></p>"""


def execute():
	"""Create the alert for port charges already submitted on a box TANeSW took off or diverted, unless it exists

	It sends an email and a bell notification to the TANeSW User role. It is not standard, so a System
	Manager can change the recipients, subject or message on the Notification itself.
	"""

	if frappe.db.exists("Notification", NAME):
		return

	frappe.get_doc(
		{
			"doctype": "Notification",
			"name": NAME,
			"enabled": 1,
			"channel": "Email",
			"send_system_notification": 1,
			"document_type": "Container Reallocation",
			"event": "Value Change",
			"value_changed": "charged_documents",
			"condition": "doc.send_alerts and doc.charged_documents",
			"subject": "Port charges already submitted for container {{ doc.container_no }} ({{ doc.change_type }})",
			"message": DETAILS,
			"recipients": [{"receiver_by_role": TANESW_USER_ROLE}],
		}
	).insert()

import frappe

from icd_tz.patches.create_tanesw_user_role import TANESW_USER_ROLE

NAME = "TANeSW Cargo Scheduled for Stripping"
DETAILS = """<table>
<tr><td>CRN</td><td><b>{{ doc.crn }}</b></td></tr>
<tr><td>MRN</td><td><b>{{ doc.mrn or "" }}</b></td></tr>
<tr><td>Container</td><td><b>{{ doc.container_no or "" }}</b></td></tr>
<tr><td>B/L</td><td><b>{{ doc.bl_no or "" }}</b></td></tr>
<tr><td>House B/L</td><td><b>{{ doc.hbl_no or "" }}</b></td></tr>
<tr><td>Status</td><td><b>{{ doc.status or "" }}</b></td></tr>
</table>
<p><a href="{{ frappe.utils.get_url_to_form(doc.doctype, doc.name) }}">Open the Stripping Schedule</a></p>"""


def execute():
	"""Create the alert for cargo TANeSW newly schedules for stripping at our ICD, unless it exists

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
			"document_type": "Stripping Schedule",
			"event": "New",
			"condition": 'doc.send_alerts and doc.status == "Register Enable"',
			"subject": "Cargo scheduled for stripping: CRN {{ doc.crn }}, MRN {{ doc.mrn or '' }}",
			"message": DETAILS,
			"recipients": [{"receiver_by_role": TANESW_USER_ROLE}],
		}
	).insert()

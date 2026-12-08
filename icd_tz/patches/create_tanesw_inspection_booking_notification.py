import frappe

from icd_tz.patches.create_tanesw_user_role import TANESW_USER_ROLE

NAME = "TANeSW Joint Inspection Booked"
DETAILS = """<table>
<tr><td>TANSAD</td><td><b>{{ doc.tansad_no }}</b></td></tr>
<tr><td>Inspection Date</td><td><b>{{ frappe.utils.formatdate(doc.booking_date) if doc.booking_date else "" }}</b></td></tr>
<tr><td>B/L</td><td><b>{{ doc.bl_no or "" }}</b></td></tr>
<tr><td>Consignee</td><td><b>{{ doc.consignee_name or "" }}</b></td></tr>
<tr><td>Clearing Agent</td><td><b>{{ doc.clearing_agent_name or "" }}</b></td></tr>
<tr><td>Containers</td><td><b>{{ doc.containers | length }}</b></td></tr>
</table>
<p><a href="{{ frappe.utils.get_url_to_form(doc.doctype, doc.name) }}">Open the Inspection Booking</a></p>"""


def execute():
	"""Create the alert for a joint inspection newly booked on TANeSW at our ICD, unless it exists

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
			"document_type": "Inspection Booking",
			"event": "New",
			"condition": "doc.send_alerts",
			"subject": "Joint inspection booked: TANSAD {{ doc.tansad_no }} on "
			"{{ frappe.utils.formatdate(doc.booking_date) if doc.booking_date else 'no date' }}",
			"message": DETAILS,
			"recipients": [{"receiver_by_role": TANESW_USER_ROLE}],
		}
	).insert()

import frappe

from icd_tz.patches.create_tanesw_user_role import TANESW_USER_ROLE

NAME = "TANeSW Best Pick Needs Selection"
DETAILS = """<table>
<tr><td>Container</td><td><b>{{ doc.container_no }}</b></td></tr>
<tr><td>Truck</td><td><b>{{ doc.truck or "" }}</b></td></tr>
<tr><td>Driver</td><td><b>{{ doc.driver_name or "" }}</b></td></tr>
<tr><td>MRN</td><td><b>{{ doc.mrn or "" }}</b></td></tr>
<tr><td>Open Orders</td><td><b>{{ (doc.candidate_orders or "").replace("\\n", ", ") }}</b></td></tr>
</table>
<p><a href="{{ frappe.utils.get_url_to_form(doc.doctype, doc.name) }}">Choose the Movement Order</a></p>"""


def execute():
	"""Create the alert for a container that fits several Best Pick orders, unless it exists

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
			"document_type": "Best Pick Match",
			"event": "Value Change",
			"value_changed": "status",
			"condition": 'doc.status == "Needs Selection"',
			"subject": "Choose the Movement Order for container {{ doc.container_no }} on truck {{ doc.truck }}",
			"message": DETAILS,
			"recipients": [{"receiver_by_role": TANESW_USER_ROLE}],
		}
	).insert()

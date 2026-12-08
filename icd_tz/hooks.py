app_name = "icd_tz"
app_title = "Icd Tz"
app_publisher = "elius mgani"
app_description = "Inland Container Department (ICD) customization based on Tanzania"
app_email = "emgani@aakvatech.com"
app_license = "MIT"
required_apps = ["erpnext"]

add_to_apps_screen = [
	{
		"name": "icd_tz",
		"logo": "/assets/icd_tz/images/icd_tz.svg",
		"title": "ICD TZ",
		"route": "/desk/icd",
	}
]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/icd_tz/css/icd_tz.css"
app_include_js = "/assets/icd_tz/js/port_expenses.js"

# include js, css files in header of web template
# web_include_css = "/assets/icd_tz/css/icd_tz.css"
# web_include_js = "/assets/icd_tz/js/icd_tz.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "icd_tz/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
doctype_js = {
	"Sales Order": "icd_tz/api/sales_order.js",
	"Driver": "public/js/driver.js",
	"Vehicle": "public/js/vehicle.js",
	"Contract": "public/js/contract.js",
	"Purchase Invoice": "public/js/purchase_invoice.js",
	"Item": "public/js/item_defaults.js",
	"Item Group": "public/js/item_defaults.js",
}

doctype_list_js = {
	"Custom Field": "patches/custom_field.js",
	"Property Setter": "patches/property_setter.js",
	"Purchase Order": "icd_tz/api/purchase_order_list.js",
	"Sales Order": "icd_tz/api/sales_order_list.js",
}

# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "icd_tz.utils.jinja_methods",
# 	"filters": "icd_tz.utils.jinja_filters"
# }

# Installation
# ------------

before_install = "icd_tz.install.before_install"
after_install = [
	"icd_tz.patches.create_custom_fields.execute",
	"icd_tz.patches.create_property_setters.execute",
	"icd_tz.patches.create_tanesw_user_role.execute",
	"icd_tz.patches.create_tanesw_vessel_allocation_notifications.execute",
	"icd_tz.patches.create_tanesw_container_reallocation_notifications.execute",
]
after_migrate = [
	"icd_tz.patches.create_custom_fields.execute",
	"icd_tz.patches.create_property_setters.execute",
]

# Uninstallation
# ------------

# before_uninstall = "icd_tz.uninstall.before_uninstall"
# after_uninstall = "icd_tz.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "icd_tz.utils.before_app_install"
# after_app_install = "icd_tz.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "icd_tz.utils.before_app_uninstall"
# after_app_uninstall = "icd_tz.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "icd_tz.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# DocType Class
# ---------------
# Override standard doctype classes

# override_doctype_class = {
# 	"ToDo": "custom_app.overrides.CustomToDo"
# }

# Document Events
# ---------------
# Hook on document methods and events

doc_events = {
	"Item": {"validate": "icd_tz.icd_tz.api.item_accounts.validate"},
	"Item Group": {"validate": "icd_tz.icd_tz.api.item_accounts.validate"},
	"Sales Invoice": {
		"before_save": "icd_tz.icd_tz.api.sales_invoice.before_save",
		"on_submit": [
			"icd_tz.icd_tz.api.sales_invoice.on_submit",
			"icd_tz.icd_tz.api.expense_release.on_submit",
		],
		"on_cancel": [
			"icd_tz.icd_tz.api.sales_invoice.on_cancel",
			"icd_tz.icd_tz.api.expense_release.on_cancel",
		],
	},
	"Journal Entry": {
		"before_cancel": "icd_tz.icd_tz.api.expense_release.before_journal_entry_cancel",
		"on_cancel": "icd_tz.icd_tz.api.expense_release.on_journal_entry_cancel",
	},
	"Sales Order": {
		"before_save": "icd_tz.icd_tz.api.sales_order.before_save",
		"before_submit": "icd_tz.icd_tz.api.sales_order.before_submit",
		"on_trash": "icd_tz.icd_tz.api.sales_order.on_trash",
	},
	"Contract": {
		"before_validate": "icd_tz.icd_tz.api.contract.before_validate",
		"validate": "icd_tz.icd_tz.api.contract.validate",
		"before_submit": "icd_tz.icd_tz.api.contract.before_submit",
	},
	"Purchase Order": {
		"before_validate": "icd_tz.icd_tz.api.container_expense.before_validate",
		"validate": "icd_tz.icd_tz.api.container_expense.validate_no_moved_containers",
		"on_submit": "icd_tz.icd_tz.api.purchase_order.on_submit",
		"on_cancel": "icd_tz.icd_tz.api.purchase_order.on_cancel",
	},
	"Purchase Invoice": {
		"before_validate": "icd_tz.icd_tz.api.container_expense.before_validate",
		"validate": "icd_tz.icd_tz.api.container_expense.validate_no_moved_containers",
		"before_submit": "icd_tz.icd_tz.api.purchase_invoice.validate_no_zero_rate",
		"on_submit": "icd_tz.icd_tz.api.purchase_invoice.on_submit",
		"on_cancel": "icd_tz.icd_tz.api.purchase_invoice.on_cancel",
	},
}

website_route_rules = [
	{"from_route": "/port-expenses", "to_route": "port_expenses"},
	{"from_route": "/port-expenses/<path:app_path>", "to_route": "port_expenses"},
]

# Scheduled Tasks
# ---------------

# scheduler_events = {
# 	"all": [
# 		"icd_tz.tasks.all"
# 	],
# 	"daily": [
# 		"icd_tz.tasks.daily"
# 	],
# 	"hourly": [
# 		"icd_tz.tasks.hourly"
# 	],
# 	"weekly": [
# 		"icd_tz.tasks.weekly"
# 	],
# 	"monthly": [
# 		"icd_tz.tasks.monthly"
# 	],
# }
scheduler_events = {
	"hourly": ["icd_tz.icd_tz.doctype.gate_pass.gate_pass.auto_expire_gate_passes"],
	"cron": {
		# run after every two hours
		"0 */2 * * *": [
			"icd_tz.icd_tz.doctype.container.container.daily_update_date_container_stay",
			"icd_tz.icd_tz.doctype.consignee.consignee.create_customer",
		],
		# offset off the hour, so the port expense jobs never collide with the two hourly one
		"20 */6 * * *": [
			"icd_tz.icd_tz.doctype.icd_container.icd_container.update_ship_dc_dates",
		],
		"40 */4 * * *": [
			"icd_tz.icd_tz.doctype.icd_container.icd_container.update_port_storage_days",
		],
		# every hour, 25 past so it never meets the two hourly jobs above
		"25 * * * *": [
			"icd_tz.tanesw.api.container.enqueue_container_tracking",
		],
		# Simple Transfers from other ICDs to ours, 15 past, clear of the container tracking runs
		"15 1-23/2 * * *": [
			"icd_tz.tanesw.inbound.enqueue_inbound_transfer_syncs",
		],
		# offset off the hour, away from the port storage job at 40 */4
		"10 */4 * * *": [
			"icd_tz.tanesw.api.vessel.enqueue_allocation_watches",
		],
		# Transfer Declarations, 50 past every sixth hour, clear of the other TANeSW jobs
		"50 */6 * * *": [
			"icd_tz.tanesw.sync.enqueue_transfer_declaration_syncs",
		],
		# submitted amendments and cancellations, 5 past every second hour, clear of the other TANeSW jobs
		"5 1-23/2 * * *": [
			"icd_tz.tanesw.api.declaration_change.enqueue_change_refreshes",
		],
		# carry-ins held back by a TANeSW outage
		"35 * * * *": [
			"icd_tz.tanesw.api.carry_in.resend_waiting_carry_ins",
		],
		# carry-outs held back by a TANeSW outage
		"45 * * * *": [
			"icd_tz.tanesw.api.carry_out.resend_waiting_carry_outs",
		],
		# Stripping Schedule, 55 past every second hour, clear of the other TANeSW jobs
		"55 */2 * * *": [
			"icd_tz.tanesw.stripping_schedule.enqueue_stripping_schedule_syncs",
		],
		# joint inspections booked on TANeSW for our ICD, 40 past every second hour
		"40 1-23/2 * * *": [
			"icd_tz.tanesw.inspection_booking.enqueue_inspection_booking_syncs",
		],
		# trucks on the road from the port: set their container on the Best Pick Movement Order
		"*/20 * * * *": [
			"icd_tz.tanesw.best_pick.enqueue_best_pick_matches",
		],
		# stripping reports held back by a TANeSW outage
		"5 * * * *": [
			"icd_tz.tanesw.api.stripping_record.resend_waiting_strippings",
		],
		"*/30 * * * *": [
			"icd_tz.icd_tz.api.edi.delivery.retry_failed_deliveries",
		],
		# Manifests of Vessel Allocations TANeSW had no Excel for yet, 30 past every second hour
		"30 */2 * * *": [
			"icd_tz.tanesw.auto_manifest.enqueue_manifest_creations",
		],
		# manifest updates from TANeSW reallocations and transfers still open after an outage or failure
		"50 1-23/2 * * *": [
			"icd_tz.tanesw.manifest_sync.enqueue_manifest_updates",
		],
	},
}

# Testing
# -------

# before_tests = "icd_tz.install.before_tests"

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "icd_tz.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "icd_tz.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["icd_tz.utils.before_request"]
# after_request = ["icd_tz.utils.after_request"]

# Job Events
# ----------
# before_job = ["icd_tz.utils.before_job"]
# after_job = ["icd_tz.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"icd_tz.auth.validate"
# ]

# Shared equipment condition geometry for the EIR print format.
jinja = {
	"methods": ["icd_tz.icd_tz.doctype.container_reception.equipment_scene.equipment_scene_svg"],
}

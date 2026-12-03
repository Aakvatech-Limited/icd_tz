from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate, nowdate

from icd_tz.patches import create_tanesw_inspection_booking_notification
from icd_tz.tanesw import inspection_booking
from icd_tz.tanesw.api.outage import TANeSWUnreachable
from icd_tz.tanesw.inspection_booking import (
	DOCTYPE,
	InspectionBookingSync,
	refresh_yard_bookings,
	set_date_difference,
)
from icd_tz.tests.utils import get_test_company, set_test_icd_setting

OUR_PLACE = "_TICD01"
TANSAD = "TZDL261000001"
OTHER_TANSAD = "TZDL261000002"


class FakeTANeSW:
	"""Stands in for the TANeSW joint inspection booking list, detail and approval history"""

	def __init__(self, container_no: str):
		self.booking_date = "20261210"
		self.container_no = container_no
		self.failing = set()

	def get_booking_list(self, client, date_from, date_to, warehouse_code=None, page=0, size=50):
		self.warehouse_code = warehouse_code
		return {"jntInscBkngList": {"content": [{"tansadNo": TANSAD}, {"tansadNo": OTHER_TANSAD}]}}

	def get_booking_detail(self, client, tansad_no):
		if tansad_no in self.failing:
			frappe.throw("TANeSW returned HTTP 500")

		return {
			"jntInscBkngInfo": {
				"tansadNo": tansad_no,
				"prcsStatCd": "B",
				"bkngRqstDt": self.booking_date,
				"blNo": "_TBL40",
				"godsLoctWrhsCd": OUR_PLACE,
			},
			"tansadInfo": {"coNm": "_Test Consignee", "dcltNm": "_Test Agent", "sltvRsltCd": "R"},
			"blInfo": {"mrn": "_TMRN40", "mblNo": "_TBL40"},
			"cntrInfo": [{"CNTR_NO": self.container_no, "CNTR_SIZE_CD": "22G1"}, {"CNTR_NO": "_TNOTBOOKED"}],
			"jntInscCntrInfo": [{"cntrNo": self.container_no}],
		}

	def get_approval_history(self, client, tansad_no):
		return {"aprvHistList": {"content": [{"orgCd": "TBS", "prcssStatCd": "AP", "rmrk": "Attend"}]}}


class TestInspectionBooking(FrappeTestCase):
	def setUp(self):
		self.company = get_test_company()
		set_test_icd_setting(
			{"enable_tanesw_read_sync": 1, "tanesw_delivery_place_code": OUR_PLACE}, self.company
		)
		self.yard_booking = frappe.get_doc(
			"In Yard Container Booking",
			frappe.db.get_value("In Yard Container Booking", {"company": self.company, "docstatus": 0})
			or frappe.db.get_value("In Yard Container Booking", {"company": self.company}),
		)
		self.container_no = frappe.db.get_value("Container", self.yard_booking.container_id, "container_no")
		frappe.db.delete(DOCTYPE, {"company": self.company})
		self.tanesw = FakeTANeSW(self.container_no)
		for name in ("get_booking_list", "get_booking_detail", "get_approval_history"):
			patcher = patch.object(inspection_booking, name, getattr(self.tanesw, name))
			patcher.start()
			self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.db.rollback()

	def run_sync(self):
		return InspectionBookingSync(self.company).run(nowdate(), str(add_days(nowdate(), 30)))

	def get_booking(self, tansad_no=TANSAD):
		return frappe.get_doc(DOCTYPE, {"company": self.company, "tansad_no": tansad_no})

	def test_bookings_at_our_icd_are_kept_with_their_containers_and_agencies(self):
		self.run_sync()
		self.run_sync()

		booking = self.get_booking()
		self.assertEqual(self.tanesw.warehouse_code, OUR_PLACE)
		self.assertEqual(frappe.db.count(DOCTYPE, {"company": self.company}), 2)
		self.assertEqual(getdate(booking.booking_date), getdate("2026-12-10"))
		self.assertEqual([row.container_no for row in booking.containers], [self.container_no])
		self.assertTrue(booking.containers[0].container_id)
		self.assertEqual(booking.agencies[0].agency_code, "TBS")
		self.assertEqual(
			booking.customs_declaration, frappe.db.get_value("Customs Declaration", {"tansad_no": TANSAD})
		)

	def test_one_failing_booking_does_not_stop_the_others(self):
		self.tanesw.failing = {TANSAD}

		self.run_sync()

		self.assertFalse(frappe.db.exists(DOCTYPE, {"company": self.company, "tansad_no": TANSAD}))
		self.assertTrue(frappe.db.exists(DOCTYPE, {"company": self.company, "tansad_no": OTHER_TANSAD}))

	def test_outage_stops_the_run(self):
		def unreachable(*args, **kwargs):
			raise TANeSWUnreachable("TANeSW did not answer")

		with patch.object(inspection_booking, "get_booking_list", unreachable):
			inspection_booking.run_inspection_booking_sync(self.company)

		self.assertFalse(frappe.db.exists(DOCTYPE, {"company": self.company}))

	def test_yard_booking_is_linked_and_its_date_flagged(self):
		self.run_sync()
		booking = self.get_booking()
		self.assertEqual(booking.pending_yard_bookings, 1)

		self.yard_booking.db_set({"inspection_booking": booking.name, "inspection_date": "2026-12-10"})
		refresh_yard_bookings(booking.name)
		booking.reload()
		self.assertEqual(booking.containers[0].in_yard_container_booking, self.yard_booking.name)
		self.assertEqual(booking.pending_yard_bookings, 0)

		self.tanesw.booking_date = "20261212"
		self.run_sync()
		self.assertEqual(
			frappe.db.get_value(
				"In Yard Container Booking", self.yard_booking.name, "is_tanesw_date_different"
			),
			1,
		)

		self.yard_booking.reload()
		self.yard_booking.inspection_date = "2026-12-12"
		set_date_difference(self.yard_booking)
		self.assertEqual(self.yard_booking.is_tanesw_date_different, 0)

	def test_alert_follows_the_switch(self):
		create_tanesw_inspection_booking_notification.execute()
		set_test_icd_setting({"enable_tanesw_inspection_alerts": 1}, self.company)

		self.run_sync()

		booking = self.get_booking()
		self.assertEqual(booking.send_alerts, 1)
		notification = frappe.get_doc("Notification", create_tanesw_inspection_booking_notification.NAME)
		self.assertEqual(notification.document_type, DOCTYPE)
		self.assertIn(TANSAD, frappe.render_template(notification.subject, {"doc": booking}))

	def test_scheduler_queues_a_sync_per_read_sync_company(self):
		with (
			patch.object(inspection_booking, "get_read_sync_companies", return_value=[self.company]),
			patch.object(frappe, "enqueue") as enqueue,
		):
			inspection_booking.enqueue_inspection_booking_syncs()

		self.assertEqual(enqueue.call_args.kwargs["company"], self.company)

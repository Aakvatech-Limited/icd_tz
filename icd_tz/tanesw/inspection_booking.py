import frappe
from frappe.utils import add_days, getdate, now_datetime, nowdate

from icd_tz.icd_tz.api.utils import DELIVERED_CONTAINER_STATUSES
from icd_tz.tanesw.api.client import TANeSWClient, get_all_rows, get_read_sync_companies
from icd_tz.tanesw.api.inspection import get_approval_history, get_booking_detail, get_booking_list
from icd_tz.tanesw.api.outage import TANeSWPaused, TANeSWUnreachable, log_error
from icd_tz.tanesw.sync import MirrorSync, get_content, get_date

DOCTYPE = "Inspection Booking"
YARD_BOOKING = "In Yard Container Booking"
PAGE_SIZE = 50
# agents book a few days ahead and may move the date; read back as far as recent bookings
LOOKBACK_DAYS = 14
LOOKAHEAD_DAYS = 30


class InspectionBookingSync:
	"""Joint inspections the clearing agents booked on TANeSW for cargo at our ICD, one Inspection Booking per TANSAD"""

	def __init__(self, company: str, client: TANeSWClient | None = None):
		self.company = company
		self.client = client or TANeSWClient(company)
		self.our_code = (self.client.settings.tanesw_delivery_place_code or "").strip().upper()
		self.mirror = MirrorSync(company, self.client)

	def run(self, date_from: str, date_to: str) -> list[str]:
		rows = get_all_rows(
			lambda page: get_booking_list(
				self.client, date_from, date_to, warehouse_code=self.our_code, page=page, size=PAGE_SIZE
			),
			"jntInscBkngList",
			PAGE_SIZE,
		)
		names = []
		for tansad_no in sorted({row.get("tansadNo") for row in rows if row.get("tansadNo")}):
			try:
				names.append(self.sync_booking(tansad_no).name)
			except (TANeSWPaused, TANeSWUnreachable):
				raise
			except frappe.ValidationError:
				# one booking TANeSW cannot answer for must not stop the others
				log_error(
					reference_doctype="Company",
					reference_name=self.company,
					title=f"TANeSW inspection booking sync failed for {tansad_no}",
					message=frappe.get_traceback(),
				)
				frappe.clear_messages()

		return names

	def sync_booking(self, tansad_no: str):
		response = get_booking_detail(self.client, tansad_no) or {}
		booking_info = response.get("jntInscBkngInfo") or {}
		tansad = response.get("tansadInfo") or {}
		declaration = self.mirror.sync_declaration(tansad_no, response)
		doc = self.mirror.get_or_new(DOCTYPE, {"tansad_no": tansad_no})
		doc.update(
			{
				"customs_declaration": declaration.name,
				"booking_date": get_date(
					booking_info.get("bkngMdfyRqstDt") or booking_info.get("bkngRqstDt")
				),
				"status": booking_info.get("prcsStatCd"),
				"approved_on": booking_info.get("bkngAprvDtm") or None,
				"bl_no": booking_info.get("blNo") or tansad.get("blNo"),
				"consignee_name": tansad.get("coNm") or tansad.get("imppnNm"),
				"clearing_agent_name": tansad.get("dcltNm"),
				"warehouse_code": booking_info.get("mdfyGodsLoctWrhsCd")
				or booking_info.get("godsLoctWrhsCd"),
				"inspection_zone": booking_info.get("jntInscZoneAddr"),
			}
		)
		doc.set("containers", self.get_containers(response))
		doc.set("agencies", self.get_agencies(tansad_no))
		set_yard_bookings(doc)
		self.mirror.save(doc)
		update_date_difference(doc)
		return doc

	def get_containers(self, response: dict) -> list[dict]:
		"""The containers booked for inspection; all containers of the TANSAD when TANeSW names none"""

		booked = [row.get("cntrNo") for row in response.get("jntInscCntrInfo") or [] if row.get("cntrNo")]
		sizes = {row.get("CNTR_NO"): row.get("CNTR_SIZE_CD") for row in response.get("cntrInfo") or []}
		numbers = booked or [number for number in sizes if number]
		return [
			{
				"container_no": number,
				"container_size": sizes.get(number),
				"container_id": frappe.db.get_value(
					"Container",
					{
						"company": self.company,
						"container_no": number,
						"status": ("not in", DELIVERED_CONTAINER_STATUSES),
					},
					"name",
					order_by="creation desc",
				),
			}
			for number in numbers
		]

	def get_agencies(self, tansad_no: str) -> list[dict]:
		rows = get_content(get_approval_history(self.client, tansad_no), "aprvHistList") or []
		return [
			{
				"agency_code": row.get("orgCd"),
				"status": row.get("prcssStatCd"),
				"processed_on": row.get("prcssDtm") or None,
				"remarks": row.get("rmrk") or row.get("prcssCn"),
			}
			for row in rows
		]


def set_yard_bookings(doc):
	"""Each container's open In Yard Container Booking made from this Inspection Booking"""

	# a new Inspection Booking has no name yet, so no yard booking can point at it
	bookings = (
		{}
		if not doc.name
		else {
			row.container_no: row
			for row in frappe.get_all(
				YARD_BOOKING,
				filters={"inspection_booking": doc.name, "docstatus": ("!=", 2)},
				fields=["name", "container_no", "inspection_date"],
			)
		}
	)
	for row in doc.containers:
		booking = bookings.get(row.container_no) or {}
		row.in_yard_container_booking = booking.get("name")
		row.yard_inspection_date = booking.get("inspection_date")

	doc.pending_yard_bookings = sum(1 for row in doc.containers if not row.in_yard_container_booking)


def update_date_difference(doc):
	"""Flag yard bookings whose date is not the date now booked on TANeSW; the user decides the date"""

	for row in doc.containers:
		if row.in_yard_container_booking:
			frappe.db.set_value(
				YARD_BOOKING,
				row.in_yard_container_booking,
				"is_tanesw_date_different",
				int(getdate(row.yard_inspection_date) != getdate(doc.booking_date)),
			)


def set_date_difference(yard_booking):
	"""In Yard Container Booking validate: flag a date that is not the one booked on TANeSW"""

	booking_date = frappe.db.get_value(DOCTYPE, yard_booking.inspection_booking, "booking_date")
	yard_booking.is_tanesw_date_different = int(
		bool(booking_date) and getdate(yard_booking.inspection_date) != getdate(booking_date)
	)


def refresh_yard_bookings(name: str):
	"""In Yard Container Booking on_update, on_cancel and after_delete: its Inspection Booking's containers"""

	doc = frappe.get_doc(DOCTYPE, name)
	set_yard_bookings(doc)
	for row in doc.containers:
		row.db_update()
	doc.db_set("pending_yard_bookings", doc.pending_yard_bookings)


def enqueue_inspection_booking_syncs():
	"""Scheduler entry: one long job per company with TANeSW read sync on"""

	for company in get_read_sync_companies():
		frappe.enqueue(
			run_inspection_booking_sync,
			queue="long",
			timeout=1800,
			job_id=f"tanesw_inspection_booking_sync:{company}",
			deduplicate=True,
			company=company,
		)


def run_inspection_booking_sync(company: str):
	sync = InspectionBookingSync(company)
	sync.client.check_read_allowed()
	try:
		sync.run(str(add_days(nowdate(), -LOOKBACK_DAYS)), str(add_days(nowdate(), LOOKAHEAD_DAYS)))
	except (TANeSWPaused, TANeSWUnreachable):
		# the outage pause logged it once; the next run reads the same days again
		return

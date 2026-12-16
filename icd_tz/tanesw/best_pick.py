import re

import frappe
from frappe import _
from frappe.utils import add_days, cint, now_datetime, nowdate

from icd_tz.tanesw.api.client import TANeSWClient, get_all_rows, get_read_sync_companies
from icd_tz.tanesw.api.outage import TANeSWPaused, TANeSWUnreachable, log_error
from icd_tz.tanesw.api.warehouse import get_carry_in_detail, get_carry_in_list
from icd_tz.tanesw.handover_order import is_enabled as handover_orders_enabled
from icd_tz.tanesw.handover_order import make_draft_order
from icd_tz.tanesw.manifest_sync import get_manifest
from icd_tz.tanesw.sync import get_content

DOCTYPE = "Best Pick Match"
ORDER = "Container Movement Order"
WAITING, MATCHED, NEEDS_SELECTION, FAILED = "Waiting", "Matched", "Needs Selection", "Failed"
OPEN_STATUSES = (WAITING, NEEDS_SELECTION, FAILED)
# carry-ins TANeSW expects at our ICD and we have not reported yet: the trucks still on the road
NOT_REPORTED = "N,P"
PAGE_SIZE = 50
LOOKBACK_DAYS = 3
# an open match is checked again this long, then left for the gate
RETRY_DAYS = 7
CONTAINER_INFO = re.compile(r"([A-Z]{4}\d{7})\s*(?:\(([^)]*)\))?")
# Select Container on the Movement Order sets these from the manifest row
ORDER_FIELDS = {
	"container_no": "container_no",
	"m_bl_no": "m_bl_no",
	"size": "container_size",
	"freight_indicator": "freight_indicator",
	"cargo_type": "cargo_type",
}


def normalise(value: str | None) -> str:
	return re.sub(r"[^A-Z0-9]", "", (value or "").upper())


def get_containers(text: str | None) -> list[tuple[str, str | None]]:
	"""'ABCU1234567 (22G1, SEAL1), XYZU7654321 (45G1)' to [(container, seal), ...]"""

	containers = []
	for container_no, inside in CONTAINER_INFO.findall((text or "").upper()):
		parts = [part.strip() for part in (inside or "").split(",")]
		containers.append((container_no, parts[1] if len(parts) > 1 and parts[1] else None))

	return containers


class BestPickMatcher:
	"""Sets the container a truck took at the port on its Best Pick Movement Order, from TANeSW carry-ins

	The carry-in TANeSW expects at our ICD names each truck and its container once the terminal hands the
	container over, hours before the truck reaches our gate. A container is set only on the one open order
	that fits; when several fit, a user chooses.
	"""

	def __init__(self, company: str, client: TANeSWClient | None = None):
		self.company = company
		self.client = client or TANeSWClient(company)
		self.our_code = (self.client.settings.tanesw_delivery_place_code or "").strip().upper()

	def run(self):
		self.read_carry_ins()
		for name in frappe.get_all(
			DOCTYPE,
			filters={
				"company": self.company,
				"status": ("in", OPEN_STATUSES),
				"creation": (">=", add_days(nowdate(), -RETRY_DAYS)),
			},
			pluck="name",
			order_by="creation",
		):
			self.match(frappe.get_doc(DOCTYPE, name))

	def read_carry_ins(self):
		carry_ins = get_all_rows(
			lambda page: get_carry_in_list(
				self.client,
				date_from=str(add_days(nowdate(), -LOOKBACK_DAYS)),
				date_to=nowdate(),
				page=page,
				size=PAGE_SIZE,
				report_status=NOT_REPORTED,
			),
			"wrhsCriList",
			PAGE_SIZE,
		)
		for carry_in in carry_ins:
			if (carry_in.get("wrhsCd") or "").upper() != self.our_code:
				continue
			try:
				self.read_trucks(carry_in)
			except (TANeSWPaused, TANeSWUnreachable):
				raise
			except frappe.ValidationError:
				# one carry-in TANeSW cannot answer for must not stop the others
				log_error(
					reference_doctype="Company",
					reference_name=self.company,
					title=f"TANeSW carry-in read failed for {carry_in.get('criBaseNo')}",
					message=frappe.get_traceback(),
				)
				frappe.clear_messages()

	def read_trucks(self, carry_in: dict):
		detail = (
			get_content(
				get_carry_in_detail(
					self.client, carry_in.get("crn"), self.our_code, carry_in.get("criBaseNo")
				),
				"wrhsCriImp",
			)
			or {}
		)
		for truck in detail.get("wrhsCriVhclList") or []:
			for container_no, seal_no in get_containers(truck.get("cntrInfo")):
				self.keep(carry_in, detail, truck, container_no, seal_no)

	def keep(self, carry_in: dict, detail: dict, truck: dict, container_no: str, seal_no: str | None):
		key = {
			"company": self.company,
			"carry_in_base_no": carry_in.get("criBaseNo"),
			"container_no": container_no,
		}
		if frappe.db.exists(DOCTYPE, key):
			return

		mrn = (detail.get("mrn") or carry_in.get("mrn") or "").upper()
		doc = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				**key,
				"status": WAITING,
				"mrn": mrn,
				"manifest": get_manifest(self.company, mrn),
				"crn": carry_in.get("crn"),
				"truck": normalise(truck.get("vhclNo")),
				"trailer": normalise(truck.get("trlrNo")),
				"driver_name": truck.get("drvrNm"),
				"driver_license": truck.get("drvrLcneNo"),
				"seal_no": seal_no,
			}
		)
		# Best Pick Match is read-only for every role: only this job and Set on Order write it
		doc.insert(ignore_permissions=True)

	def match(self, doc):
		"""Waiting while no order fits; one order: set the container; several: a user chooses"""

		# The Manifest often arrives after the carry-in was read: look it up again
		if not doc.manifest:
			doc.manifest = get_manifest(self.company, doc.mrn)

		existing = frappe.db.get_value(
			ORDER, {"manifest": doc.manifest, "container_no": doc.container_no, "docstatus": 1}
		)
		if existing:
			return save(doc, MATCHED, movement_order=existing, candidate_orders=None, message=None)

		if not doc.manifest:
			return save(doc, WAITING, message=_("No manifest for MRN {0} yet").format(doc.mrn))

		candidates = get_candidates(doc)
		if not candidates and handover_orders_enabled(self.company):
			return self.make_draft_order(doc)

		if not candidates:
			return save(
				doc,
				WAITING,
				message=_("No open Best Pick order for truck {0} on this manifest").format(doc.truck),
			)

		if len(candidates) > 1:
			return save(
				doc,
				NEEDS_SELECTION,
				candidate_orders="\n".join(candidates),
				message=_("{0} open Best Pick orders fit truck {1}: choose one").format(
					len(candidates), doc.truck
				),
			)

		set_container(doc, candidates[0])

	def make_draft_order(self, doc):
		"""No order fits the truck: a draft from the handover, which a clerk completes and submits"""

		row = get_manifest_row(doc.manifest, doc.container_no)
		if not row:
			draft = frappe.db.get_value(
				ORDER, {"manifest": doc.manifest, "container_no": doc.container_no, "docstatus": 0}
			)
			if not draft:
				return save(
					doc,
					FAILED,
					message=_(
						"Container {0} is not on manifest {1}, or it already has a Movement Order"
					).format(doc.container_no, doc.manifest),
				)

		order, message = make_draft_order(doc, row or {})
		return save(doc, WAITING, movement_order=order, candidate_orders=None, message=message)


def get_candidates(doc) -> list[str]:
	"""Submitted Best Pick orders on the manifest for this truck with no container; another driver's order never fits"""

	license_no = normalise(doc.driver_license)
	return [
		order.name
		for order in frappe.get_all(
			ORDER,
			filters={
				"manifest": doc.manifest,
				"best_pick": 1,
				"docstatus": 1,
				"container_no": ("is", "not set"),
			},
			fields=["name", "truck", "driver_license"],
			order_by="creation",
		)
		if normalise(order.truck) == doc.truck
		and not (license_no and order.driver_license and normalise(order.driver_license) != license_no)
	]


def set_container(doc, movement_order: str):
	"""Fill the order as Select Container does, so every check of the Movement Order runs"""

	row = get_manifest_row(doc.manifest, doc.container_no)
	if not row:
		return save(
			doc,
			FAILED,
			message=_("Container {0} is not on manifest {1}, or it already has a Movement Order").format(
				doc.container_no, doc.manifest
			),
		)

	order = frappe.get_doc(ORDER, movement_order)
	order.update({field: row.get(column) for field, column in ORDER_FIELDS.items()})
	try:
		# the job has no user: the order's own checks decide, not the caller's role. They all run
		# before the order is written, so a refused container leaves the order as it was
		order.save(ignore_permissions=True)
	except frappe.ValidationError as error:
		frappe.clear_messages()
		return save(
			doc,
			FAILED,
			candidate_orders=movement_order,
			message=_("Movement Order {0} refused the container: {1}").format(
				movement_order, frappe.utils.strip_html(str(error))[:300]
			),
		)

	save(doc, MATCHED, movement_order=order.name, candidate_orders=None, message=None)


def get_manifest_row(manifest: str, container_no: str) -> dict | None:
	from icd_tz.icd_tz.doctype.container_movement_order.container_movement_order import get_manifest_details

	return next((row for row in get_manifest_details(manifest) if row.container_no == container_no), None)


def save(doc, status: str, **values):
	doc.update({"status": status, "last_checked": now_datetime(), **values})
	# Best Pick Match is read-only for every role: only the job and Set on Order write it
	doc.save(ignore_permissions=True)


def enqueue_best_pick_matches():
	"""Scheduler entry: one job per company with the carry-in link switched on"""

	for company in get_read_sync_companies():
		if not cint(frappe.db.get_value("ICD Setting", {"company": company}, "enable_tanesw_icd_link")):
			continue

		frappe.enqueue(
			run_best_pick_match,
			queue="long",
			timeout=1500,
			job_id=f"tanesw_best_pick_match:{company}",
			deduplicate=True,
			company=company,
		)


def run_best_pick_match(company: str):
	matcher = BestPickMatcher(company)
	matcher.client.check_read_allowed()
	try:
		matcher.run()
	except (TANeSWPaused, TANeSWUnreachable):
		# the outage pause logged it once; the next run reads the same carry-ins again
		return


@frappe.whitelist(methods=["POST"])
def set_on_order(name: str, movement_order: str):
	"""A user chooses the order when several fit the truck"""

	doc = frappe.get_doc(DOCTYPE, name)
	client = TANeSWClient(doc.company)
	client.check_user_access()
	frappe.has_permission(ORDER, "write", movement_order, throw=True)
	if doc.status == MATCHED or movement_order not in (doc.candidate_orders or "").split("\n"):
		frappe.throw(
			_("Movement Order {0} is not one of the open orders for this container").format(movement_order),
			title=_("Not a Candidate"),
		)

	set_container(doc, movement_order)
	if doc.status != MATCHED:
		frappe.throw(doc.message, title=_("Not Set"))

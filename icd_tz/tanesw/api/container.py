import frappe
from frappe import _
from frappe.utils import add_days, cint, date_diff, get_datetime, getdate, now_datetime, nowdate

from icd_tz.icd_tz.api.port_expenses import get_cargo_type, get_charge_of_day, get_port_storage_bands
from icd_tz.icd_tz.api.tanesw import get_rows
from icd_tz.icd_tz.doctype.icd_container.icd_container import get_port_storage_setting
from icd_tz.tanesw.api.client import TANeSWClient, get_read_sync_companies
from icd_tz.tanesw.api.declaration_change import is_removed_by_our_change
from icd_tz.tanesw.api.manifest import (
	get_bills_for_delivery_place,
	get_container_history,
	get_crn_history,
	search_crn,
)
from icd_tz.tanesw.api.outage import Outage, TANeSWPaused, TANeSWUnreachable, log_error
from icd_tz.tanesw.manifest_sync import ROW_TABLES, get_manifest

DOCTYPE = "TANeSW Container"
DISCHARGED, DECLARED, GATE_OUT, CARRY_IN = "B21", "F03", "C61", "C03"
EXIT_CODES = ("C53", "C60", "C61", "C62")
SIMPLE_TRANSFER_EVENT = "Simple Transfer Declaration Approved"
# the TANeSW status of an approved declaration
TRANSFER_APPROVED = "D06"


def get_event_name(event: dict) -> str:
	return str(event.get("cagTrkngPrcssCdNm") or "")


def get_event_time(event: dict | None):
	return get_datetime(event["prcssDt"]) if event and event.get("prcssDt") else None


def is_exit_event(event: dict) -> bool:
	"""The box physically leaving a yard: a carry-out report being submitted or approved is only paperwork"""

	name = get_event_name(event)
	if str(event.get("cagTrkngPrcssCd") or "").strip() in EXIT_CODES or "Gate Out" in name:
		return True

	return "Carry Out" in name and "Approv" not in name and "Submit" not in name


def get_milestones(history: list[dict], our_code: str) -> dict:
	"""Milestone dates and status of a container from its TANeSW events

	A carry-in at another ICD before ours means the container was diverted. After ours, a Simple Transfer
	or an exit at our ICD means it left us.
	"""

	events = sorted(history, key=lambda event: event.get("prcssDt") or "")
	first, elsewhere, left, transfer = {}, None, None, None
	for event in events:
		code = event.get("cagTrkngPrcssCd")
		at_our_icd = str(event.get("wrhsCd") or "").strip().upper() == our_code
		received = CARRY_IN in first
		if received and SIMPLE_TRANSFER_EVENT in get_event_name(event):
			transfer = transfer or event
		elif at_our_icd and received and is_exit_event(event):
			left = left or event
		elif code == CARRY_IN and not at_our_icd:
			elsewhere = elsewhere or event
		elif not (at_our_icd and is_exit_event(event)):
			first.setdefault(code, event)

	received_on = get_event_time(first.get(CARRY_IN))
	left = left or transfer
	destination = get_transfer_destination(events, transfer, our_code)
	latest = events[-1] if events else {}
	return {
		"status": get_status(first, elsewhere, left),
		"discharged_on": get_event_time(first.get(DISCHARGED)),
		"declared_on": get_event_time(first.get(DECLARED)),
		"gate_out_on": get_event_time(first.get(GATE_OUT)),
		"received_on": received_on,
		"left_icd_on": get_event_time(left),
		"left_icd_event": get_event_name(left)[:140] if left else None,
		"diverted_to": None if received_on or not elsewhere else elsewhere.get("wrhsCd"),
		"diverted_on": None if received_on else get_event_time(elsewhere),
		"last_event": get_event_name(latest)[:140] or None,
		"last_event_code": latest.get("cagTrkngPrcssCd"),
		"last_event_on": get_event_time(latest),
		"tracking_complete": 1
		if is_tracking_complete(received_on, elsewhere, left, transfer, destination)
		else 0,
		"transfer": transfer,
		"transfer_destination": destination,
	}


def is_tracking_complete(
	received_on, elsewhere: dict | None, left: dict | None, transfer, destination
) -> bool:
	"""Done once the container left us or another ICD took it in

	After a Simple Transfer it stays open until the destination ICD carries it in, so the Container
	Transfer gets its destination.
	"""

	if transfer:
		return bool(destination)

	return bool(left or (elsewhere and not received_on))


def get_status(first: dict, elsewhere: dict | None, left: dict | None) -> str:
	if left:
		return "Left ICD"

	if CARRY_IN in first:
		return "Received at ICD"

	if elsewhere:
		return "Diverted"

	if GATE_OUT in first:
		return "In Transit"

	return "At Terminal" if DISCHARGED in first else "Not Discharged"


def get_transfer_destination(events: list[dict], transfer: dict | None, our_code: str) -> dict | None:
	"""The first carry-in at another ICD after the Simple Transfer"""

	if not transfer:
		return None

	return next(
		(
			event
			for event in events
			if event.get("cagTrkngPrcssCd") == CARRY_IN
			and str(event.get("wrhsCd") or "").strip().upper() not in ("", our_code)
			and (event.get("prcssDt") or "") > (transfer.get("prcssDt") or "")
		),
		None,
	)


def is_reference_of_bill(reference: str, crn: str) -> bool:
	"""The B/L's own cargo reference, or that of one of its house B/Ls: the B/L's followed by digits"""

	return reference == crn or (reference.startswith(crn) and reference[len(crn) :].isdigit())


class ContainerTracker:
	"""Follows the containers of one company on TANeSW, from discharge until they leave our ICD

	Vessels come from the Vessel Allocations that arrived within the tracking days of the ICD Setting. A
	container's history is read again only when its TANeSW event code changes.
	"""

	def __init__(self, company: str):
		self.company = company
		self.client = TANeSWClient(company)
		self.settings = self.client.settings
		self.delivery_place_code = (self.settings.tanesw_delivery_place_code or "").strip().upper()
		self.now = now_datetime()

	def run(self):
		if not self.delivery_place_code:
			frappe.throw(
				_("Set the TANeSW Delivery Place Code on the ICD Setting of {0}").format(
					frappe.bold(self.company)
				),
				title=_("Delivery Place Code Not Set"),
			)

		for allocation in self.get_vessel_allocations():
			try:
				self.track_vessel(allocation)
			except (TANeSWPaused, TANeSWUnreachable):
				raise
			except frappe.ValidationError:
				# one vessel TANeSW cannot answer for must not stop the others
				log_error(
					reference_doctype="Vessel Allocation",
					reference_name=allocation.name,
					title=f"TANeSW container tracking failed for MRN {allocation.mrn}",
					message=frappe.get_traceback(),
				)
				frappe.clear_messages()

		self.update_port_storage()

	def get_vessel_allocations(self) -> list:
		return get_tracked_vessel_allocations(self.company, self.settings.tanesw_container_tracking_days)

	def track_vessel(self, allocation):
		is_first_run = not frappe.db.exists(DOCTYPE, {"vessel_allocation": allocation.name})
		seen = set()
		bills = get_bills_for_delivery_place(self.client, allocation.mrn, self.delivery_place_code)
		for bill in bills:
			if not bill.get("mblNo") or not cint(bill.get("cntrCnt")):
				continue

			for crn, item in self.get_bill_containers(bill):
				seen.add(self.track_container(allocation, bill, crn, item, is_first_run))

		self.record_removals(allocation, seen)

	def get_bill_containers(self, bill: dict) -> list[tuple[str, dict]]:
		"""The cargo reference and container of each container of one of our B/Ls, each container once

		The B/L search lists the containers under the B/L's cargo reference, or, for a consolidated B/L,
		under the reference of each house B/L. When it lists none for a reference, they are read from the
		detail of that reference. The search lists none when a manifest of another country has a B/L of the
		same number, and none for the house B/Ls of a consolidated container. A container under several house
		B/Ls is followed once, under the first of them.
		"""

		crn = bill.get("crn")
		listed = {}
		for row in get_rows(search_crn(self.client, bl_no=bill["mblNo"]).get("trkngDtl")):
			reference = row.get("crn")
			if reference and (not crn or is_reference_of_bill(reference, crn)):
				listed.setdefault(reference, []).extend(row.get("blCntrLst") or [])

		if crn and not listed:
			listed[crn] = []

		containers, numbers = [], set()
		for reference in sorted(listed):
			items = listed[reference] or (self.get_reference_containers(reference) if crn else [])
			for item in items:
				number = str(item.get("cntrNo") or "").strip().upper()
				if number and number in numbers:
					continue

				numbers.add(number)
				containers.append((reference, item))

		return containers

	def get_reference_containers(self, reference: str) -> list[dict]:
		detail = (get_crn_history(self.client, reference) or {}).get("trkngDtl") or {}
		return (detail.get("content") or {}).get("blCntrLst") or []

	def track_container(self, allocation, bill: dict, crn: str, item: dict, is_first_run: bool) -> str:
		"""Returns the container number. A container new on a vessel seen before, or back on our B/Ls, is added"""

		container_no = str(item.get("cntrNo") or "").strip().upper()
		if not container_no:
			return container_no

		container = self.get_container(allocation.mrn, container_no)
		# a document built from a dict has no __islocal, so is_new() is false for it
		is_new = not container.name
		is_added = (
			is_new and not is_first_run and not self.is_on_manifest(allocation.mrn, container_no)
		) or cint(container.is_reallocated)
		event_code = item.get("cagTrkngPrcssCd")
		if not (is_new or is_added) and (
			container.tracking_complete or (event_code and event_code == container.last_event_code)
		):
			return container_no

		container.update(
			{
				"crn": crn,
				"bl_no": bill.get("mblNo"),
				"hbl_no": bill.get("hblNo") if bill.get("hblNo") != "SIMPLE" else None,
				"vessel_allocation": allocation.name,
				"vessel_name": allocation.vessel_name,
				"voyage_number": allocation.voyage_number,
				"arrival_date": allocation.arrival_date,
				"container_size": item.get("cntrSizeCd") or container.container_size,
				"seal_no": item.get("sealNo1") or container.seal_no,
				"is_reallocated": 0,
			}
		)
		self.update_history(container)
		if is_added:
			self.record_change(container, "Added")

		return container_no

	def is_on_manifest(self, mrn: str, container_no: str) -> bool:
		"""On the vessel's Manifest already: a container the tracker had not found before, not one TANeSW added"""

		manifest = get_manifest(self.company, mrn)
		return bool(manifest) and any(
			frappe.db.exists(
				table, {"parenttype": "Manifest", "parent": manifest, "container_no": container_no}
			)
			for table in ROW_TABLES
		)

	def record_removals(self, allocation, seen: set):
		"""Containers TANeSW took off our B/Ls before we received them, followed until another ICD takes them in"""

		names = frappe.get_all(
			DOCTYPE,
			filters={
				"vessel_allocation": allocation.name,
				"container_no": ("not in", list(seen) or [""]),
				"received_on": ("is", "not set"),
				"tracking_complete": 0,
			},
			pluck="name",
		)
		for name in names:
			container = frappe.get_doc(DOCTYPE, name)
			if not container.is_reallocated:
				container.is_reallocated = 1
				# our own approved amendment or cancellation took it off: no reallocation, no alert
				if not is_removed_by_our_change(self.company, container.mrn, container.container_no):
					self.record_change(container, "Removed")

			self.update_history(container)

	def update_history(self, container):
		previous_status = container.status
		milestones = get_milestones(
			self.get_history(container.crn, container.container_no), self.delivery_place_code
		)
		transfer, destination = milestones.pop("transfer"), milestones.pop("transfer_destination")
		container.update({"last_synced": self.now, **milestones})
		self.save(container)
		if transfer:
			self.record_transfer(container, transfer, destination)

		if container.status == "Diverted" and previous_status != "Diverted":
			self.record_change(
				container, "Diverted", new_place_code=container.diverted_to, moved_on=container.diverted_on
			)

	def record_change(self, container, change_type: str, **values):
		"""One Container Reallocation per change: its Notifications alert on each new record"""

		reallocation = frappe.get_doc(
			{
				"doctype": "Container Reallocation",
				"company": self.company,
				"container_no": container.container_no,
				"change_type": change_type,
				"detected_on": self.now,
				"mrn": container.mrn,
				"crn": container.crn,
				"bl_no": container.bl_no,
				"vessel_name": container.vessel_name,
				"last_synced": self.now,
				**values,
			}
		)
		self.save(reallocation)

	def get_container(self, mrn: str, container_no: str):
		name = frappe.db.get_value(
			DOCTYPE, {"company": self.company, "mrn": mrn, "container_no": container_no}
		)
		if name:
			return frappe.get_doc(DOCTYPE, name)

		return frappe.get_doc(
			{"doctype": DOCTYPE, "company": self.company, "mrn": mrn, "container_no": container_no}
		)

	def get_history(self, crn: str, container_no: str) -> list[dict]:
		response = get_container_history(self.client, crn, container_no)
		for record in get_rows(response.get("trkngCntrDtl")):
			if str(record.get("cntrNo") or "").strip().upper() == container_no:
				return record.get("cntrPrcssLst") or []

		return []

	def record_transfer(self, container, transfer: dict, destination: dict | None):
		"""A container sent from our ICD to another one by Simple Transfer, as a row of its declaration"""

		declaration_no = transfer.get("dclrNo")
		name = frappe.db.get_value(
			"Container Transfer", {"company": self.company, "declaration_no": declaration_no}
		)
		doc = (
			frappe.get_doc("Container Transfer", name)
			if name
			else frappe.get_doc(
				{
					"doctype": "Container Transfer",
					"company": self.company,
					"declaration_no": declaration_no,
					"direction": "Outbound",
					"status": TRANSFER_APPROVED,
					"crn": container.crn,
					"mrn": container.mrn,
					"bl_no": container.bl_no,
					"from_warehouse_code": self.delivery_place_code,
				}
			)
		)
		row = next((row for row in doc.containers if row.container_no == container.container_no), None)
		row = row or doc.append("containers", {"container_no": container.container_no})
		row.update(
			{
				"container_size": row.container_size or container.container_size,
				"seal_no": row.seal_no or container.seal_no,
				"status": "Received at Destination" if destination else "Approved",
				"transferred_on": get_event_time(transfer),
			}
		)
		if destination:
			doc.to_warehouse_code = destination.get("wrhsCd")
		doc.last_synced = self.now
		self.save(doc)

	def update_port_storage(self):
		"""Port days of every discharged container still at the port, or received but not counted yet

		A diverted container went to another ICD, so its port days are not ours to count.
		"""

		settings_doc = get_port_storage_setting(self.company)
		if not settings_doc:
			return

		containers = frappe.get_all(
			DOCTYPE,
			filters={"company": self.company, "discharged_on": ("is", "set"), "status": ("!=", "Diverted")},
			or_filters={"received_on": ("is", "not set"), "port_days": 0},
			fields=["name", "bl_no", "discharged_on", "received_on"],
		)
		cargo_types = get_cargo_types(self.company, {container.bl_no for container in containers})
		for container in containers:
			cargo_type = cargo_types.get(container.bl_no) or "Local"
			values = get_port_storage(container, get_port_storage_bands(settings_doc, cargo_type))
			frappe.db.set_value(DOCTYPE, container.name, {"cargo_type": cargo_type, **values})

	def save(self, doc):
		# the mirror DocTypes are read-only for every role: only the tracker writes them
		doc.flags.ignore_permissions = True
		doc.save()


def get_cargo_types(company: str, bill_numbers: set) -> dict:
	"""Master B/L number to Local or Transit, from the ICD Master BL cargo classification"""

	rows = frappe.get_all(
		"ICD Master BL",
		filters={"company": company, "m_bl_no": ("in", list(bill_numbers) or [""])},
		fields=["m_bl_no", "cargo_classification"],
	)
	return {row.m_bl_no: get_cargo_type(row.cargo_classification) for row in rows}


def get_tracked_vessel_allocations(company: str, tracking_days: int | None = None) -> list:
	"""Vessel Allocations that arrived within the tracking days of the ICD Setting"""

	if tracking_days is None:
		tracking_days = frappe.db.get_value(
			"ICD Setting", {"company": company}, "tanesw_container_tracking_days"
		)

	days = cint(tracking_days) or 45
	return frappe.get_all(
		"Vessel Allocation",
		filters={"company": company, "arrival_date": (">=", add_days(nowdate(), -days))},
		fields=["name", "mrn", "vessel_name", "voyage_number", "arrival_date"],
	)


def get_port_storage(container, bands: dict) -> dict:
	"""Days at the port from the discharge day (day one) until received at our ICD, or until today"""

	start = getdate(container.discharged_on)
	end = getdate(container.received_on) if container.received_on else getdate(nowdate())
	free_band = bands.get("Free") or {}
	free_days = cint(free_band.get("to"))
	port_days = date_diff(end, start) + 1
	return {
		"port_days": port_days,
		"free_days": free_days,
		"free_days_left": 0 if container.received_on else max(free_days - port_days, 0),
		"port_storage_charge": get_charge_of_day(end, start, bands),
	}


def enqueue_container_tracking():
	"""Scheduler entry: one long job per company with read sync on, a TANeSW login and no pause"""

	for company in get_read_sync_companies():
		enqueue_company_tracking(company)


def enqueue_company_tracking(company: str):
	frappe.enqueue(
		run_container_tracking,
		queue="long",
		timeout=3000,
		job_id=f"tanesw_container_tracking:{company}",
		deduplicate=True,
		company=company,
	)


def run_container_tracking(company: str):
	ContainerTracker(company).run()


def enqueue_vessel_tracking(company: str, mrn: str):
	"""Read one vessel from TANeSW now, so its moved containers are marked before port charges are ordered"""

	if company not in get_read_sync_companies():
		return

	allocation = frappe.db.get_value(
		"Vessel Allocation", {"company": company, "mrn": mrn}, ["name", "mrn"], as_dict=True
	)
	if not allocation:
		return

	frappe.enqueue(
		run_vessel_tracking,
		queue="long",
		job_id=f"tanesw_vessel_tracking:{company}:{mrn}",
		deduplicate=True,
		company=company,
		allocation=allocation.name,
	)


def run_vessel_tracking(company: str, allocation: str):
	tracker = ContainerTracker(company)
	tracker.track_vessel(frappe.db.get_value("Vessel Allocation", allocation, ["name", "mrn"], as_dict=True))


@frappe.whitelist(methods=["POST"])
def run_now(company: str):
	"""Queue the container tracking of one company now, without waiting for the scheduler"""

	client = TANeSWClient(company)
	client.check_user_access()
	client.check_read_allowed()
	enqueue_company_tracking(company)

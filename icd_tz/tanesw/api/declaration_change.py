import json

import frappe
from frappe import _
from frappe.utils import now_datetime

from icd_tz.tanesw.api.client import DECLARATION, TANeSWClient, get_read_sync_companies
from icd_tz.tanesw.api.outage import TANeSWPaused, TANeSWUnreachable
from icd_tz.tanesw.api.transfer import (
	delete_amendment,
	delete_cancellation,
	get_amendment,
	get_amendment_start,
	get_cancellation,
	get_cancellation_start,
	save_amendment,
	save_cancellation,
	submit_amendment,
	submit_cancellation,
)
from icd_tz.tanesw.api.transfer_declaration import VEHICLE_KEYS
from icd_tz.tanesw.doctype.transfer_declaration.transfer_declaration import EDITABLE_STATUSES
from icd_tz.tanesw.sync import MirrorSync, get_content

DOCTYPE = "Transfer Declaration Change"
AMENDMENT, CANCELLATION = "Amendment", "Cancellation"
APPROVED = "D06"
# submitted, waiting for customs: the status read-back follows these
SUBMITTED_STATUSES = ("A04", "D01")
# the TANeSW row change codes of an amendment: original, added, changed, deleted
ORIGINAL, ADDED, CHANGED, DELETED = "O", "A", "C", "D"
# the general amendment type and the ICD transfer amendment class of TANeSW
AMENDMENT_TYPE, AMENDMENT_CLASS = "ZZ", "CDA"
CONTAINER_FIELDS = {
	"container_no": "cntrNo",
	"container_size": "cntrSizeCd",
	"container_type": "cntrTpCd",
	"seal_no": "sealNo",
	"cargo_type": "cargTpCd",
}


def make_change(declaration_name: str, change_type: str) -> str:
	"""A new amendment or cancellation of an approved declaration, loaded with its TANeSW containers and vehicles"""

	declaration = frappe.get_doc("Transfer Declaration", declaration_name)
	if declaration.status != APPROVED:
		frappe.throw(
			_("Only an approved declaration can be amended or cancelled; {0} is in status {1}").format(
				frappe.bold(declaration.declaration_no), frappe.bold(declaration.status)
			),
			title=_("Not Approved"),
		)

	open_change = next(
		(
			row.name
			for row in frappe.get_all(
				DOCTYPE, filters={"transfer_declaration": declaration.name}, fields=["name", "status"]
			)
			if (row.status or "") in EDITABLE_STATUSES + SUBMITTED_STATUSES
		),
		None,
	)
	if open_change:
		frappe.throw(
			_("Declaration {0} already has an open change: {1}").format(
				frappe.bold(declaration.declaration_no), frappe.utils.get_link_to_form(DOCTYPE, open_change)
			),
			title=_("Open Change"),
		)

	client = TANeSWClient(declaration.company)
	start = get_change_start(client, change_type, declaration.declaration_no)
	change = frappe.get_doc(
		{
			"doctype": DOCTYPE,
			"transfer_declaration": declaration.name,
			"change_type": change_type,
			"reason": "",
			"tanesw_declaration": frappe.as_json(start),
			"containers": [get_container(row) for row in start.get("trsfIcdCntrRList") or []],
			"vehicles": [get_vehicle(row) for row in start.get("trsfIcdVhclRList") or []],
		}
	)
	# the user writes the reason on the form; TANeSW is sent nothing until they do
	change.flags.ignore_mandatory = True
	change.insert()
	return change.name


def get_change_start(client: TANeSWClient, change_type: str, declaration_no: str) -> dict:
	if change_type == AMENDMENT:
		return get_content(get_amendment_start(client, declaration_no), "trsfIcdAmdInit") or {}

	return get_content(get_cancellation_start(client, declaration_no), "trsfIcdCnclDcla") or {}


def get_container(row: dict) -> dict:
	return {
		**{field: row.get(key) for field, key in CONTAINER_FIELDS.items()},
		"tanesw_row": frappe.as_json(row),
	}


def get_vehicle(row: dict) -> dict:
	return {**{field: row.get(key) for field, key in VEHICLE_KEYS.items()}, "tanesw_row": frappe.as_json(row)}


class ChangeSender:
	"""One amendment or cancellation of a Transfer Declaration, filed by our ICD on TANeSW"""

	def __init__(self, name: str):
		self.doc = frappe.get_doc(DOCTYPE, name)
		self.client = TANeSWClient(self.doc.company)
		self.start = json.loads(self.doc.tanesw_declaration or "{}")

	@property
	def is_amendment(self) -> bool:
		return self.doc.change_type == AMENDMENT

	def check_access(self):
		"""After check_user_access, which each whitelisted method calls itself"""

		self.doc.check_permission("write")
		if not self.doc.is_editable:
			frappe.throw(
				_("{0} {1} in status {2} can no longer be changed").format(
					_(self.doc.change_type), frappe.bold(self.doc.change_no), frappe.bold(self.doc.status)
				),
				title=_("Not Editable"),
			)

	def save_to_tanesw(self):
		self.validate_reason()
		self.client.check_write_allowed(DECLARATION)
		result = (
			save_amendment(self.client, self.get_amendment_payload())
			if self.is_amendment
			else save_cancellation(self.client, self.get_cancellation_payload())
		)
		self.keep_result(result)

	def submit_to_tanesw(self):
		self.validate_reason()
		if not self.doc.change_no:
			frappe.throw(
				_("Save the {0} to TANeSW first").format(_(self.doc.change_type)), title=_("Not Saved")
			)

		self.client.check_write_allowed(DECLARATION)
		result = (
			submit_amendment(self.client, self.get_amendment_payload())
			if self.is_amendment
			else submit_cancellation(self.client, self.get_cancellation_payload())
		)
		self.keep_result(result)
		try:
			self.refresh_from_tanesw()
		except Exception:
			# TANeSW accepted it: keep the change number, the scheduled read-back follows it later
			frappe.log_error(
				reference_doctype=DOCTYPE,
				reference_name=self.doc.name,
				title=f"TANeSW read-back failed for {self.doc.change_type} {self.doc.change_no}",
				message=frappe.get_traceback(),
			)
			frappe.clear_messages()

	def delete_on_tanesw(self):
		if self.doc.change_no:
			self.client.check_write_allowed(DECLARATION)
			if self.is_amendment:
				delete_amendment(self.client, self.get_amendment_header())
			else:
				delete_cancellation(self.client, self.doc.change_no)

		self.doc.delete()

	def refresh_from_tanesw(self):
		"""The status customs gave the change; an approved one reads its declaration back from TANeSW"""

		detail = self.get_tanesw_change()
		header = detail.get("cgmeDclrAmdMDto") or detail
		self.doc.flags.from_tanesw = True
		self.doc.update(
			{"status": header.get("prcssStatCd") or self.doc.status, "last_synced": now_datetime()}
		)
		# the scheduler runs this with no user: the status comes from TANeSW, not from the caller
		self.doc.save(ignore_permissions=True)
		if self.doc.status == APPROVED:
			MirrorSync(self.doc.company, self.client).sync_transfer_declaration(self.doc.declaration_no)

	def get_tanesw_change(self) -> dict:
		if self.is_amendment:
			return get_content(get_amendment(self.client, self.doc.change_no), "trsfIcdAmdDcla") or {}

		return get_content(get_cancellation(self.client, self.doc.change_no), "trsfIcdCnclDcla") or {}

	def keep_result(self, result: dict):
		header = result.get("cgmeDclrAmdMDto") or result
		number = header.get("amdDclrNo") if self.is_amendment else header.get("cnclDclrNo")
		self.doc.flags.from_tanesw = True
		self.doc.change_no = number or self.doc.change_no
		self.doc.status = header.get("prcssStatCd") or self.doc.status
		self.doc.save()

	def validate_reason(self):
		if not (self.doc.reason or "").strip():
			frappe.throw(
				_("The {0} needs a reason for TANeSW").format(_(self.doc.change_type)),
				title=_("Missing Reason"),
			)

	def get_amendment_header(self) -> dict:
		header = self.start.get("cgmeDclrAmdMDto") or {}
		return {
			**header,
			"reffDclrNo": self.doc.declaration_no,
			"mrn": self.doc.mrn,
			"isBulk": self.start.get("isBulk"),
			"amdDclrNo": self.doc.change_no or header.get("amdDclrNo"),
			"prcssStatCd": self.doc.status or "",
			"amdRsn": self.doc.reason,
		}

	def get_amendment_payload(self) -> dict:
		"""The body the portal sends: the rows before, the rows after, each after-row with its change code"""

		header = self.get_amendment_header()
		before_containers = [json.loads(row.tanesw_row or "{}") for row in self.doc.containers]
		containers = [
			{**json.loads(row.tanesw_row or "{}"), "dtlAmdTpCd": DELETED if row.is_removed else ORIGINAL}
			for row in self.doc.containers
		]
		before_vehicles = [json.loads(row.tanesw_row) for row in self.doc.vehicles if row.tanesw_row]
		vehicles = [get_vehicle_row(row) for row in self.doc.vehicles]
		return {
			**header,
			"cgmeDclrAmdMDto": {
				**header,
				"dclrAmdItmRList": header.get("dclrAmdItmRList") or [],
				"amdTpCd": AMENDMENT_TYPE,
				"cagDclrTpCd": AMENDMENT_CLASS,
				"dclrAmdItmVhclRList": vehicles,
				"orgDclrAmdItmVhclRList": vehicles,
				"dclrAmdItmCntrRList": containers,
				"orgDclrAmdItmCntrRList": containers,
			},
			"bfVhclRList": before_vehicles,
			"afVhclRList": vehicles,
			"bfCntrRList": before_containers,
			"afCntrRList": containers,
		}

	def get_cancellation_payload(self) -> dict:
		return {
			"reffDclrNo": self.doc.declaration_no,
			"mrn": self.doc.mrn,
			"crn": self.start.get("crn"),
			"isBulk": self.start.get("isBulk"),
			"cstmOfceCd": self.start.get("cstmOfceCd"),
			"cnclDclrNo": self.doc.change_no or "",
			"prcssStatCd": self.doc.status or "",
			"cnclCn": self.doc.reason,
		}


def get_vehicle_row(row) -> dict:
	"""A vehicle in TANeSW keys with its change code: new rows are added, edited rows changed"""

	values = {key: row.get(field) or "" for field, key in VEHICLE_KEYS.items()}
	if not row.tanesw_row:
		return {**values, "dtlAmdTpCd": ADDED}

	original = json.loads(row.tanesw_row)
	if row.is_removed:
		return {**original, "dtlAmdTpCd": DELETED}

	is_changed = any((original.get(key) or "") != value for key, value in values.items())
	return {**original, **values, "dtlAmdTpCd": CHANGED if is_changed else ORIGINAL}


def is_removed_by_our_change(company: str, mrn: str, container_no: str) -> bool:
	"""Our own approved cancellation, or an approved amendment that removed the container, took it off our ICD"""

	return bool(
		frappe.get_all(
			DOCTYPE,
			filters=[
				[DOCTYPE, "company", "=", company],
				[DOCTYPE, "mrn", "=", mrn],
				[DOCTYPE, "status", "=", APPROVED],
				["Transfer Declaration Change Detail", "container_no", "=", container_no],
			],
			or_filters=[
				[DOCTYPE, "change_type", "=", CANCELLATION],
				["Transfer Declaration Change Detail", "is_removed", "=", 1],
			],
			limit=1,
			pluck="name",
		)
	)


def enqueue_change_refreshes():
	"""Scheduler entry: the status of each submitted amendment and cancellation, one long job per company"""

	for company in get_read_sync_companies():
		frappe.enqueue(
			refresh_submitted_changes,
			queue="long",
			timeout=1800,
			job_id=f"tanesw_declaration_change_refresh:{company}",
			deduplicate=True,
			company=company,
		)


def refresh_submitted_changes(company: str):
	for name in frappe.get_all(
		DOCTYPE, filters={"company": company, "status": ("in", SUBMITTED_STATUSES)}, pluck="name"
	):
		try:
			ChangeSender(name).refresh_from_tanesw()
		except (TANeSWPaused, TANeSWUnreachable):
			# the outage pause logged it once; the next run reads them again
			return
		except frappe.ValidationError:
			# one change TANeSW cannot answer for must not stop the others
			frappe.log_error(
				reference_doctype=DOCTYPE,
				reference_name=name,
				title=f"TANeSW status read-back failed for {name}",
				message=frappe.get_traceback(),
			)
			frappe.clear_messages()


@frappe.whitelist(methods=["POST"])
def start_change(declaration: str, change_type: str) -> str:
	"""Start an amendment or cancellation of an approved Transfer Declaration"""

	if change_type not in (AMENDMENT, CANCELLATION):
		frappe.throw(_("Unknown change type {0}").format(change_type))

	client = TANeSWClient(frappe.db.get_value("Transfer Declaration", declaration, "company"))
	client.check_user_access()
	frappe.has_permission("Transfer Declaration", "read", declaration, throw=True)
	return make_change(declaration, change_type)


@frappe.whitelist(methods=["POST"])
def save_to_tanesw(name: str):
	change = ChangeSender(name)
	change.client.check_user_access()
	change.check_access()
	change.save_to_tanesw()


@frappe.whitelist(methods=["POST"])
def submit_to_tanesw(name: str):
	change = ChangeSender(name)
	change.client.check_user_access()
	change.check_access()
	change.submit_to_tanesw()


@frappe.whitelist(methods=["POST"])
def delete_on_tanesw(name: str):
	change = ChangeSender(name)
	change.client.check_user_access()
	change.check_access()
	change.doc.check_permission("delete")
	change.delete_on_tanesw()


@frappe.whitelist(methods=["POST"])
def refresh_from_tanesw(name: str):
	change = ChangeSender(name)
	change.client.check_user_access()
	change.doc.check_permission("read")
	change.refresh_from_tanesw()

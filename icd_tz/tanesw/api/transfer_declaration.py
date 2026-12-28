import json

import frappe
from frappe import _

from icd_tz.icd_tz.api.tanesw import get_rows
from icd_tz.tanesw.api.client import DECLARATION, TANeSWClient
from icd_tz.tanesw.api.manifest import get_available_containers, get_declaration_template
from icd_tz.tanesw.api.transfer import (
	check_containers,
	delete_declaration,
	get_message,
	save_declaration,
	submit_declaration,
)
from icd_tz.tanesw.sync import MirrorSync, get_content

DOCTYPE = "Transfer Declaration"
# the ICD transfer declaration class of TANeSW
DECLARATION_CLASS = "CDD"
REGISTERED = "A01"
VEHICLE_KEYS = {
	"driver_name": "drvrNm",
	"driver_license": "drvrLcneNo",
	"driving_type": "drivTpCd",
	"c45_no": "c45No",
	"vehicle_no": "vhclNo",
	"trailer_no": "trlrNo",
	"semi_trailer_no": "semiTrlrNo",
}


class DeclarationSender:
	"""The ICD transfer declaration of one Transfer Declaration, made in the ERP and sent to TANeSW"""

	def __init__(self, name: str):
		self.doc = frappe.get_doc(DOCTYPE, name)
		self.client = TANeSWClient(self.doc.company)

	def check_access(self):
		"""After check_user_access, which each whitelisted method calls itself"""

		self.doc.check_permission("write")
		if not self.doc.is_editable:
			frappe.throw(
				_("Declaration {0} in status {1} can no longer be changed").format(
					frappe.bold(self.doc.declaration_no), frappe.bold(self.doc.status)
				),
				title=_("Not Editable"),
			)

	def get_available_containers(self) -> list[dict]:
		response = get_available_containers(
			self.client, self.doc.mrn, declaration_no=self.doc.declaration_no or ""
		)
		taken = {row.container_no for row in self.doc.containers}
		return [row for row in get_rows(response.get("cntrLstData")) if row.get("cntrNo") not in taken]

	def add_containers(self, rows: list[dict]):
		"""Rows from get_available_containers, checked by TANeSW before they are added"""

		if not rows:
			frappe.throw(_("Select at least one container"), title=_("No Containers"))

		self.client.check_write_allowed(DECLARATION)
		payload = {**self.get_container_check(), "trsfIcdCntrRList": rows}
		messages = check_containers(self.client, payload)
		if messages:
			frappe.throw(
				"<br>".join(frappe.utils.escape_html(get_message(message)) for message in messages),
				title=_("TANeSW Container Check"),
			)

		for row in rows:
			self.doc.append(
				"containers",
				{
					"container_no": row.get("cntrNo"),
					"container_size": row.get("cntrSizeCd"),
					"container_type": row.get("cntrTpCd"),
					"seal_no": row.get("sealNo"),
					"cargo_type": row.get("cargTpCd"),
					"tanesw_row": frappe.as_json(row),
				},
			)
		self.doc.save()

	def get_container_check(self) -> dict:
		return {
			"mrn": self.doc.mrn,
			"crn": self.doc.crn,
			"dclrNo": self.doc.declaration_no or "",
			"cagDclrTpCd": DECLARATION_CLASS,
			"isBulk": "N",
		}

	def save_to_tanesw(self):
		self.validate_header()
		self.client.check_write_allowed(DECLARATION)
		result = save_declaration(self.client, self.get_payload())
		self.doc.declaration_no = result.get("dclrNo") or self.doc.declaration_no
		self.doc.status = result.get("prcssStatCd") or REGISTERED
		self.doc.save()

	def submit_to_tanesw(self):
		self.validate_for_submit()
		self.client.check_write_allowed(DECLARATION)
		result = submit_declaration(self.client, self.get_payload())
		self.doc.declaration_no = result.get("dclrNo") or self.doc.declaration_no
		self.doc.save()
		try:
			# TANeSW now owns the declaration: read back its status and containers
			MirrorSync(self.doc.company, self.client).sync_transfer_declaration(self.doc.declaration_no)
		except Exception:
			# TANeSW accepted it: keep the declaration number, the scheduled sync reads it back later
			frappe.log_error(
				reference_doctype=DOCTYPE,
				reference_name=self.doc.name,
				title=f"TANeSW read-back failed for declaration {self.doc.declaration_no}",
				message=frappe.get_traceback(),
			)
			frappe.clear_messages()

	def delete_on_tanesw(self):
		if self.doc.declaration_no:
			self.client.check_write_allowed(DECLARATION)
			delete_declaration(self.client, self.doc.declaration_no)

		self.doc.delete()

	def validate_header(self):
		for field in ("mrn", "transfer_start_date", "transfer_end_date"):
			if not self.doc.get(field):
				frappe.throw(
					_("{0} is required to send the declaration").format(_(self.doc.meta.get_label(field))),
					title=_("Missing Value"),
				)

	def validate_for_submit(self):
		self.validate_header()
		if not self.doc.containers:
			frappe.throw(_("Add at least one container"), title=_("No Containers"))
		if not self.doc.vehicles:
			frappe.throw(_("Add at least one vehicle"), title=_("No Vehicles"))

	def get_payload(self) -> dict:
		template = get_content(get_declaration_template(self.client, self.doc.mrn), "trsfIcdDcla") or {}
		return {
			**template,
			"dclrNo": self.doc.declaration_no or "",
			"prcssStatCd": self.doc.status or "",
			"mrn": self.doc.mrn,
			"trsfStrtDt": str(self.doc.transfer_start_date),
			"trsfEndDt": str(self.doc.transfer_end_date),
			"dptrWrhsCd": self.doc.place_of_departure or template.get("dptrWrhsCd"),
			"trsfIcdCntrRList": [json.loads(row.tanesw_row or "{}") for row in self.doc.containers],
			"trsfIcdVhclRList": [
				{key: row.get(field) or "" for field, key in VEHICLE_KEYS.items()}
				for row in self.doc.vehicles
			],
		}


@frappe.whitelist(methods=["POST"])
def get_containers(name: str) -> list[dict]:
	"""Containers of the MRN that TANeSW still lets this declaration take"""

	declaration = DeclarationSender(name)
	declaration.client.check_user_access()
	declaration.check_access()
	return declaration.get_available_containers()


@frappe.whitelist(methods=["POST"])
def add_containers(name: str, rows: str | list):
	declaration = DeclarationSender(name)
	declaration.client.check_user_access()
	declaration.check_access()
	declaration.add_containers(frappe.parse_json(rows) if isinstance(rows, str) else rows)


@frappe.whitelist(methods=["POST"])
def save_to_tanesw(name: str):
	declaration = DeclarationSender(name)
	declaration.client.check_user_access()
	declaration.check_access()
	declaration.save_to_tanesw()


@frappe.whitelist(methods=["POST"])
def submit_to_tanesw(name: str):
	declaration = DeclarationSender(name)
	declaration.client.check_user_access()
	declaration.check_access()
	declaration.submit_to_tanesw()


@frappe.whitelist(methods=["POST"])
def delete_on_tanesw(name: str):
	declaration = DeclarationSender(name)
	declaration.client.check_user_access()
	declaration.check_access()
	declaration.doc.check_permission("delete")
	declaration.delete_on_tanesw()

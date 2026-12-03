import frappe
from frappe import _
from frappe.utils import add_days, cint, getdate, now_datetime, nowdate

from icd_tz.tanesw.api.client import TANeSWClient, get_all_rows, get_read_sync_companies
from icd_tz.tanesw.api.inspection import get_booking_detail
from icd_tz.tanesw.api.manifest import get_transfer_detail, search_transfers
from icd_tz.tanesw.api.outage import TANeSWPaused, TANeSWUnreachable, log_error

PAGE_SIZE = 100
SCHEDULED_SYNC_DAYS = 3


def get_content(response: dict, key: str):
	"""TANeSW wraps each payload as {key: {"content": ...}}"""

	return ((response or {}).get(key) or {}).get("content")


def get_date(value: str | None):
	return getdate(value[:10]) if value else None


class MirrorSync:
	"""Copies TANeSW records of one company into the local mirror DocTypes, read-only on TANeSW"""

	def __init__(self, company: str, client: TANeSWClient | None = None):
		self.company = company
		self.client = client or TANeSWClient(company)

	def get_or_new(self, doctype: str, filters: dict):
		name = frappe.db.get_value(doctype, {"company": self.company, **filters})
		if name:
			return frappe.get_doc(doctype, name)

		return frappe.get_doc({"doctype": doctype, "company": self.company, **filters})

	def save(self, doc):
		doc.last_synced = now_datetime()
		# mirror DocTypes are read-only for every role: only the sync writes them
		doc.flags.ignore_permissions = True
		doc.flags.from_tanesw = True
		doc.save()
		return doc

	def sync_transfer_declarations(self, date_from: str, date_to: str) -> list[str]:
		"""Transfer Declarations approved in the date range, with their TANeSW Containers"""

		rows = get_all_rows(
			lambda page: search_transfers(
				self.client, date_from=date_from, date_to=date_to, page=page, size=PAGE_SIZE
			),
			"trsfIcdDclaTrgtList",
			PAGE_SIZE,
		)
		names = []
		for row in rows:
			try:
				names.append(self.sync_transfer_declaration(row["dclrNo"]).name)
			except (TANeSWPaused, TANeSWUnreachable):
				raise
			except frappe.ValidationError:
				# one declaration TANeSW cannot answer for must not stop the others
				log_error(
					reference_doctype="Company",
					reference_name=self.company,
					title=f"TANeSW declaration sync failed for {row['dclrNo']}",
					message=frappe.get_traceback(),
				)
				frappe.clear_messages()

		return names

	def sync_transfer_declaration(self, declaration_no: str):
		detail = get_content(get_transfer_detail(self.client, declaration_no), "trsfIcdDcla") or {}
		# containers are keyed by MRN: without it every sync would add them again
		if not detail.get("mrn"):
			frappe.throw(
				_("TANeSW returned declaration {0} without an MRN").format(frappe.bold(declaration_no)),
				title=_("TANeSW Declaration Incomplete"),
			)

		declaration = self.get_or_new("Transfer Declaration", {"declaration_no": declaration_no})
		declaration.update(
			{
				"mrn": detail.get("mrn"),
				"crn": detail.get("crn"),
				"status": detail.get("prcssStatCd"),
				"place_of_departure": detail.get("dptrWrhsCd"),
				"place_of_destination": detail.get("arvlWrhsCd") or detail.get("dstnWrhsCd"),
				"transfer_start_date": get_date(detail.get("trsfStrtDt")),
				"transfer_end_date": get_date(detail.get("trsfEndDt")),
			}
		)
		containers = detail.get("trsfIcdCntrRList") or []
		declaration.set("containers", [get_declaration_container(row) for row in containers])
		self.save(declaration)

		for row in containers:
			self.sync_container(declaration, row)

		return declaration

	def sync_container(self, declaration, row: dict):
		container = self.get_or_new(
			"TANeSW Container", {"mrn": declaration.mrn, "container_no": row["cntrNo"]}
		)
		container.update(
			{
				"crn": row.get("crn") or declaration.crn,
				"bl_no": row.get("mblNo") or row.get("blNo"),
				"hbl_no": row.get("hblNo"),
				"transfer_declaration": declaration.name,
				**get_container_identity(row),
			}
		)
		return self.save(container)

	def sync_declaration(self, tansad_no: str, response: dict | None = None):
		"""One Customs Declaration, read by its TANSAD number, or from its booking detail already read"""

		response = response or get_booking_detail(self.client, tansad_no) or {}
		tansad = response.get("tansadInfo") or {}
		bill = response.get("blInfo") or {}
		declaration = self.get_or_new("Customs Declaration", {"tansad_no": tansad_no})
		declaration.update(
			{
				"declaration_date": get_date(tansad.get("tansadDt")),
				"declaration_mode": tansad.get("decMode"),
				"customs_office_code": tansad.get("cstmOfceCd"),
				"selectivity_channel": tansad.get("sltvRsltCd"),
				"consignee_tin": tansad.get("tin"),
				"consignee_name": tansad.get("coNm"),
				"clearing_agent_name": tansad.get("dcltNm"),
				"warehouse_code": tansad.get("godsLoctReffCn"),
				"mrn": bill.get("mrn"),
				"crn": bill.get("crn") or tansad.get("crn"),
				"master_bl_no": bill.get("mblNo") or tansad.get("blNo"),
				"house_bl_no": bill.get("hblNo"),
				"vessel_name": bill.get("vsslNm"),
				"voyage_no": bill.get("vygNo"),
				"goods_description": bill.get("godsDesc"),
				"package_count": cint(bill.get("blPckgNo")),
				"package_unit": bill.get("pckgUtCd"),
				"gross_weight": bill.get("blGwght"),
				"net_weight": bill.get("blNwght"),
			}
		)
		containers = response.get("cntrInfo") or response.get("jntInscCntrInfo") or []
		declaration.set("containers", [get_declaration_detail(row) for row in containers])
		return self.save(declaration)


def get_container_identity(row: dict) -> dict:
	return {
		"container_size": row.get("cntrSizeCd"),
		"container_type": row.get("cntrTpCd"),
		"seal_no": row.get("sealNo") or row.get("sealNo1"),
	}


def get_declaration_container(row: dict) -> dict:
	return {
		"container_no": row["cntrNo"],
		**get_container_identity(row),
		"cargo_type": row.get("cargTpCd"),
		"status": row.get("prcssStatCd"),
		# sent back as is when a returned declaration is submitted again
		"tanesw_row": frappe.as_json(row),
	}


def get_declaration_detail(row: dict) -> dict:
	return {
		"container_no": row.get("cntrNo") or row.get("CNTR_NO"),
		"container_size": row.get("cntrSzCd") or row.get("CNTR_SIZE_CD"),
		"seal_no": row.get("sealNo1") or row.get("SEAL_NO_1"),
		"weight": row.get("cntrGwght") or row.get("CNTR_WGHT"),
	}


@frappe.whitelist(methods=["POST"])
def sync_transfer_declarations(company: str, date_from: str, date_to: str):
	"""Queued: one sync reads many TANeSW pages and declarations"""

	sync = MirrorSync(company)
	sync.client.check_user_access()
	sync.client.check_read_allowed()
	frappe.enqueue(
		run_transfer_declaration_sync, queue="long", company=company, date_from=date_from, date_to=date_to
	)


def enqueue_transfer_declaration_syncs():
	"""Scheduler entry: Transfer Declarations of the last few days, one long job per company"""

	for company in get_read_sync_companies():
		frappe.enqueue(
			run_transfer_declaration_sync,
			queue="long",
			timeout=1800,
			job_id=f"tanesw_transfer_declaration_sync:{company}",
			deduplicate=True,
			company=company,
			date_from=str(add_days(nowdate(), -SCHEDULED_SYNC_DAYS)),
			date_to=nowdate(),
		)


def run_transfer_declaration_sync(company: str, date_from: str, date_to: str):
	sync = MirrorSync(company)
	sync.client.check_read_allowed()
	sync.sync_transfer_declarations(date_from, date_to)


@frappe.whitelist(methods=["POST"])
def sync_declaration(company: str, tansad_no: str) -> str:
	sync = MirrorSync(company)
	sync.client.check_user_access()
	sync.client.check_read_allowed()
	return sync.sync_declaration(tansad_no).name

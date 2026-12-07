from icd_tz.tanesw.api.client import TANeSWClient, get_all_rows

MANIFEST_PATH = "/cgm/api/v1/cgme/mnfs/imp/imp-mnfs"
BL_LIST_PATH = f"{MANIFEST_PATH}/mrn"
TRANSFER_PATH = "/cgm/api/v1/cgme/trsf/icd/dcla"
TRACKING_PATH = "/cgm/api/v1/cgme/trkng"
DELIVERY_ORDER_PATH = "/esw/api/v1/eswe/cag/do"
SEA_TRANSPORT_MODE = "10"


def get_manifest_list(
	client: TANeSWClient, date_from: str, date_to: str, mrn: str | None = None, page: int = 0, size: int = 10
) -> dict:
	params = {
		"page": int(page),
		"size": int(size),
		"srchDtFrom": date_from,
		"srchDtTo": date_to,
		"trptModeCd": SEA_TRANSPORT_MODE,
		"srchTp": "mrn",
		"srchTpCn": mrn,
	}
	return client.get(f"{MANIFEST_PATH}/info", params)


# the MRN form fields the TANeSW portal posts with its Excel download
MRN_FORM_FIELDS = (
	"mrn",
	"carrCd",
	"carrNm",
	"prcssStatCd",
	"vygNo",
	"csgn",
	"imoNo",
	"vsslNm",
	"natCd",
	"cstmOfceCd",
	"dptrDt",
	"arvlXptdDt",
	"actlArvlDt",
	"trmnlCd",
	"trmnlOptrCd",
	"dptrPortCd",
	"dscgPortCd",
	"tpaUid",
	"inblYn",
	"sbmtDt",
	"trptModeCd",
	"blDstcCd",
)


def get_manifest(client: TANeSWClient, mrn: str) -> dict:
	return client.get(f"{MANIFEST_PATH}/{mrn}")


def get_mrn_detail(client: TANeSWClient, mrn: str) -> dict:
	"""The MRN summary of a manifest: vessel, voyage, dates and the terminal it discharges at"""

	block = get_manifest(client, mrn).get("impMnfsMrn") or {}
	return block.get("content") or {}


def get_manifest_excel(client: TANeSWClient, mrn: str, detail: dict | None = None) -> bytes:
	"""The 5-sheet official manifest Excel file, asked with the MRN form as the portal does when it is known"""

	payload = {field: (detail or {}).get(field) for field in MRN_FORM_FIELDS}
	payload = {field: value for field, value in payload.items() if value not in (None, "")}
	return client.get_file(f"{MANIFEST_PATH}/excel-dwnl", {**payload, "mrn": mrn})


def get_bl_list(client: TANeSWClient, mrn: str, page: int = 0, size: int = 50) -> dict:
	return client.get(
		BL_LIST_PATH, {"mrn": mrn, "trptModeCd": SEA_TRANSPORT_MODE, "page": page, "size": size}
	)


def get_bills_for_delivery_place(client: TANeSWClient, mrn: str, delivery_place_code: str) -> list[dict]:
	"""Master B/Ls of an MRN for one delivery place: TANeSW cannot filter the list by it, so it is filtered here"""

	size = 1000
	bills = get_all_rows(lambda page: get_bl_list(client, mrn, page, size), "impMnfsBlLst", size)
	code = delivery_place_code.strip().upper()
	return [bill for bill in bills if str(bill.get("dlvrPlcCd") or "").strip().upper() == code]


def get_bl_containers(client: TANeSWClient, mrn: str, page: int = 0, size: int = 50) -> dict:
	return client.get(f"{MANIFEST_PATH}/bl", {"key": mrn, "page": page, "size": size})


def search_transfers(
	client: TANeSWClient,
	mrn: str | None = None,
	date_from: str | None = None,
	date_to: str | None = None,
	page: int = 0,
	size: int = 100,
	declaration_no: str | None = None,
	container_no: str | None = None,
	departure_warehouse_code: str | None = None,
) -> dict:
	"""TANeSW ignores mrn, srchDtStrt, srchDtEnd and srchDtTp: only these names filter the list"""

	params = {
		"page": page,
		"size": size,
		"srchMrn": mrn,
		"srchDtTpFrom": date_from,
		"srchDtTpTo": date_to,
		"srchDclrNo": declaration_no,
		"srchCntrNo": container_no,
		"srchDptrWrhsCd": departure_warehouse_code,
	}
	return client.get(TRANSFER_PATH, params)


def get_transfer_detail(client: TANeSWClient, declaration_no: str) -> dict:
	return client.get(f"{TRANSFER_PATH}/{declaration_no}")


def get_expected_transfers(
	client: TANeSWClient, date_from: str, date_to: str, page: int = 0, size: int = 100
) -> dict:
	"""Expected ICD Transfer list: per manifest for our ICD, Total, Target (landed) and Declared containers

	Covers arrived cargo only: a range into the future returns no future vessels.
	"""

	params = {
		"page": page,
		"size": size,
		"srchArvlDtFrom": date_from,
		"srchArvlDtTo": date_to,
		"srchCagTp": "C",
	}
	return client.get(f"{TRANSFER_PATH}/xptd", params)


def search_usable_cargo(
	client: TANeSWClient,
	date_from: str | None = None,
	date_to: str | None = None,
	cargo_type: str = "C",
	mrn: str | None = None,
	page: int = 0,
	size: int = 25,
) -> dict:
	"""Manifests with cargo still available to declare to an ICD (screen cgme0301003q)

	Only the srch-prefixed names filter this list; plain names return no rows.
	"""

	params = {
		"page": page,
		"size": size,
		"srchArvlDtFrom": date_from,
		"srchArvlDtTo": date_to,
		"srchCagTp": cargo_type,
		"srchMrn": mrn,
	}
	return client.get(f"{TRANSFER_PATH}/trgt", params)


def get_declaration_template(client: TANeSWClient, mrn: str) -> dict:
	"""The skeleton of a new ICD transfer declaration, with the port to ICD warehouse pair filled in"""

	return client.get(f"{TRANSFER_PATH}/trgt/{(mrn or '').strip()}")


def get_available_containers(
	client: TANeSWClient,
	mrn: str,
	declaration_no: str = "",
	crn: str = "",
	cargo_type: str = "CDD",
	is_bulk: str = "N",
	page: int = 0,
	size: int = 50,
) -> dict:
	"""Containers TANeSW still considers declarable for this MRN

	Works without a draft declaration. CDD is the ICD transfer declaration class.
	"""

	params = {
		"page": page,
		"size": size,
		"mrn": mrn,
		"cagDclrTpCd": cargo_type or "CDD",
		"isBulk": is_bulk or "N",
		"dclrNo": declaration_no,
		"crn": crn,
	}
	return client.get(f"{TRANSFER_PATH}/trgt/cntr", params)


def search_crn(client: TANeSWClient, container_no: str | None = None, bl_no: str | None = None) -> dict:
	params = {"srchCntrNo": container_no} if container_no else {"srchBlNo": bl_no}
	return client.get(f"{TRACKING_PATH}/srch", params)


def get_container_history(client: TANeSWClient, crn: str, container_no: str) -> dict:
	"""Tracking events of one container of a cargo reference, newest first"""

	return client.get(f"{TRACKING_PATH}/cntr-dtl", {"srchCrn": crn, "srchCntrNo": container_no})


def get_crn_history(client: TANeSWClient, crn: str) -> dict:
	return client.get(f"{TRACKING_PATH}/{crn}")


def get_delivery_order_bl_info(client: TANeSWClient, crn: str) -> dict:
	return client.get(f"{DELIVERY_ORDER_PATH}/bl-info/{crn}")


def get_delivery_order_list(
	client: TANeSWClient, crn: str | None = None, page: int = 0, size: int = 50
) -> dict:
	return client.get(f"{DELIVERY_ORDER_PATH}/list", {"page": page, "size": size, "crn": crn})

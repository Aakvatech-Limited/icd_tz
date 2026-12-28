from icd_tz.tanesw.api.client import INSPECTION_BOOKING, TANeSWClient

# screens ESWE-0105-001S to 007Q; paths and names as the portal sends them
JOINT_INSPECTION_PATH = "/esw/api/v1/eswe/jnt/insc"


def split_tansad(value: str | None) -> tuple[str, str, str]:
	"""'TZDL-26-1747957' or 'TZDL261747957' to ('TZDL', '26', '1747957')"""

	raw = "".join(character for character in (value or "") if character.isalnum()).upper()
	return raw[:4], raw[4:6], raw[6:13]


def split_reference(value: str | None) -> tuple[str, str, str]:
	"""'100000001-26-1234567' to ('100000001', '26', '1234567')"""

	raw = "".join(character for character in (value or "") if character.isalnum())
	return raw[:9], raw[9:11], raw[11:18]


def get_target_list(client: TANeSWClient, params: dict, page: int = 0, size: int = 10) -> dict:
	"""Inspection Target List (005Q): srchDtStrt and srchDtEnd are required"""

	return client.get(f"{JOINT_INSPECTION_PATH}/trgt", {"page": int(page), "size": int(size), **params})


def get_target_selectivity(client: TANeSWClient, tansad_no: str) -> dict:
	return client.get(f"{JOINT_INSPECTION_PATH}/trgt/sltv/{tansad_no}")


def get_target_items(client: TANeSWClient, tansad_no: str) -> dict:
	return client.get(f"{JOINT_INSPECTION_PATH}/trgt/sltv/itm/{tansad_no}")


def get_target_scanning(client: TANeSWClient, tansad_no: str) -> dict:
	return client.get(f"{JOINT_INSPECTION_PATH}/trgt/scnn/{tansad_no}")


def get_target_guideline(client: TANeSWClient, tansad_no: str) -> dict:
	return client.get(f"{JOINT_INSPECTION_PATH}/trgt/gdln/{tansad_no}")


def get_booking_list(
	client: TANeSWClient,
	date_from: str | None = None,
	date_to: str | None = None,
	warehouse_code: str | None = None,
	page: int = 0,
	size: int = 50,
	tansad_no: str | None = None,
	reference_no: str | None = None,
	status: str | None = None,
) -> dict:
	"""Inspection Booking List (002Q)"""

	params = {
		"page": int(page),
		"size": int(size),
		"srchDtStrt": date_from,
		"srchDtEnd": date_to,
		"srchWrhsCd": warehouse_code,
		"srchStatCd": status,
	}
	if tansad_no:
		params.update(zip(("cstmOfceCd", "tansadYy", "tansadSrno"), split_tansad(tansad_no), strict=True))

	if reference_no:
		params.update(zip(("reffTin", "reffYy", "reffSrno"), split_reference(reference_no), strict=True))

	return client.get(f"{JOINT_INSPECTION_PATH}/bkng", params)


def get_booking_detail(client: TANeSWClient, tansad_no: str) -> dict:
	"""Booking Details (003S)"""

	return client.get(f"{JOINT_INSPECTION_PATH}/bkng/{tansad_no}")


def get_approval_history(client: TANeSWClient, tansad_no: str) -> dict:
	return client.get(f"{JOINT_INSPECTION_PATH}/aprv-hist/{tansad_no}")


def get_booking_application(client: TANeSWClient, tansad_no: str) -> dict:
	return client.get(f"{JOINT_INSPECTION_PATH}/app-bkng-info", {"tansadNo": tansad_no})


def get_booking_approval(client: TANeSWClient, tansad_no: str) -> dict:
	return client.get(f"{JOINT_INSPECTION_PATH}/app-aprv-info", {"tansadNo": tansad_no})


def get_inspection_results(client: TANeSWClient, tansad_no: str, page: int = 0, size: int = 10) -> dict:
	"""Inspection Result Search (007Q): the TANSAD is required"""

	customs_office, year, serial_no = split_tansad(tansad_no)
	params = {
		"page": int(page),
		"size": int(size),
		"cstmOfceCd": customs_office,
		"tansadYy": year,
		"tansadSrno": serial_no,
		"tansadNo": f"{customs_office}{year}{serial_no}",
	}
	return client.get(f"{JOINT_INSPECTION_PATH}/app-rslt-list", params)


def get_inspection_attachments(client: TANeSWClient, tansad_no: str, page: int = 0, size: int = 10) -> dict:
	return client.get(
		f"{JOINT_INSPECTION_PATH}/insc-atcm-list",
		{"page": int(page), "size": int(size), "tansadNo": tansad_no},
	)


def submit_booking(client: TANeSWClient, payload: dict) -> dict:
	"""Booking Registration (001S): the portal path is /bkng/sbmt, not /bkng"""

	return client.post(f"{JOINT_INSPECTION_PATH}/bkng/sbmt", payload, write=INSPECTION_BOOKING)


def modify_booking(client: TANeSWClient, payload: dict) -> dict:
	return client.post(f"{JOINT_INSPECTION_PATH}/bkng/mdfy", payload, write=INSPECTION_BOOKING)


def delete_booking(client: TANeSWClient, tansad_no: str) -> dict:
	return client.delete(f"{JOINT_INSPECTION_PATH}/bkng/{tansad_no}", write=INSPECTION_BOOKING)


def submit_objection(client: TANeSWClient, payload: dict) -> dict:
	return client.post(f"{JOINT_INSPECTION_PATH}/objt-sbmt", payload, write=INSPECTION_BOOKING)


def save_booking_approval(client: TANeSWClient, payload: dict) -> dict:
	return client.post(f"{JOINT_INSPECTION_PATH}/app-aprv-save", payload, write=INSPECTION_BOOKING)


def submit_booking_approval(client: TANeSWClient, payload: dict) -> dict:
	return client.post(f"{JOINT_INSPECTION_PATH}/app-aprv-sbmt", payload, write=INSPECTION_BOOKING)

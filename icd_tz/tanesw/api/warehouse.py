from icd_tz.tanesw.api.client import TANeSWClient

CARRY_IN_PATH = "/cgm/api/v1/cgme/wrhs/cri"
CARRY_OUT_PATH = "/cgm/api/v1/cgme/wrhs/cro"


def get_carry_in_list(
	client: TANeSWClient,
	date_from: str | None = None,
	date_to: str | None = None,
	page: int = 0,
	size: int = 50,
	report_status: str = "N,P,Y",
	container_no: str | None = None,
	crn: str | None = None,
) -> dict:
	params = {
		"srchAprvDtFrom": date_from,
		"srchAprvDtTo": date_to,
		"srchRptStat": report_status,
		"page": page,
		"size": size,
		"srchCntrNo": container_no,
		"srchCrn": crn,
	}
	return client.get(CARRY_IN_PATH, params)


def get_carry_in_detail(client: TANeSWClient, crn: str, warehouse_code: str, carry_in_base_no: str) -> dict:
	return client.get(f"{CARRY_IN_PATH}/imp/{crn}", {"wrhsCd": warehouse_code, "criBaseNo": carry_in_base_no})


def validate_carry_in_container(
	client: TANeSWClient, warehouse_code: str, container_no: str, crn: str = ""
) -> dict:
	return client.post(
		f"{CARRY_IN_PATH}/imp/cntr/dtl", {"wrhsCd": warehouse_code, "cntrNo": container_no, "crn": crn}
	)


def register_carry_in(client: TANeSWClient, payload: dict) -> dict:
	return client.post(f"{CARRY_IN_PATH}/imp", payload, is_write=True)


def submit_carry_in(client: TANeSWClient, payload: dict) -> dict:
	return client.post(f"{CARRY_IN_PATH}/imp/sbmt", payload, is_write=True)


def get_carry_out_list(
	client: TANeSWClient,
	date_from: str | None = None,
	date_to: str | None = None,
	page: int = 0,
	size: int = 50,
) -> dict:
	return client.get(
		CARRY_OUT_PATH, {"srchAprvDtFrom": date_from, "srchAprvDtTo": date_to, "page": page, "size": size}
	)


def get_carry_out_detail(client: TANeSWClient, carry_out_base_no: str) -> dict:
	return client.get(f"{CARRY_OUT_PATH}/dtl", {"croBaseNo": carry_out_base_no})


def get_carry_out_containers(client: TANeSWClient, carry_out_base_no: str) -> dict:
	return client.get(f"{CARRY_OUT_PATH}/cntr", {"croBaseNo": carry_out_base_no})


def submit_carry_out(client: TANeSWClient, payload: dict) -> dict:
	return client.post(f"{CARRY_OUT_PATH}/rgst", payload, is_write=True)

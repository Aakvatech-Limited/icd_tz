from icd_tz.tanesw.api.client import CARRY_IN, CARRY_OUT, TANeSWClient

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
	return client.post(f"{CARRY_IN_PATH}/imp", payload, write=CARRY_IN)


def submit_carry_in(client: TANeSWClient, payload: dict) -> dict:
	return client.post(f"{CARRY_IN_PATH}/imp/sbmt", payload, write=CARRY_IN)


def get_carry_out_list(
	client: TANeSWClient,
	date_from: str,
	date_to: str,
	report_status: str = "N,P,Y",
	crn: str | None = None,
	page: int = 0,
	size: int = 50,
) -> dict:
	params = {
		"srchAprvDtFrom": date_from,
		"srchAprvDtTo": date_to,
		"srchRptStat": report_status,
		"srchCrn": crn,
		# the portal always sends the exit filter, empty for all
		"srchExitCfrmYn": "",
		"page": page,
		"size": size,
	}
	return client.get(CARRY_OUT_PATH, params)


def get_carry_out_detail(
	client: TANeSWClient, carry_out_base_no: str, crn: str, warehouse_code: str, mrn: str | None = None
) -> dict:
	return client.get(
		f"{CARRY_OUT_PATH}/{carry_out_base_no}", {"crn": crn, "wrhsCd": warehouse_code, "mrn": mrn}
	)


def register_carry_out(client: TANeSWClient, payload: dict) -> dict:
	return client.post(CARRY_OUT_PATH, payload, write=CARRY_OUT)


def submit_carry_out(client: TANeSWClient, payload: dict) -> dict:
	return client.post(f"{CARRY_OUT_PATH}/sbmt", payload, write=CARRY_OUT)

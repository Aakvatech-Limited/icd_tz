from icd_tz.tanesw.api.client import STRIPPING, TANeSWClient

STRIPPING_PATH = "/cgm/api/v1/cgme/bw/strpng"
ALL = "All"


def get_stripping_schedule(
	client: TANeSWClient, date_from: str, date_to: str, page: int = 0, size: int = 100
) -> dict:
	params = {
		"rgsrDtFrom": date_from,
		"rgsrDtTo": date_to,
		"prcssStatCd": ALL,
		"page": page,
		"size": size,
	}
	return client.get(f"{STRIPPING_PATH}/schd", params)


def get_stripping_reports(
	client: TANeSWClient,
	warehouse_code: str,
	container_no: str,
	date_from: str,
	date_to: str,
	page: int = 0,
	size: int = 50,
) -> dict:
	"""Stripping reports of our warehouse for a container, as the portal's report list searches them"""

	params = {
		"page": page,
		"size": size,
		"rgsrDtFrom": date_from,
		"rgsrDtTo": date_to,
		"genItem": "cntrNo",
		"mrn": "",
		"cntrNo": container_no,
		"rprtNo": "",
		"wrhsCd": warehouse_code,
	}
	return client.get(f"{STRIPPING_PATH}/rpt", params)


def save_stripping_report(client: TANeSWClient, payload: dict) -> dict:
	return client.post(f"{STRIPPING_PATH}/rpt", payload, write=STRIPPING)


def submit_stripping_report(client: TANeSWClient, payload: dict) -> dict:
	return client.post(f"{STRIPPING_PATH}/rpt/sbmt", payload, write=STRIPPING)


def get_normal_bls(client: TANeSWClient, report_no: str, mrn: str) -> dict:
	"""B/Ls TANeSW lets this stripping report take"""

	return client.get(f"{STRIPPING_PATH}/nrml-bl-ppup", {"rprtNo": report_no, "mrn": mrn})


def add_normal_bls(client: TANeSWClient, report_no: str, mrn: str, rows: list[dict]) -> dict:
	payload = {
		"mrn": mrn,
		"rprtNo": report_no,
		"prcssStatCd": ALL,
		"strpngRsltBlRList": [{**row, "rprtNo": report_no} for row in rows],
	}
	return client.post(f"{STRIPPING_PATH}/nrml-bl-ppup", payload, write=STRIPPING)

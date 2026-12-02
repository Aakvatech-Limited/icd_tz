from icd_tz.tanesw.api.client import TANeSWClient

LOOKUP_PATH = "/ptl/api/v1/ptle/extptl/comnppup"
ALL_ROWS = 999999


def get_common_codes(client: TANeSWClient, code: str) -> dict:
	"""A common code list, e.g. RKM0019 booking status or ESW0076 inspection type"""

	return client.get(f"{LOOKUP_PATH}/comn-cd", {"comnCd": code, "size": ALL_ROWS})


def get_warehouses(client: TANeSWClient) -> dict:
	# the empty filters are part of the request: without them TANeSW answers "An error occurred"
	return client.get(f"{LOOKUP_PATH}/wrhs?coDclaCd=&wrhsNm=&wrhsOprtTpCd=&cstmOfceCd=&size={ALL_ROWS}")


def get_organisations(client: TANeSWClient, organisation_type: str = "01") -> dict:
	return client.get(f"{LOOKUP_PATH}/org", {"orgTpCd": organisation_type, "size": ALL_ROWS})


def get_tin_list(client: TANeSWClient, tin: str = "") -> dict:
	return client.post(f"{LOOKUP_PATH}/tin-no-list", {"tinNo": tin} if tin else {})


def get_user_info(client: TANeSWClient) -> dict:
	"""The logged-in TANeSW user: company name, declarant type and code, TIN and authorities"""

	return client.get("/ptl/api/v1/ptl/comn/comn/login/usrInfo")

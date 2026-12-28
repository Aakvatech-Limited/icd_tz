import frappe
from frappe import _

from icd_tz.tanesw.api.client import DECLARATION, TANeSWClient
from icd_tz.tanesw.api.manifest import TRANSFER_PATH

SIMPLE_TRANSFER_PATH = "/cgm/api/v1/cgme/trsf/simpl/gnrl/dcla"
DECLARATION_RESULT = "cgmeTrsfIcdMDto"
AMENDMENT_PATH = f"{TRANSFER_PATH}/amd"
CANCELLATION_PATH = f"{TRANSFER_PATH}/cncl"
# TANeSW deletes a draft amendment of any declaration class here
AMENDMENT_DELETE_PATH = "/cgm/api/v1/cgme/dclr/amd/dclr-del"
AMENDMENT_RESULT = "trsfIcdAmdDcla"
CANCELLATION_RESULT = "dclrCncl"
# the error lists TANeSW fills when it refuses a write with HTTP 200
ERROR_LISTS = ("comnErrList", "indvErrList", "valdnMsgList")


def check_containers(client: TANeSWClient, payload: dict) -> list:
	"""Messages for containers TANeSW will not take on the declaration; empty when all are fine"""

	response = client.post(f"{TRANSFER_PATH}/checkCntr", payload)
	return ((response or {}).get("result") or {}).get("content") or []


def save_declaration(client: TANeSWClient, payload: dict) -> dict:
	return get_write_result(client.post(TRANSFER_PATH, payload, write=DECLARATION))


def submit_declaration(client: TANeSWClient, payload: dict) -> dict:
	"""Registers and submits in one call, also for a declaration that was never saved"""

	return get_write_result(client.post(f"{TRANSFER_PATH}/sbmt", payload, write=DECLARATION))


def delete_declaration(client: TANeSWClient, declaration_no: str) -> dict:
	return client.delete(f"{TRANSFER_PATH}/dtl/{declaration_no}", write=DECLARATION)


def get_write_result(response: dict, key: str = DECLARATION_RESULT) -> dict:
	"""The declaration TANeSW returns, or its validation errors raised as one message"""

	content = ((response or {}).get(key) or {}).get("content") or {}
	if content.get("error") is True:
		errors = [error for key in ERROR_LISTS for error in content.get(key) or []]
		frappe.throw(
			"<br>".join(frappe.utils.escape_html(get_message(error)) for error in errors)
			or _("TANeSW refused the declaration"),
			title=_("TANeSW Validation"),
		)

	return content


def get_message(error) -> str:
	if isinstance(error, dict):
		return error.get("errMsg") or error.get("msg") or error.get("errCn") or frappe.as_json(error)

	return str(error)


def get_simple_transfer(client: TANeSWClient, declaration_no: str) -> dict:
	"""One Simple Transfer between two ICDs, filed on TANeSW by the clearing agent or consignee"""

	return client.get(f"{SIMPLE_TRANSFER_PATH}/{declaration_no}")


def get_amendment_start(client: TANeSWClient, declaration_no: str) -> dict:
	"""An approved declaration loaded into a new amendment: its header, containers and vehicles"""

	return client.get(f"{AMENDMENT_PATH}/amd/init/{declaration_no}")


def get_amendment(client: TANeSWClient, amendment_no: str) -> dict:
	return client.get(f"{AMENDMENT_PATH}/{amendment_no}")


def save_amendment(client: TANeSWClient, payload: dict) -> dict:
	return get_write_result(
		client.post(f"{AMENDMENT_PATH}/save", payload, write=DECLARATION), AMENDMENT_RESULT
	)


def submit_amendment(client: TANeSWClient, payload: dict) -> dict:
	return get_write_result(
		client.post(f"{AMENDMENT_PATH}/sbmt", payload, write=DECLARATION), AMENDMENT_RESULT
	)


def delete_amendment(client: TANeSWClient, header: dict) -> dict:
	return client.put(AMENDMENT_DELETE_PATH, {"dclrAmdList": [header]}, write=DECLARATION)


def get_cancellation_start(client: TANeSWClient, declaration_no: str) -> dict:
	"""An approved declaration as the cancellation screen shows it: header, containers and vehicles"""

	return client.get(f"{CANCELLATION_PATH}/dclr/{declaration_no}")


def get_cancellation(client: TANeSWClient, cancellation_no: str) -> dict:
	return client.get(f"{CANCELLATION_PATH}/{cancellation_no}")


def save_cancellation(client: TANeSWClient, payload: dict) -> dict:
	return get_write_result(client.post(CANCELLATION_PATH, payload, write=DECLARATION), CANCELLATION_RESULT)


def submit_cancellation(client: TANeSWClient, payload: dict) -> dict:
	body = {**payload, "cgmeDclrCnclMDto": payload}
	return get_write_result(
		client.post(f"{CANCELLATION_PATH}/sbmt", body, write=DECLARATION), CANCELLATION_RESULT
	)


def delete_cancellation(client: TANeSWClient, cancellation_no: str) -> dict:
	return client.delete(f"{CANCELLATION_PATH}/{cancellation_no}", write=DECLARATION)

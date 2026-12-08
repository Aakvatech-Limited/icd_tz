import frappe
from frappe import _

from icd_tz.tanesw.api.client import TANeSWClient
from icd_tz.tanesw.api.manifest import TRANSFER_PATH

SIMPLE_TRANSFER_PATH = "/cgm/api/v1/cgme/trsf/simpl/gnrl/dcla"
DECLARATION_RESULT = "cgmeTrsfIcdMDto"
# the error lists TANeSW fills when it refuses a write with HTTP 200
ERROR_LISTS = ("comnErrList", "indvErrList", "valdnMsgList")


def check_containers(client: TANeSWClient, payload: dict) -> list:
	"""Messages for containers TANeSW will not take on the declaration; empty when all are fine"""

	response = client.post(f"{TRANSFER_PATH}/checkCntr", payload)
	return ((response or {}).get("result") or {}).get("content") or []


def save_declaration(client: TANeSWClient, payload: dict) -> dict:
	return get_write_result(client.post(TRANSFER_PATH, payload, is_write=True))


def submit_declaration(client: TANeSWClient, payload: dict) -> dict:
	"""Registers and submits in one call, also for a declaration that was never saved"""

	return get_write_result(client.post(f"{TRANSFER_PATH}/sbmt", payload, is_write=True))


def delete_declaration(client: TANeSWClient, declaration_no: str) -> dict:
	return client.delete(f"{TRANSFER_PATH}/dtl/{declaration_no}")


def get_write_result(response: dict) -> dict:
	"""The declaration TANeSW returns, or its validation errors raised as one message"""

	content = ((response or {}).get(DECLARATION_RESULT) or {}).get("content") or {}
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

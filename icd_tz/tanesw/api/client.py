import hashlib
import re
from collections.abc import Callable
from functools import cached_property

import frappe
import requests
from frappe import _
from frappe.utils import cint

from icd_tz.icd_tz.api.tanesw import get_rows
from icd_tz.icd_tz.api.utils import get_icd_setting
from icd_tz.tanesw.api.outage import Outage, TANeSWUnreachable

LOGIN_VALIDATION_PATH = "/ptl/api/v1/ptl/comn/comn/login/valdn"
LOGIN_PATH = "/ptl/api/v1/ptl/comn/comn/login"
LOGIN_LOCKOUT_SECONDS = 300
MAX_PAGES = 50

# Each kind of TANeSW write has its own switch on the ICD Setting, off until the ICD turns it on
CARRY_IN = "carry_in"
STRIPPING = "stripping"
CARRY_OUT = "carry_out"
INSPECTION_BOOKING = "inspection_booking"
DECLARATION = "declaration"
WRITE_SWITCHES = {
	CARRY_IN: ("enable_tanesw_carry_in_reports", "Carry-in reports"),
	STRIPPING: ("enable_tanesw_stripping_reports", "Stripping reports"),
	CARRY_OUT: ("enable_tanesw_carry_out_reports", "Carry-out reports"),
	INSPECTION_BOOKING: ("enable_tanesw_inspection_bookings", "Inspection bookings"),
	DECLARATION: ("enable_tanesw_transfer_declarations", "Transfer declarations"),
}


def is_write_enabled(company: str, write: str) -> bool:
	"""Whether the ICD Setting of the company sends this kind of write to TANeSW"""

	return bool(cint(frappe.db.get_value("ICD Setting", {"company": company}, WRITE_SWITCHES[write][0])))


class TANeSWClient:
	"""HTTP client for TANeSW, using the TANeSW login on the ICD Setting of one company"""

	def __init__(self, company: str):
		self.company = company
		self.settings = get_icd_setting(company)
		self.outage = Outage(company)

	@property
	def base_url(self) -> str:
		if not self.settings.tanesw_base_url:
			frappe.throw(
				_("Set the TANeSW Base URL on the ICD Setting of {0}").format(frappe.bold(self.company)),
				title=_("TANeSW Not Set"),
			)

		return self.settings.tanesw_base_url.rstrip("/")

	@property
	def timeout(self) -> int:
		return cint(self.settings.tanesw_request_timeout) or 30

	@cached_property
	def token_cache_key(self) -> str:
		scope = "|".join(
			(
				self.company,
				self.settings.tanesw_id or "",
				self.settings.tanesw_company_code or "",
				self.settings.tanesw_role_code or "",
			)
		)
		return f"tanesw:token:{hashlib.sha256(scope.encode()).hexdigest()}"

	@property
	def login_failed_cache_key(self) -> str:
		return f"{self.token_cache_key}:login-failed"

	@cached_property
	def session(self) -> requests.Session:
		"""One session per client, so calls reuse the TLS connection to TANeSW"""

		session = requests.Session()
		session.headers.update({"Accept": "application/json", "accept-language": "EN"})
		session.verify = bool(cint(self.settings.tanesw_verify_tls))
		return session

	def authenticate(self) -> str:
		"""A bearer token from the cache, or from a new two-step login"""

		token = frappe.cache.get_value(self.token_cache_key, expires=True)
		if token:
			return token

		# every screen sends several calls at once, and retrying a wrong password
		# on each of them can lock the TRA account
		failed_message = frappe.cache.get_value(self.login_failed_cache_key, expires=True)
		if failed_message:
			frappe.throw(failed_message, title=_("TANeSW Login Rejected"))

		password = self.settings.get_password("tanesw_password", raise_exception=False)
		if not self.settings.tanesw_id or not password:
			frappe.throw(
				_("Set the TANeSW ID and password on the ICD Setting of {0}").format(
					frappe.bold(self.company)
				),
				title=_("TANeSW Login"),
			)

		# a login is safe to repeat, so it is retried once on a network error
		self.session.headers.pop("Authorization", None)
		validation = self.send(
			"POST",
			LOGIN_VALIDATION_PATH,
			can_retry=True,
			json={"id": self.settings.tanesw_id, "pwd": password, "lgnTp": "EXT"},
		)
		if validation.status_code in (400, 401, 403):
			message = _(
				"TANeSW rejected the login for TANeSW ID {0} (HTTP {1}). Check the TANeSW ID and password on "
				"the ICD Setting of {2}. No login is tried again for 5 minutes, to avoid locking the TRA account."
			).format(frappe.bold(self.settings.tanesw_id), validation.status_code, frappe.bold(self.company))
			frappe.cache.set_value(self.login_failed_cache_key, message, expires_in_sec=LOGIN_LOCKOUT_SECONDS)
			frappe.throw(message, title=_("TANeSW Login Rejected"))

		validation.raise_for_status()
		login = self.send(
			"POST",
			LOGIN_PATH,
			can_retry=True,
			json={
				"id": self.settings.tanesw_id,
				"pwd": password,
				"coTin": self.settings.tanesw_company_tin,
				"coTpCd": self.settings.tanesw_company_type,
				"coCd": self.settings.tanesw_company_code,
			},
		)
		login.raise_for_status()

		token = (login.headers.get("Authorization") or "").replace("Bearer ", "")
		if not token:
			frappe.throw(_("TANeSW login succeeded but no bearer token was returned"))

		cache_seconds = cint(self.settings.tanesw_token_cache_duration) or 1800
		frappe.cache.set_value(self.token_cache_key, token, expires_in_sec=cache_seconds)
		return token

	def send(
		self,
		method: str,
		path: str,
		can_retry: bool,
		is_write: bool = False,
		**kwargs,
	):
		"""Send one request, retried once on a network error only when it is safe to repeat"""

		self.outage.guard()
		for attempt in range(2):
			try:
				response = self.session.request(
					method, f"{self.base_url}{path}", timeout=self.timeout, **kwargs
				)
			except requests.exceptions.RequestException as exc:
				if can_retry and attempt == 0:
					continue

				reason = type(exc).__name__
				self.outage.pause(f"{path}: {reason}")
				self.throw_unreachable(reason, is_write)

			self.outage.resume()
			return response

	def throw_unreachable(self, reason: str, is_write: bool):
		# TANeSW may have recorded a write before the line dropped
		message = (
			_(
				"TANeSW did not answer in time ({0}). It may or may not have recorded this submission: "
				"check it on TANeSW before you submit again."
			)
			if is_write
			else _(
				"TANeSW did not respond in time ({0}). TRA's system is slow or down and nothing was changed. "
				"Try again in a few minutes."
			)
		)
		frappe.throw(message.format(reason), exc=TANeSWUnreachable, title=_("TANeSW Not Responding"))

	def check_user_access(self):
		"""Raise PermissionError unless the user holds the TANeSW User Role of this company

		Whitelisted TANeSW methods call this first, then act as the user, with DocType permissions applied.
		Not frappe.only_for, which lets every user through while tests run.
		"""

		roles = set(frappe.get_roles())
		if frappe.session.user == "Administrator" or "System Manager" in roles:
			return

		role = self.settings.tanesw_user_role
		if role and role in roles:
			return

		frappe.throw(
			_("You need the TANeSW User Role set on the ICD Setting of {0} to use TANeSW").format(
				frappe.bold(self.company)
			),
			frappe.PermissionError,
			title=_("Not Permitted"),
		)

	def check_read_allowed(self):
		if not cint(self.settings.enable_tanesw_read_sync):
			frappe.throw(
				_("TANeSW read sync is disabled on the ICD Setting of {0}").format(frappe.bold(self.company)),
				title=_("TANeSW Sync Disabled"),
			)

	def check_write_allowed(self, write: str):
		"""Raise unless the switch of this kind of write is on, before anything is sent"""

		fieldname, label = WRITE_SWITCHES[write]
		if not cint(self.settings.get(fieldname)):
			frappe.throw(
				_("{0} to TANeSW are turned off on the ICD Setting of {1}. Nothing was sent.").format(
					_(label), frappe.bold(self.company)
				),
				title=_("TANeSW Writes Off"),
			)

	def request(self, method: str, path: str, write: str | None = None, **kwargs) -> requests.Response:
		"""An authenticated request, sent again once with a new token when TANeSW rejects the cached one

		A write names its kind (CARRY_IN, STRIPPING...) and is refused while that kind is turned off.
		"""

		is_write = bool(write)
		if is_write:
			self.check_write_allowed(write)

		for attempt in range(2):
			self.session.headers["Authorization"] = f"Bearer {self.authenticate()}"
			response = self.send(method, path, can_retry=method == "GET", is_write=is_write, **kwargs)
			if response.status_code == 401 and attempt == 0:
				frappe.cache.delete_value(self.token_cache_key)
				continue

			if response.status_code >= 400:
				throw_tanesw_error(response, path)

			return response

	def get(self, path: str, params: dict | None = None) -> dict:
		params = {
			key: value.strip() if isinstance(value, str) else value for key, value in (params or {}).items()
		}
		params = {key: value for key, value in params.items() if value not in (None, "")}
		return self.request("GET", path, params=params).json()

	def post(self, path: str, payload: dict | None = None, write: str | None = None) -> dict:
		return get_json(self.request("POST", path, write=write, json=payload or {}))

	def put(self, path: str, payload: dict | None, write: str) -> dict:
		return get_json(self.request("PUT", path, write=write, json=payload or {}))

	def delete(self, path: str, write: str) -> dict:
		return get_json(self.request("DELETE", path, write=write))

	def get_file(self, path: str, payload: dict) -> bytes:
		return self.request("POST", path, json=payload).content

	def get_plain_request_args(self) -> tuple[str, dict, int, bool]:
		"""Base URL, headers with a valid token, timeout and TLS setting for worker threads

		Threads have no Frappe context, so the token is fetched here, in the request's own thread.
		"""

		self.session.headers["Authorization"] = f"Bearer {self.authenticate()}"
		return self.base_url, dict(self.session.headers), self.timeout, self.session.verify


def get_all_rows(get_page: Callable[[int], dict], key: str, size: int) -> list[dict]:
	"""Every row of a paged TANeSW list, up to MAX_PAGES pages

	Stops on a short page, or on the last page when TANeSW names the page count.
	"""

	rows = []
	for page in range(MAX_PAGES):
		block = (get_page(page) or {}).get(key) or {}
		content = get_rows(block)
		rows.extend(content)
		total_pages = cint(block.get("totalPages") or (block.get("page") or {}).get("totalPages"))
		if len(content) < size or (total_pages and page + 1 >= total_pages):
			break

	return rows


def get_json(response: requests.Response) -> dict:
	"""Some TANeSW writes answer with an empty or plain text body"""

	try:
		return response.json()
	except ValueError:
		return {"status": "ok", "text": response.text}


class TANeSWNotFound(frappe.DoesNotExistError):
	"""TANeSW answered 404: it has no such record"""


def throw_tanesw_error(response: requests.Response, path: str):
	if response.status_code == 404:
		frappe.throw(
			_("TANeSW resource not found: {0}").format(path), exc=TANeSWNotFound, title=_("Not Found")
		)

	frappe.throw(
		_("TANeSW returned HTTP {0} on {1}: {2}").format(
			response.status_code, path, get_error_message(response)
		),
		title=_("TANeSW Error"),
	)


def get_error_message(response: requests.Response) -> str:
	try:
		body = response.json()
	except ValueError:
		# Tomcat error pages: show the heading, not the raw HTML
		text = response.text or ""
		match = re.search(r"<h1>(.*?)</h1>", text, re.S) or re.search(r"<title>(.*?)</title>", text, re.S)
		return re.sub(r"<[^>]+>", " ", match.group(1)).strip() if match else (text[:200] or "No details")

	if not isinstance(body, dict):
		return str(body)

	for key in ("message", "msg", "errorMessage", "error"):
		if body.get(key):
			return str(body[key])

	return str(body)


def get_read_sync_companies() -> list[str]:
	"""Companies whose background TANeSW jobs may run: read sync on, TANeSW login set, not paused"""

	companies = []
	for setting in frappe.get_all(
		"ICD Setting",
		filters={"enable_tanesw_read_sync": 1, "tanesw_id": ("is", "set")},
		fields=["name", "company"],
	):
		has_password = frappe.get_doc("ICD Setting", setting.name).get_password(
			"tanesw_password", raise_exception=False
		)
		if has_password and not Outage(setting.company).is_paused:
			companies.append(setting.company)

	return companies

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils.password import set_encrypted_password

from icd_tz.tanesw.api.client import LOGIN_PATH, LOGIN_VALIDATION_PATH, TANeSWClient
from icd_tz.tanesw.api.outage import Outage, TANeSWPaused, TANeSWUnreachable
from icd_tz.tests.utils import get_test_company, get_test_icd_setting, set_test_icd_setting


class FakeTANeSW(BaseHTTPRequestHandler):
	"""Answers from the class-level `responses` map and records every request"""

	responses: dict = {}
	received: list = []

	def do_GET(self):
		self.answer()

	do_POST = do_GET

	def answer(self):
		length = int(self.headers.get("Content-Length") or 0)
		body = json.loads(self.rfile.read(length) or "null") if length else None
		path = self.path.split("?")[0]
		self.received.append({"path": path, "body": body, "authorization": self.headers.get("Authorization")})

		answers = self.responses.get(path) or [(404, {}, {"message": "unknown path"})]
		status, headers, payload = answers.pop(0) if len(answers) > 1 else answers[0]
		self.send_response(status)
		for key, value in headers.items():
			self.send_header(key, value)
		self.end_headers()
		self.wfile.write(json.dumps(payload).encode())

	def log_message(self, *args):
		pass


class TestTANeSWClient(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeTANeSW)
		threading.Thread(target=cls.server.serve_forever, daemon=True).start()
		cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

	@classmethod
	def tearDownClass(cls):
		cls.server.shutdown()
		super().tearDownClass()

	def setUp(self):
		self.company = get_test_company()
		self.set_tanesw_settings(tanesw_base_url=self.base_url)
		set_encrypted_password("ICD Setting", get_test_icd_setting().name, "secret", "tanesw_password")

		FakeTANeSW.received = []
		FakeTANeSW.responses = {
			LOGIN_VALIDATION_PATH: [(200, {}, {})],
			LOGIN_PATH: [(200, {"Authorization": "Bearer token-1"}, {})],
		}

		self.clear_tanesw_cache()

	def tearDown(self):
		# Redis is not rolled back with the test, and a left pause blocks the site for 10 minutes
		self.clear_tanesw_cache()

	def clear_tanesw_cache(self):
		client = TANeSWClient(self.company)
		frappe.cache.delete_value(client.token_cache_key)
		frappe.cache.delete_value(client.login_failed_cache_key)
		client.outage.resume()

	def set_tanesw_settings(self, **values):
		defaults = {
			"tanesw_id": "JOHN.DOE",
			"tanesw_company_tin": "100000001",
			"tanesw_company_code": "C01",
			"tanesw_company_type": "ICD",
			"tanesw_role_code": "R01",
			"tanesw_request_timeout": 2,
			"tanesw_verify_tls": 0,
			"enable_tanesw_write_operations": 0,
			"tanesw_test_mode": 0,
		}
		set_test_icd_setting({**defaults, **values}, self.company)

	def test_login_sends_company_login_and_caches_the_token(self):
		client = TANeSWClient(self.company)

		self.assertEqual(client.authenticate(), "token-1")
		self.assertEqual(client.authenticate(), "token-1")

		paths = [request["path"] for request in FakeTANeSW.received]
		self.assertEqual(paths, [LOGIN_VALIDATION_PATH, LOGIN_PATH])
		self.assertEqual(FakeTANeSW.received[0]["body"], {"id": "JOHN.DOE", "pwd": "secret", "lgnTp": "EXT"})
		self.assertEqual(FakeTANeSW.received[1]["body"]["coTin"], "100000001")

	def test_rejected_login_is_not_tried_again(self):
		FakeTANeSW.responses[LOGIN_VALIDATION_PATH] = [(401, {}, {"message": "bad password"})]
		client = TANeSWClient(self.company)

		self.assertRaises(frappe.ValidationError, client.authenticate)
		self.assertRaises(frappe.ValidationError, client.authenticate)

		self.assertEqual(len(FakeTANeSW.received), 1)

	def test_expired_token_is_renewed_once(self):
		FakeTANeSW.responses[LOGIN_PATH] = [
			(200, {"Authorization": "Bearer token-1"}, {}),
			(200, {"Authorization": "Bearer token-2"}, {}),
		]
		FakeTANeSW.responses["/data"] = [(401, {}, {}), (200, {}, {"rows": 1})]

		self.assertEqual(TANeSWClient(self.company).get("/data"), {"rows": 1})

		data_requests = [request for request in FakeTANeSW.received if request["path"] == "/data"]
		self.assertEqual(
			[request["authorization"] for request in data_requests], ["Bearer token-1", "Bearer token-2"]
		)

	def test_tanesw_error_message_is_shown(self):
		FakeTANeSW.responses["/data"] = [(500, {}, {"message": "Database timeout"})]

		with self.assertRaisesRegex(frappe.ValidationError, "Database timeout"):
			TANeSWClient(self.company).get("/data")

	def test_writes_need_the_write_switch(self):
		with self.assertRaisesRegex(frappe.ValidationError, "write operations are disabled"):
			TANeSWClient(self.company).post("/write", {}, is_write=True)

		self.assertEqual(FakeTANeSW.received, [])

	def test_test_mode_blocks_writes(self):
		self.set_tanesw_settings(
			tanesw_base_url=self.base_url, enable_tanesw_write_operations=1, tanesw_test_mode=1
		)

		with self.assertRaisesRegex(frappe.ValidationError, "Test Mode"):
			TANeSWClient(self.company).post("/write", {}, is_write=True)

	def test_unreachable_tanesw_pauses_background_calls_of_the_company(self):
		self.set_tanesw_settings(tanesw_base_url="http://127.0.0.1:9")
		client = TANeSWClient(self.company)

		self.assertRaises(TANeSWUnreachable, client.authenticate)
		self.assertTrue(Outage(self.company).is_paused)
		self.assertFalse(Outage("_Test Other Company").is_paused)
		self.assertRaises(TANeSWPaused, client.authenticate)

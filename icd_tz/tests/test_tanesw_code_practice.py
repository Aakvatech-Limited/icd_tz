import ast
import io
import re
import tokenize
from pathlib import Path

from frappe.tests.utils import FrappeTestCase

import icd_tz.tanesw

TANESW_FOLDER = Path(icd_tz.tanesw.__file__).parent
BROAD_EXCEPTIONS = {"Exception", "BaseException"}
FORBIDDEN_CALLS = {
	"frappe.db.commit": "commits part of the caller's transaction",
	"frappe.db.rollback": "rolls back the caller's transaction",
	"frappe.connect": "opens a database connection outside the request",
	"frappe.init": "opens a site context outside the request",
}
PERMISSION_CHECKS = {"frappe.has_permission"}
BYPASS_FLAGS = {"ignore_permissions", "ignore_mandatory"}
YEAR = re.compile(r"\b(19|20)\d{2}\b")


def get_call_name(node: ast.Call) -> str:
	"""'frappe.db.commit' for frappe.db.commit(), '' for calls that are not plain names"""

	parts = []
	target = node.func
	while isinstance(target, ast.Attribute):
		parts.append(target.attr)
		target = target.value

	if not isinstance(target, ast.Name):
		return ""

	return ".".join([target.id, *reversed(parts)])


class TANeSWFile:
	"""One Python file of the TANeSW module, parsed once for every rule"""

	def __init__(self, path: Path):
		self.path = path
		self.source = path.read_text()
		self.lines = self.source.splitlines()
		self.tree = ast.parse(self.source)

	@property
	def name(self) -> str:
		return str(self.path.relative_to(TANESW_FOLDER))

	def get_location(self, node: ast.AST) -> str:
		return f"{self.name}:{node.lineno}"

	def has_comment_near(self, line_number: int) -> bool:
		lines = self.lines[max(line_number - 2, 0) : line_number]
		return any("#" in line for line in lines)

	def get_comments_and_docstrings(self) -> list[tuple[int, str]]:
		texts = [
			(token.start[0], token.string)
			for token in tokenize.generate_tokens(io.StringIO(self.source).readline)
			if token.type == tokenize.COMMENT
		]
		for node in ast.walk(self.tree):
			if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
				docstring = ast.get_docstring(node)
				if docstring:
					texts.append((getattr(node, "lineno", 1), docstring))

		return texts


def get_tanesw_files() -> list[TANeSWFile]:
	return [TANeSWFile(path) for path in sorted(TANESW_FOLDER.rglob("*.py"))]


class TestTANeSWCodePractice(FrappeTestCase):
	"""Rules every TANeSW file must meet, checked on the source so a break fails CI"""

	def assert_no_breaks(self, breaks: list[str], rule: str):
		self.assertEqual(breaks, [], f"{rule}:\n" + "\n".join(breaks))

	def test_no_commit_rollback_or_own_connection(self):
		breaks = [
			f"{file.get_location(node)} {get_call_name(node)} {FORBIDDEN_CALLS[get_call_name(node)]}"
			for file in get_tanesw_files()
			for node in ast.walk(file.tree)
			if isinstance(node, ast.Call) and get_call_name(node) in FORBIDDEN_CALLS
		]

		self.assert_no_breaks(breaks, "Forbidden call")

	def test_broad_except_raises_or_logs(self):
		breaks = []
		for file in get_tanesw_files():
			for node in ast.walk(file.tree):
				if (
					isinstance(node, ast.ExceptHandler)
					and self.is_broad(node)
					and not self.raises_or_logs(node)
				):
					breaks.append(file.get_location(node))

		self.assert_no_breaks(breaks, "Broad except that swallows the error")

	def is_broad(self, handler: ast.ExceptHandler) -> bool:
		if handler.type is None:
			return True

		names = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
		return any(isinstance(name, ast.Name) and name.id in BROAD_EXCEPTIONS for name in names)

	def raises_or_logs(self, handler: ast.ExceptHandler) -> bool:
		for node in ast.walk(ast.Module(body=handler.body, type_ignores=[])):
			if isinstance(node, ast.Raise):
				return True

			if isinstance(node, ast.Call) and get_call_name(node) in ("frappe.log_error", "frappe.throw"):
				return True

		return False

	def test_error_log_names_its_record(self):
		breaks = []
		for file in get_tanesw_files():
			for node in ast.walk(file.tree):
				if not (isinstance(node, ast.Call) and get_call_name(node) == "frappe.log_error"):
					continue

				keywords = {keyword.arg for keyword in node.keywords}
				if not {"reference_doctype", "reference_name"} <= keywords:
					breaks.append(file.get_location(node))

		self.assert_no_breaks(breaks, "frappe.log_error without reference_doctype and reference_name")

	def test_permission_and_mandatory_bypass_has_a_reason(self):
		breaks = []
		for file in get_tanesw_files():
			for node in ast.walk(file.tree):
				name = node.arg if isinstance(node, ast.keyword) else getattr(node, "attr", None)
				if name in BYPASS_FLAGS and not file.has_comment_near(self.get_line(node)):
					breaks.append(f"{file.name}:{self.get_line(node)} {name}")

		self.assert_no_breaks(breaks, "Bypass without a comment on the line or the line above")

	def get_line(self, node: ast.AST) -> int:
		return getattr(node, "lineno", None) or getattr(node.value, "lineno", 0)

	def test_whitelisted_methods_name_their_http_method(self):
		breaks = []
		for file in get_tanesw_files():
			for node in ast.walk(file.tree):
				if not isinstance(node, ast.FunctionDef):
					continue

				for decorator in node.decorator_list:
					if self.is_open_whitelist(decorator):
						breaks.append(f"{file.get_location(node)} {node.name}")

		self.assert_no_breaks(breaks, 'Whitelisted method without methods=["GET"] or methods=["POST"]')

	def is_open_whitelist(self, decorator: ast.expr) -> bool:
		"""A whitelist that takes every HTTP method, so a GET could change data"""

		call = decorator if isinstance(decorator, ast.Call) else None
		name = get_call_name(call) if call else ast.unparse(decorator)
		if name != "frappe.whitelist":
			return False

		methods = (
			next((keyword.value for keyword in call.keywords if keyword.arg == "methods"), None)
			if call
			else None
		)
		return not (isinstance(methods, ast.List) and len(methods.elts) == 1)

	def test_whitelisted_methods_check_permissions(self):
		"""A TANeSW role acts with its DocType permissions, never with system-level rights"""

		breaks = []
		for file in get_tanesw_files():
			for node in ast.walk(file.tree):
				if (
					isinstance(node, ast.FunctionDef)
					and self.is_whitelisted(node)
					and not self.checks_permission(node)
				):
					breaks.append(f"{file.get_location(node)} {node.name}")

		self.assert_no_breaks(breaks, "Whitelisted method without a permission check")

	def is_whitelisted(self, function: ast.FunctionDef) -> bool:
		return any("frappe.whitelist" in ast.unparse(decorator) for decorator in function.decorator_list)

	def checks_permission(self, function: ast.FunctionDef) -> bool:
		for node in ast.walk(function):
			if not isinstance(node, ast.Call):
				continue

			name = get_call_name(node)
			if name in PERMISSION_CHECKS or name.endswith((".check_permission", ".check_user_access")):
				return True

		return False

	def test_no_dated_decisions_in_comments(self):
		breaks = [
			f"{file.name}:{line} {text.strip()[:80]}"
			for file in get_tanesw_files()
			for line, text in file.get_comments_and_docstrings()
			if YEAR.search(text)
		]

		self.assert_no_breaks(breaks, "Year in a comment or docstring: say why, not when")

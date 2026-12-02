import sys

import frappe
from frappe.utils import add_to_date, format_datetime, now_datetime

PAUSE_MINUTES = 10


class TANeSWUnreachable(frappe.ValidationError):
	"""TANeSW did not answer (timeout or refused connection) after the retry"""


class TANeSWPaused(frappe.ValidationError):
	"""A background call skipped because TANeSW is paused after an outage"""


class Outage:
	"""Pause background TANeSW calls of one company for PAUSE_MINUTES after TANeSW stops answering

	The pause is one Redis key with an expiry, so the next run after it expires tries again on its own.
	A user's request always tries TANeSW, and any answer lifts the pause.
	"""

	def __init__(self, company: str):
		self.company = company
		self.cache_key = f"tanesw:outage_pause:{company}"

	@property
	def status(self) -> dict | None:
		# expires=True reads Redis, not the per-request copy, so an expired pause is gone at once
		return frappe.cache.get_value(self.cache_key, expires=True)

	@property
	def is_paused(self) -> bool:
		return bool(self.status)

	def pause(self, reason: str):
		"""Start or extend the pause, with one Error Log per new pause instead of one per failed call"""

		current = self.status
		until = add_to_date(now_datetime(), minutes=PAUSE_MINUTES)
		value = {
			"until": str(until),
			"since": (current or {}).get("since") or str(now_datetime()),
			"reason": reason,
		}
		frappe.cache.set_value(self.cache_key, value, expires_in_sec=PAUSE_MINUTES * 60)
		if not current:
			frappe.log_error(
				title=f"TANeSW not responding for {self.company}: background sync paused until "
				f"{format_datetime(until, 'HH:mm')}",
				message=f"Reason: {reason}. Background TANeSW jobs are skipped for {PAUSE_MINUTES} minutes "
				"and then try again. A user's action still tries TANeSW and lifts the pause when it gets an answer.",
				reference_doctype="Company",
				reference_name=self.company,
			)

	def resume(self):
		frappe.cache.delete_value(self.cache_key)

	def guard(self):
		"""Raise TANeSWPaused for background work while paused, before any network call"""

		status = self.status
		if status and getattr(frappe.local, "request", None) is None:
			raise TANeSWPaused(f"TANeSW paused after an outage until {status.get('until')}")


def log_error(
	reference_doctype: str, reference_name: str, title: str | None = None, message: str | None = None
):
	"""frappe.log_error for background jobs, silent for outage failures that the pause logged once"""

	if isinstance(sys.exc_info()[1], TANeSWPaused | TANeSWUnreachable):
		return None

	return frappe.log_error(
		title=title, message=message, reference_doctype=reference_doctype, reference_name=reference_name
	)

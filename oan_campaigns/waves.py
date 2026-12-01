"""Waves: build each Running campaign's queue woreda by woreda, through the connector.

A scheduler run (every ``scheduler_interval_minutes``, default 5) does, for each campaign:

1. Starts an Approved campaign once its start time has come (none set: at once).
2. Skips a campaign that is not Running (Paused stops new queueing only; SMS already
   queued still go), outside its sending hours, or at today's cap of SMS parts.
3. Takes its next woreda (the campaign's own order, ``wave_order``, then the woreda code)
   and reads one page of its people: farmers from the beneficiary API, staff from the DA
   backend (R6). One page is at most ``batch_size`` people.
4. Skips people already invited in this campaign. Records people with no phone as
   No Phone. Queues one SMS for everyone else with ``queue_sms`` (purpose ``broadcast``),
   in English when their language is ``en`` and in Amharic otherwise, ``{bot_link}``
   filled.
5. Saves where the next page starts. A woreda is Done when its last page is read; the
   campaign is Completed when every woreda is Done.

A run that stops at the cap leaves the page cursor where it was: the next run reads the
same page again and skips the people it already invited. Registration events held
outside the sending hours or at the cap are queued first, in arrival order. Phone numbers
and message text are never logged; a held event's phone is the only one kept, and only
until its SMS is queued.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import cint, get_datetime, get_system_timezone, get_time, now_datetime
from oan_messaging_service.api import queue_sms
from oan_messaging_service.sms import clean_mobile, sms_parts

from oan_campaigns import clients, messages
from oan_campaigns.clients import ENGLISH, SETTINGS, Person, UpstreamError, language_of

RECIPIENT = "Campaign Recipient"
WOREDA = "Campaign Woreda"
LAST_RUN_KEY = "oan_campaigns:waves:last_run"
LANGUAGE_CODES = {ENGLISH: "en", clients.AMHARIC: "am"}
LOG_TITLE = "OAN Campaigns waves"


def resolve_language(language: str | None, settings=None) -> str:
	"""Decide the message language at send time, falling back to Settings.default_language."""
	if settings is None:
		settings = frappe.get_cached_doc(SETTINGS)
	fallback = getattr(settings, "default_language", None) or clients.AMHARIC
	return language_of(language, default=fallback) or fallback


def source_reference(campaign: str, woreda_code: str | None, recipient: str) -> str:
	"""``campaign:<campaign>:woreda:<code>:<recipient>``; the prefix lets the OAN Messaging
	staff console filter one campaign's messages. ``none`` when no woreda is known."""
	return f"campaign:{campaign}:woreda:{woreda_code or 'none'}:{recipient}"


# ------------------------------------------------------------------ scheduler entry


def run() -> None:
	"""Scheduler hook (every minute): runs the waves once per configured interval."""
	settings = frappe.get_cached_doc(SETTINGS)
	interval = max(1, cint(settings.scheduler_interval_minutes) or 5)
	now = now_datetime()
	last = frappe.cache.get_value(LAST_RUN_KEY)
	# A few seconds of slack, so a cron minute that fires slightly early still runs.
	if last and now < get_datetime(last) + timedelta(minutes=interval, seconds=-5):
		return
	frappe.cache.set_value(LAST_RUN_KEY, now.isoformat())
	run_once(settings, now)


def run_once(settings=None, now: datetime | None = None) -> dict[str, str]:
	"""One pass over every campaign; returns {campaign: outcome} (for tests and the log)."""
	settings = settings or frappe.get_cached_doc(SETTINGS)
	now = now or now_datetime()
	for name in frappe.get_all(
		"OAN Campaign", filters={"status": "Approved"}, fields=["name", "start_time"], order_by="creation"
	):
		if not name.start_time or get_datetime(name.start_time) <= now:
			frappe.get_doc("OAN Campaign", name.name).mark_running()
			frappe.db.commit()  # nosemgrep -- a scheduler job commits its own work
	clear_held_phones()
	outcomes = {}
	for name in frappe.get_all(
		"OAN Campaign", filters={"status": "Running"}, pluck="name", order_by="creation"
	):
		try:
			outcomes[name] = run_campaign(name, settings, now)
			frappe.db.commit()  # nosemgrep -- one page per campaign, committed with its cursor
		except Exception as exc:
			frappe.db.rollback()
			outcomes[name] = "error"
			# The class only: an exception message could carry upstream data.
			frappe.log_error(title=LOG_TITLE, message=f"{name}: {type(exc).__name__}")
	return outcomes


# ------------------------------------------------------------------ one campaign


def run_campaign(name: str, settings, now: datetime) -> str:
	doc = frappe.get_doc("OAN Campaign", name)
	if doc.status != "Running":
		return "not_running"
	zone = ZoneInfo(settings.time_zone or "Africa/Addis_Ababa")
	local_now = to_zone(now, zone)
	start, end = sending_hours(doc, settings)
	if not inside_hours(local_now.time(), start, end):
		return "outside_hours"
	cap = daily_cap(doc, settings)
	used = parts_used_today(name, local_now, zone)
	if used >= cap:
		return "cap_reached"

	# Registration events held outside the sending hours or at the cap go first.
	held = held_rows(name, cint(settings.batch_size) or 500)
	if held:
		texts = campaign_texts(doc, settings)
		if texts is None:
			frappe.log_error(
				title=LOG_TITLE, message=f"{name}: the message uses {{bot_link}} but no bot link is set"
			)
			return "no_bot_link"
		for row in held:
			text = texts[resolve_language(row.language, settings)]
			if used + text["parts"] > cap:
				return "cap_reached"
			if queue_row(doc, frappe.get_doc(RECIPIENT, row.name), text, now) == "Queued":
				used += text["parts"]

	# Statistics-only rows (registration events outside the plan) are not part of the waves.
	woredas = frappe.get_all(
		WOREDA, filters={"campaign": name, "events_only": 0}, fields=["name", "woreda_code", "state"]
	)
	if not woredas:
		# Nothing planned (an always-on event campaign has no woredas): never completed.
		return "queued" if held else "no_woredas"
	woreda = next_woreda(name)
	if woreda is None:
		doc.mark_completed()
		return "completed"

	texts = campaign_texts(doc, settings)
	if texts is None:
		frappe.log_error(
			title=LOG_TITLE, message=f"{name}: the message uses {{bot_link}} but no bot link is set"
		)
		return "no_bot_link"
	try:
		page = clients.people_client(doc.audience).page(
			woreda.woreda_code, woreda.cursor or None, cint(settings.batch_size) or 500
		)
	except UpstreamError as exc:
		frappe.log_error(title=LOG_TITLE, message=f"{name} {woreda.woreda_code}: {exc.code}")
		return "upstream_error"

	counts = {"targeted": 0, "no_phone": 0, "skipped": 0, "queued": 0}
	refs = [p.reference for p in page.people]
	invited = {
		r.person_reference: r.woreda_code
		for r in frappe.get_all(
			RECIPIENT,
			filters={"campaign": name, "person_reference": ["in", refs or [""]]},
			fields=["person_reference", "woreda_code"],
		)
	}
	stopped = False
	for person in page.people:
		if person.reference in invited:
			# Re-reading a page after a stop at the cap is not a skip: count only people
			# invited elsewhere (another woreda or a registration event).
			if invited[person.reference] != woreda.woreda_code:
				counts["skipped"] += 1
			continue
		text = texts[resolve_language(person.language, settings)]
		if used + text["parts"] > cap:
			stopped = True
			break
		invited[person.reference] = woreda.woreda_code
		counts["targeted"] += 1
		state = invite(doc, person, woreda.woreda_code, text, now=now)
		if state == "Queued":
			used += text["parts"]
			counts["queued"] += 1
		elif state == "No Phone":
			counts["no_phone"] += 1

	row = frappe.get_doc(WOREDA, woreda.name)
	row.flags.counts_writer = True
	for field, value in counts.items():
		row.set(field, cint(row.get(field)) + value)
	if not stopped:
		row.cursor = page.next_cursor
		row.state = "Sending" if page.next_cursor else "Done"
	else:
		row.state = "Sending"
	row.save(ignore_permissions=True)
	if row.state == "Done" and next_woreda(name) is None:
		doc.mark_completed()
		return "completed"
	return "cap_reached" if stopped else "queued"


def invite(
	doc,
	person: Person,
	woreda_code: str | None,
	text: dict,
	event_id: str | None = None,
	now: datetime | None = None,
	hold: bool = False,
) -> str:
	"""One Campaign Recipient row, and its SMS when the person has a phone. Returns its state.

	The row is written first, so its name goes into the source reference and the
	connector links the OAN Message back to it. ``hold`` (a registration event outside
	the sending hours or at the cap) keeps the row Pending with the phone on it; the
	scheduler queues it later and clears the phone.
	"""
	phone = clean_mobile(person.phone)
	row = frappe.get_doc(
		{
			"doctype": RECIPIENT,
			"campaign": doc.name,
			"woreda_code": woreda_code,
			"person_reference": person.reference,
			"language": person.language,
			"state": "Pending" if phone else "No Phone",
			"event_id": event_id,
			"phone": phone if hold else None,
		}
	).insert(ignore_permissions=True)
	if not phone or hold:
		return row.state
	return queue_row(doc, row, text, now, phone=phone)


def queue_row(doc, row, text: dict, now: datetime | None, phone: str | None = None) -> str:
	"""Queue the SMS of one Pending row. The phone comes from the caller, or from the row
	(a held event), and is cleared from the row once the SMS is queued."""
	phone = phone or row.phone
	message = queue_sms(
		recipient=phone,
		text=text["text"],
		purpose="broadcast",
		source_reference=source_reference(doc.name, row.woreda_code, row.name),
		reference_doctype=RECIPIENT,
		reference_name=row.name,
		event="campaign",
		language=LANGUAGE_CODES[resolve_language(row.language)],
		max_parts=cint(doc.max_parts) or 1,
	)
	if message:
		row.db_set(
			{
				"state": "Queued",
				"oan_message": message,
				"sms_parts": text["parts"],
				"queued_at": now or now_datetime(),
				"phone": None,
			}
		)
	# None: the connector logged why (disabled, invalid, failed). The row stays Pending; a
	# held row keeps its phone and is tried again on the next run.
	return row.state


def held_rows(campaign: str, limit: int) -> list:
	"""Pending rows that still hold a phone (registration events not yet queued), oldest first."""
	return frappe.get_all(
		RECIPIENT,
		filters={"campaign": campaign, "state": "Pending", "phone": ["is", "set"]},
		fields=["name", "language"],
		order_by="creation asc",
		limit=limit,
	)


def clear_held_phones() -> None:
	"""A campaign that will never queue again keeps no phone: Cancelled or Completed."""
	for name in frappe.get_all(
		"OAN Campaign", filters={"status": ["in", ["Cancelled", "Completed"]]}, pluck="name"
	):
		for row in frappe.get_all(
			RECIPIENT, filters={"campaign": name, "phone": ["is", "set"]}, pluck="name"
		):
			frappe.db.set_value(RECIPIENT, row, "phone", None, update_modified=False)


def may_queue_now(doc, settings, parts: int, now: datetime) -> bool:
	"""Inside the sending hours and still under today's cap with ``parts`` more."""
	zone = ZoneInfo(settings.time_zone or "Africa/Addis_Ababa")
	local_now = to_zone(now, zone)
	if not inside_hours(local_now.time(), *sending_hours(doc, settings)):
		return False
	return parts_used_today(doc.name, local_now, zone) + parts <= daily_cap(doc, settings)


# ------------------------------------------------------------------ helpers


def campaign_texts(doc, settings) -> dict[str, dict] | None:
	"""{language: {"text", "parts"}} with the bot link filled; None when a message needs a
	bot link and neither the campaign nor the settings has one."""
	link = (doc.bot_link or "").strip() or (settings.bot_link or "").strip()
	out = {}
	for language, field in messages.LANGUAGES:
		raw = doc.get(field) or ""
		if messages.PLACEHOLDER in raw and not link:
			return None
		text = messages.fill(raw, link)
		out[language] = {"text": text, "parts": sms_parts(text)}
	return out


def next_woreda(campaign: str):
	"""The first woreda not Done, in the campaign's order: wave_order (unset last), then code."""
	rows = frappe.get_all(
		WOREDA,
		filters={"campaign": campaign, "state": ["!=", "Done"], "events_only": 0},
		fields=["name", "woreda_code", "wave_order", "cursor", "state"],
	)
	if not rows:
		return None
	return min(rows, key=lambda r: (cint(r.wave_order) or 10**9, r.woreda_code))


def daily_cap(doc, settings) -> int:
	return cint(doc.daily_cap) or cint(settings.daily_cap) or 20000


def sending_hours(doc, settings) -> tuple[time, time]:
	"""The campaign's own hours when it sets both ends, else the settings' hours."""
	if doc.sending_from and doc.sending_to:
		return get_time(doc.sending_from), get_time(doc.sending_to)
	return get_time(settings.sending_from or "08:00:00"), get_time(settings.sending_to or "20:00:00")


def inside_hours(now: time, start: time, end: time) -> bool:
	"""``start`` <= now < ``end``; a window past midnight (22:00 to 06:00) works too."""
	if start < end:
		return start <= now < end
	return now >= start or now < end


def to_zone(moment: datetime, zone: ZoneInfo) -> datetime:
	"""A naive system-time datetime (Frappe's) in ``zone``."""
	return moment.replace(tzinfo=ZoneInfo(get_system_timezone())).astimezone(zone)


def parts_used_today(campaign: str, local_now: datetime, zone: ZoneInfo) -> int:
	"""SMS parts the campaign queued since local midnight in ``zone`` (the cap's day)."""
	midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
	since = midnight.astimezone(ZoneInfo(get_system_timezone())).replace(tzinfo=None)
	used = frappe.db.sql(
		"""select coalesce(sum(sms_parts), 0) from `tabCampaign Recipient`
		where campaign = %s and coalesce(oan_message, '') != '' and queued_at >= %s""",
		(campaign, since),
	)
	return cint(used[0][0]) if used else 0

"""Campaign statistics: counts by woreda, retries, failures by gateway code, linked counts
and sponsor usage, rolled up every 15 minutes from the app's own rows and the connector's
outbox (``OAN Message``). Nothing here sends anything, and nothing stores a phone number
or a message text.

Counts per woreda (``Campaign Woreda``):

* targeted: people of the woreda the campaign reached (a Campaign Recipient row each);
* no phone; skipped (kept as the waves counted it: invited elsewhere);
* queued: handed to the connector; sent: OAN status ``sent`` or ``delivered``;
* delivered; failed (OAN status ``failed``, or refused by OAN: outbox state ``rejected`` or
  ``conflict``); expired;
* retried messages (more than one attempt) and retry attempts (attempts after the first);
* failures by gateway code (``oan_failure_code``, ``oan_provider_status``; a refusal by OAN
  counts under its ``error_code``);
* linked (invitation campaigns only): new bot links in the woreda since the campaign
  started, from Bot Services ``GET /links/counts``.

Invitations from registration events whose woreda is not in the plan are counted on a
statistics-only row (``events_only``), which the waves never read. An event without a
woreda is counted under ``NONE``.

Sponsor usage (``Campaign Usage``): per month (Africa/Addis_Ababa), sponsor and campaign,
the SMS parts sent and the SMS parts delivered. Both are kept: the charge basis is not
decided.
"""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import date, datetime
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import cint, get_datetime, get_system_timezone, getdate, now_datetime

from oan_campaigns import clients
from oan_campaigns.clients import SETTINGS, UpstreamError

WOREDA_ROW = "Campaign Woreda"
USAGE = "Campaign Usage"
NO_WOREDA = "NONE"
READ_ROLES = ("Campaign Manager", "Campaign Approver", "Campaign Viewer", "System Manager")
SENT = ("sent", "delivered")
REFUSED_STATES = ("rejected", "conflict")
LOG_TITLE = "OAN Campaigns statistics"
# Rolled up from the outbox; skipped and linked come from elsewhere (waves, Bot Services).
ROLLED = (
	"targeted",
	"no_phone",
	"queued",
	"sent",
	"delivered",
	"failed",
	"expired",
	"retried_messages",
	"retry_attempts",
)
TABLE_FIELDS = ("skipped", *ROLLED, "linked")
STATES_TO_ROLL = ("Running", "Paused", "Completed", "Cancelled")


# ------------------------------------------------------------------ roll-up


def run_rollup() -> None:
	"""Scheduler (every 15 minutes): every campaign that has sent anything."""
	now = now_datetime()
	for name in frappe.get_all("OAN Campaign", filters={"status": ["in", STATES_TO_ROLL]}, pluck="name"):
		try:
			rollup_campaign(name, now)
			frappe.db.commit()  # nosemgrep -- one campaign's counts are committed together
		except Exception as exc:
			frappe.db.rollback()
			frappe.log_error(title=LOG_TITLE, message=f"{name}: {type(exc).__name__}")


def rollup_campaign(name: str, now: datetime | None = None) -> None:
	now = now or now_datetime()
	doc = frappe.get_doc("OAN Campaign", name)
	recipients = frappe.db.sql(
		"""select r.woreda_code, r.state, r.oan_message, r.sms_parts, r.queued_at,
			m.state as outbox_state, m.oan_status, m.attempts, m.oan_failure_code,
			m.oan_provider_status, m.error_code
		from `tabCampaign Recipient` r
		left join `tabOAN Message` m on m.name = r.oan_message
		where r.campaign = %s""",
		(name,),
		as_dict=True,
	)
	counts: dict[str, dict] = defaultdict(lambda: dict.fromkeys(ROLLED, 0))
	failures: dict[str, dict[tuple[str, str], int]] = defaultdict(lambda: defaultdict(int))
	for r in recipients:
		code = r.woreda_code or NO_WOREDA
		c = counts[code]
		c["targeted"] += 1
		if r.state == "No Phone":
			c["no_phone"] += 1
		if not r.oan_message:
			continue
		c["queued"] += 1
		status = (r.oan_status or "").lower()
		attempts = cint(r.attempts)
		if attempts > 1:
			c["retried_messages"] += 1
			c["retry_attempts"] += attempts - 1
		if status in SENT:
			c["sent"] += 1
		if status == "delivered":
			c["delivered"] += 1
		elif status == "expired":
			c["expired"] += 1
		elif status == "failed" or r.outbox_state in REFUSED_STATES:
			c["failed"] += 1
			key = (r.oan_failure_code or r.error_code or "", r.oan_provider_status or "")
			failures[code][key] += 1

	linked = linked_counts(doc)
	rows = {
		r.woreda_code: r.name
		for r in frappe.get_all(WOREDA_ROW, filters={"campaign": name}, fields=["name", "woreda_code"])
	}
	for code in set(counts) - set(rows):
		rows[code] = _events_only_row(name, code)
	for code, row_name in rows.items():
		row = frappe.get_doc(WOREDA_ROW, row_name)
		row.flags.counts_writer = True
		row.update(counts.get(code) or dict.fromkeys(ROLLED, 0))
		if linked is not None:
			row.linked = linked.get(code, 0)
		row.rolled_up_on = now
		row.set(
			"failures",
			[
				{"failure_code": code_, "provider_status": provider, "count": n}
				for (code_, provider), n in sorted(failures.get(code, {}).items())
			],
		)
		row.save(ignore_permissions=True)
	_rollup_usage(doc, recipients)


def _events_only_row(campaign: str, code: str) -> str:
	zone = region = None
	if code != NO_WOREDA and frappe.db.exists("OAN Area", code):
		zone = frappe.db.get_value("OAN Area", code, "parent_oan_area")
		region = frappe.db.get_value("OAN Area", zone, "parent_oan_area") if zone else None
	row = frappe.get_doc(
		{
			"doctype": WOREDA_ROW,
			"campaign": campaign,
			"woreda_code": code,
			"zone": zone,
			"region": region,
			"state": "Done",
			"events_only": 1,
		}
	)
	row.flags.from_plan = True
	row.insert(ignore_permissions=True)
	return row.name


def linked_counts(doc) -> dict[str, int] | None:
	"""{woreda: new links} for an invitation campaign; None when it does not apply (an
	announcement, no audience Bot Services counts, no URL, or Bot Services unavailable)."""
	if doc.purpose != "Invitation" or doc.audience not in ("Farmers", "Staff"):
		return None
	if not frappe.get_cached_doc(SETTINGS).bot_services_url:
		return None
	since = campaign_start(doc)
	if not since:
		return None
	key = "farmer_links" if doc.audience == "Farmers" else "staff_links"
	try:
		counts = clients.bot_services_client().counts(since.isoformat())
	except UpstreamError as exc:
		frappe.log_error(title=LOG_TITLE, message=f"{doc.name} linked counts: {exc.code}")
		return None  # the stored counts stay as they were
	return {code: n[key] for code, n in counts.items()}


def campaign_start(doc) -> date | None:
	"""The day the campaign started (East Africa Time): its start time, else its approval."""
	moment = doc.start_time or doc.approved_on
	return _local(get_datetime(moment)).date() if moment else None


def _rollup_usage(doc, recipients) -> None:
	"""SMS parts sent and delivered per month (by the day the SMS was queued)."""
	months: dict[date, list[int]] = defaultdict(lambda: [0, 0])
	for r in recipients:
		if not r.oan_message or not r.queued_at:
			continue
		status = (r.oan_status or "").lower()
		month = _local(get_datetime(r.queued_at)).date().replace(day=1)
		if status in SENT:
			months[month][0] += cint(r.sms_parts)
		if status == "delivered":
			months[month][1] += cint(r.sms_parts)
	for month, (sent, delivered) in months.items():
		name = frappe.db.get_value(USAGE, {"campaign": doc.name, "month": month})
		values = {"parts_sent": sent, "parts_delivered": delivered, "sponsor": doc.sponsor}
		if name:
			frappe.db.set_value(USAGE, name, values)
		else:
			frappe.get_doc({"doctype": USAGE, "campaign": doc.name, "month": month, **values}).insert(
				ignore_permissions=True
			)


def _local(moment: datetime) -> datetime:
	zone = ZoneInfo(frappe.get_cached_doc(SETTINGS).time_zone or "Africa/Addis_Ababa")
	return moment.replace(tzinfo=ZoneInfo(get_system_timezone())).astimezone(zone)


# ------------------------------------------------------------------ campaign page


def _check_read(campaign: str | None = None) -> None:
	if not set(READ_ROLES) & set(frappe.get_roles()):
		frappe.throw(_("You need a campaign role to see statistics."), frappe.PermissionError)
	if campaign and not frappe.db.exists("OAN Campaign", campaign):
		frappe.throw(_("Campaign {0} not found.").format(campaign), frappe.DoesNotExistError)


def _as_list(value) -> list[str]:
	if not value:
		return []
	if isinstance(value, str):
		value = frappe.parse_json(value) if value.startswith("[") else value.split(",")
	return [str(v).strip() for v in value if str(v).strip()]


def selected_rows(campaign: str, region=None, zones=None, woredas=None) -> list[dict]:
	"""The campaign's woreda rows inside the filters: the chosen woredas, else the woredas
	of the chosen zones, else of the region, else every row (the whole campaign)."""
	zones, woredas = _as_list(zones), _as_list(woredas)
	rows = frappe.get_all(
		WOREDA_ROW,
		filters={"campaign": campaign},
		fields=[
			"name",
			"woreda_code",
			"zone",
			"region",
			"wave_order",
			"state",
			"events_only",
			"rolled_up_on",
			*TABLE_FIELDS,
		],
		order_by="events_only asc, wave_order asc, woreda_code asc",
	)
	if woredas:
		return [r for r in rows if r.woreda_code in woredas]
	if zones:
		return [r for r in rows if r.zone in zones]
	if region:
		return [r for r in rows if r.region == region]
	return rows


@frappe.whitelist()
def get_statistics(
	campaign: str,
	region: str | None = None,
	zones: list | str | None = None,
	woredas: list | str | None = None,
) -> dict:
	"""Everything the campaign page shows, for the filtered areas."""
	_check_read(campaign)
	doc = frappe.get_doc("OAN Campaign", campaign)
	rows = selected_rows(campaign, region, zones, woredas)
	show_linked = doc.purpose == "Invitation"
	names = {r.woreda_code: _area_name(r.woreda_code) for r in rows}
	table = []
	for r in rows:
		line = {
			"woreda_code": r.woreda_code,
			"woreda": names[r.woreda_code],
			"zone": r.zone,
			"state": r.state,
		}
		line.update({f: cint(r.get(f)) for f in TABLE_FIELDS if show_linked or f != "linked"})
		table.append(line)
	totals = {f: sum(cint(r.get(f)) for r in rows) for f in TABLE_FIELDS if show_linked or f != "linked"}
	failures: dict[tuple[str, str], int] = defaultdict(int)
	for f in frappe.get_all(
		"Campaign Woreda Failure",
		filters={"parenttype": WOREDA_ROW, "parent": ["in", [r.name for r in rows] or [""]]},
		fields=["failure_code", "provider_status", "count"],
	):
		failures[(f.failure_code or "", f.provider_status or "")] += cint(f.count)
	return {
		"campaign": campaign,
		"purpose": doc.purpose,
		"show_linked": show_linked,
		"columns": [f for f in TABLE_FIELDS if show_linked or f != "linked"],
		"rows": table,
		"totals": totals,
		"failures": [
			{"failure_code": c, "provider_status": p, "count": n}
			for (c, p), n in sorted(failures.items(), key=lambda kv: -kv[1])
		],
		"daily": daily(campaign, [r.woreda_code for r in rows]),
		"rolled_up_on": max((r.get("rolled_up_on") or "" for r in rows), default="") or None,
	}


def daily(campaign: str, woreda_codes: list[str]) -> list[dict]:
	"""Per day the SMS were queued (East Africa Time): queued and delivered."""
	if not woreda_codes:
		return []
	codes = [c for c in woreda_codes if c != NO_WOREDA]
	rows = frappe.db.sql(
		"""select r.queued_at, m.oan_status from `tabCampaign Recipient` r
		left join `tabOAN Message` m on m.name = r.oan_message
		where r.campaign = %(campaign)s and coalesce(r.oan_message, '') != ''
		and (r.woreda_code in %(codes)s or (%(none)s = 1 and coalesce(r.woreda_code, '') = ''))""",
		{"campaign": campaign, "codes": tuple(codes) or ("",), "none": 1 if NO_WOREDA in woreda_codes else 0},
		as_dict=True,
	)
	days: dict[str, list[int]] = defaultdict(lambda: [0, 0])
	for r in rows:
		if not r.queued_at:
			continue
		day = _local(get_datetime(r.queued_at)).date().isoformat()
		days[day][0] += 1
		if (r.oan_status or "").lower() == "delivered":
			days[day][1] += 1
	return [{"day": d, "queued": q, "delivered": dl} for d, (q, dl) in sorted(days.items())]


def _area_name(code: str) -> str:
	if code == NO_WOREDA:
		return _("No woreda")
	return frappe.db.get_value("OAN Area", code, "area_name") or code


# ------------------------------------------------------------------ usage


@frappe.whitelist()
def get_usage(
	month_from: str | None = None,
	month_to: str | None = None,
	sponsor: str | None = None,
	campaign: str | None = None,
) -> list[dict]:
	"""SMS parts sent and delivered per month, sponsor and campaign."""
	_check_read()
	filters = {}
	if month_from or month_to:
		start = getdate(month_from).replace(day=1) if month_from else date(1900, 1, 1)
		end = getdate(month_to).replace(day=1) if month_to else date(9999, 12, 1)
		filters["month"] = ["between", [start, end]]
	if sponsor:
		filters["sponsor"] = sponsor
	if campaign:
		filters["campaign"] = campaign
	return frappe.get_all(
		USAGE,
		filters=filters,
		fields=["month", "sponsor", "campaign", "parts_sent", "parts_delivered"],
		order_by="month asc, sponsor asc, campaign asc",
	)


# ------------------------------------------------------------------ CSV


@frappe.whitelist()
def export_woredas(
	campaign: str,
	region: str | None = None,
	zones: list | str | None = None,
	woredas: list | str | None = None,
) -> None:
	"""The filtered woreda table as CSV (Viewers may export)."""
	data = get_statistics(campaign, region, zones, woredas)
	header = ["woreda_code", "woreda", "zone", "state", *data["columns"]]
	lines = [[row.get(h, "") for h in header] for row in data["rows"]]
	lines.append(["TOTAL", "", "", "", *[data["totals"][c] for c in data["columns"]]])
	_download(f"{campaign}-woredas.csv", header, lines)


@frappe.whitelist()
def export_usage(
	month_from: str | None = None,
	month_to: str | None = None,
	sponsor: str | None = None,
	campaign: str | None = None,
) -> None:
	"""Sponsor usage as CSV (Viewers may export)."""
	rows = get_usage(month_from, month_to, sponsor, campaign)
	header = ["month", "sponsor", "campaign", "parts_sent", "parts_delivered"]
	_download("campaign-usage.csv", header, [[r.get(h) for h in header] for r in rows])


def to_csv(header: list, lines: list) -> str:
	out = io.StringIO()
	writer = csv.writer(out)
	writer.writerow(header)
	writer.writerows([[_cell(v) for v in line] for line in lines])
	return out.getvalue()


def _cell(value):
	"""A text cell a spreadsheet would read as a formula gets a leading quote (area names
	come from Master Data)."""
	if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
		return "'" + value
	return value


def _download(filename: str, header: list, lines: list) -> None:
	frappe.response["type"] = "download"
	frappe.response["filename"] = filename
	frappe.response["filecontent"] = to_csv(header, lines)

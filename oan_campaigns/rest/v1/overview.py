"""Home analytics across campaigns: the four KPI cards, the delivery breakdown, retries,
failures by gateway code and the daily trend, for the campaigns and areas filtered on Home.

    GET /api/v1/campaign-statistics

Read from the statistics roll-up (Campaign Woreda rows, refreshed every 15 minutes) and the
usage table, so it costs no outbox scan beyond the daily trend.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import cint, getdate, now_datetime
from oan_auth_service.api.utils import (
	api_doc,
	handle_api_errors,
	success_response,
	validate_request,
)
from pydantic import Field

from oan_campaigns import statistics
from oan_campaigns.rest.v1._common import TIER_READ, Body, Text, route
from oan_campaigns.rest.v1.campaigns import DOCTYPE, TARGET_AREA, _statuses, campaign_filters

BREAKDOWN = ("targeted", "no_phone", "skipped", "queued", "sent", "delivered", "failed", "expired")
TREND_DAYS = 14


class OverviewQuery(Body):
	search: Text | None = Field(None, max_length=140)
	status: Text | None = Field(None, description="One status or several, comma separated")
	purpose: str | None = Field(None, max_length=20)
	audience: str | None = Field(None, max_length=20)
	sponsor: Text | None = Field(None, max_length=140)
	region: Text | None = Field(None, max_length=32)
	zones: Text | None = Field(None, description="Zone codes, comma separated")
	woredas: Text | None = Field(None, description="Woreda codes, comma separated")


def _rate(part: int, whole: int) -> float | None:
	return round(part / whole, 4) if whole else None


def _empty() -> dict:
	return {
		"campaigns": 0,
		"kpis": {
			"active_campaigns": 0,
			"sms_delivered_this_month": 0,
			"failure_rate": None,
			"new_bot_links": 0,
		},
		"breakdown": dict.fromkeys(BREAKDOWN, 0),
		"retries": {"messages_retried": 0, "retried_share": None, "total_attempts": 0},
		"failures": [],
		"daily": [],
	}


@route("/campaign-statistics", methods=("GET",), summary="Home analytics", tier=TIER_READ)
@handle_api_errors
@validate_request(OverviewQuery)
@api_doc(
	summary="Home analytics",
	description="For the campaigns and areas filtered on Home (the same filters as the list): "
	+ "active campaigns (Running), SMS parts delivered this month, failure rate (failed / "
	+ "queued), new bot links (invitation campaigns only), the delivery breakdown, retries, "
	+ "failures by gateway code and the last 14 days of queued and delivered SMS. Area "
	+ "filters keep only the woredas inside them.",
	tags=["Campaigns"],
)
def get_overview(**kwargs):
	frappe.has_permission("OAN Campaign", "read", throw=True)
	query = OverviewQuery(**kwargs)
	filters, or_filters = campaign_filters(query)
	if filters is None:
		return success_response(data=_empty(), message=_("Statistics retrieved"))
	statuses = _statuses(query.status)
	if statuses:
		filters["status"] = ["in", statuses]
	campaigns = frappe.get_list(
		DOCTYPE,
		filters=filters,
		or_filters=or_filters,
		fields=["name", "status", "purpose"],
		limit_page_length=0,
	)
	if not campaigns:
		return success_response(data=_empty(), message=_("Statistics retrieved"))
	names = [c.name for c in campaigns]
	invitations = {c.name for c in campaigns if c.purpose == "Invitation"}

	where: dict = {"campaign": ["in", names]}
	zones, woredas = (
		[z for z in (query.zones or "").split(",") if z.strip()],
		[w for w in (query.woredas or "").split(",") if w.strip()],
	)
	if woredas:
		where["area_code"] = ["in", [w.strip() for w in woredas]]
	elif zones:
		where["zone"] = ["in", [z.strip() for z in zones]]
	elif query.region:
		where["region"] = query.region
	rows = frappe.get_all(
		TARGET_AREA, filters=where, fields=["name", "campaign", "area_code", *statistics.TABLE_FIELDS]
	)

	breakdown = {f: sum(cint(r.get(f)) for r in rows) for f in BREAKDOWN}
	retried = sum(cint(r.retried_messages) for r in rows)
	failures: dict[tuple[str, str], int] = defaultdict(int)
	if rows:
		for f in frappe.get_all(
			"Campaign Area Failure",
			filters={"parenttype": TARGET_AREA, "parent": ["in", [r.name for r in rows]]},
			fields=["failure_code", "provider_status", "count"],
		):
			failures[(f.failure_code or "", f.provider_status or "")] += cint(f.count)

	month = getdate(now_datetime()).replace(day=1)
	delivered_this_month = sum(
		cint(u.parts_delivered)
		for u in frappe.get_all(
			statistics.USAGE, filters={"campaign": ["in", names], "month": month}, fields=["parts_delivered"]
		)
	)

	since = (getdate(now_datetime()) - timedelta(days=TREND_DAYS - 1)).isoformat()
	by_day: dict[str, list[int]] = defaultdict(lambda: [0, 0])
	codes_by_campaign: dict[str, list[str]] = defaultdict(list)
	for r in rows:
		codes_by_campaign[r.campaign].append(r.area_code)
	for campaign, codes in codes_by_campaign.items():
		for day in statistics.daily(campaign, codes):
			if day["day"] >= since:
				by_day[day["day"]][0] += day["queued"]
				by_day[day["day"]][1] += day["delivered"]

	data = {
		"campaigns": len(names),
		"kpis": {
			"active_campaigns": sum(1 for c in campaigns if c.status == "Running"),
			"sms_delivered_this_month": delivered_this_month,
			"failure_rate": _rate(breakdown["failed"], breakdown["queued"]),
			"new_bot_links": sum(cint(r.linked) for r in rows if r.campaign in invitations),
		},
		"breakdown": breakdown,
		"retries": {
			"messages_retried": retried,
			"retried_share": _rate(retried, breakdown["queued"]),
			"total_attempts": sum(cint(r.retry_attempts) for r in rows),
		},
		"failures": [
			{"failure_code": c, "provider_status": p, "count": n}
			for (c, p), n in sorted(failures.items(), key=lambda kv: -kv[1])
		],
		"daily": [{"day": d, "queued": q, "delivered": dl} for d, (q, dl) in sorted(by_day.items())],
	}
	return success_response(data=data, message=_("Statistics retrieved"))

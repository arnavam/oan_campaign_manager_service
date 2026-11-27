"""Usage: SMS parts sent and delivered per month, client (sponsor) and campaign.

    GET /api/v1/campaign-usage

Counted from the statistics roll-up (Campaign Usage). It is what a client may be charged on
later; pricing is not part of this app yet.
"""

from __future__ import annotations

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import cint
from oan_auth_service.api.utils import (
	api_doc,
	handle_api_errors,
	require_role,
	success_response,
	validate_request,
)
from pydantic import Field

from oan_campaigns import statistics
from oan_campaigns.rest.v1._common import READ_ROLES, TIER_READ, Body, Text, route, text


class UsageQuery(Body):
	month_from: Text | None = Field(None, description="First month, YYYY-MM or a date in it")
	month_to: Text | None = Field(None, description="Last month, YYYY-MM or a date in it")
	sponsor: Text | None = Field(None, max_length=140, description="One client; all when empty")
	campaign: Text | None = Field(None, max_length=140, description="One campaign; all when empty")


def _month(value: str | None) -> str | None:
	if value and len(value) == 7:  # YYYY-MM
		return f"{value}-01"
	return value


def _rate(sent: int, delivered: int) -> float | None:
	return round(delivered / sent, 4) if sent else None


@route("/campaign-usage", methods=("GET",), summary="Usage", tier=TIER_READ)
@handle_api_errors
@require_role(READ_ROLES)
@validate_request(UsageQuery)
@api_doc(
	summary="Usage",
	description="Rows per month, client and campaign; a monthly series for the chart; totals. "
	+ "`delivery_rate` is delivered / sent (null when nothing was sent).",
	tags=["Usage"],
)
def get_usage(**kwargs):
	month_from = kwargs["month_from"]
	month_to = kwargs["month_to"]
	sponsor = kwargs["sponsor"]
	campaign = kwargs["campaign"]
	rows = statistics.get_usage(_month(month_from), _month(month_to), sponsor, campaign)
	names = dict(
		frappe.get_all(
			"OAN Campaign",
			filters={"name": ["in", list({r.campaign for r in rows if r.campaign}) or [""]]},
			fields=["name", "campaign_name"],
			as_list=True,
		)
	)
	monthly: dict[str, list[int]] = defaultdict(lambda: [0, 0])
	lines = []
	for r in rows:
		sent, delivered = cint(r.parts_sent), cint(r.parts_delivered)
		month = text(r.month)[:7] if r.month else None
		monthly[month][0] += sent
		monthly[month][1] += delivered
		lines.append(
			{
				"month": month,
				"sponsor": r.sponsor,
				"campaign": r.campaign,
				"campaign_name": names.get(r.campaign),
				"parts_sent": sent,
				"parts_delivered": delivered,
				"delivery_rate": _rate(sent, delivered),
			}
		)
	total_sent = sum(line["parts_sent"] for line in lines)
	total_delivered = sum(line["parts_delivered"] for line in lines)
	return success_response(
		data={
			"rows": lines,
			"monthly": [
				{"month": m, "parts_sent": s, "parts_delivered": d}
				for m, (s, d) in sorted(monthly.items(), key=lambda kv: kv[0] or "")
			],
			"totals": {
				"parts_sent": total_sent,
				"parts_delivered": total_delivered,
				"delivery_rate": _rate(total_sent, total_delivered),
			},
		},
		message=_("Usage retrieved"),
	)

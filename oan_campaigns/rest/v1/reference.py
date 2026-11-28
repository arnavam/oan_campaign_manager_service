"""Reference data and helpers the screens share.

GET  /api/v1/campaigns/health              public health check
GET  /api/v1/campaign-areas                Region, Zone and Woreda pickers and filters
GET  /api/v1/campaign-areas/sync           when the areas were last synced
POST /api/v1/campaign-areas/sync           "Sync now" (Campaign Manager)
GET  /api/v1/campaign-sponsors             the clients (sponsors) for pickers and filters
POST /api/v1/campaign-messages/count       live character and SMS part count
POST /api/v1/campaign-messages/preview     both messages as a phone shows them
GET  /api/v1/campaign-notifications        the bell: waiting for approval, started, paused, rejected
"""

from __future__ import annotations

from typing import Literal

import frappe
from frappe import _
from frappe.utils import add_to_date, now_datetime
from oan_auth_service.api.utils import (
	api_doc,
	handle_api_errors,
	require_role,
	success_response,
	validate_request,
)
from pydantic import Field

from oan_campaigns import areas, messages
from oan_campaigns.rest.v1._common import (
	APPROVER,
	MANAGER,
	READ_ROLES,
	SYSTEM_MANAGER,
	TIER_PUBLIC,
	TIER_READ,
	TIER_WRITE,
	Body,
	Text,
	iso,
	route,
)

NOTIFICATION_DAYS = 30
NOTIFICATION_LIMIT = 50


class AreaQuery(Body):
	level: Literal["Region", "Zone", "Woreda"]
	parent: Text | None = Field(
		None, max_length=32, description="Region code for zones, zone code for woredas"
	)
	region: Text | None = Field(None, max_length=32, description="Woredas of this region")
	search: Text | None = Field(None, max_length=140)
	include_inactive: bool = False


class MessageText(Body):
	text: str | None = Field(None, max_length=1000)
	bot_link: Text | None = Field(None, max_length=500)


class MessagePair(Body):
	message_en: str | None = Field(None, max_length=1000)
	message_am: str | None = Field(None, max_length=1000)
	bot_link: Text | None = Field(None, max_length=500)


class NoInput(Body):
	pass


@route(  # nosemgrep: frappe-semgrep-rules.rules.security.guest-whitelisted-method
	"/campaigns/health", methods=("GET",), allow_guest=True, summary="Health check", tier=TIER_PUBLIC
)
@handle_api_errors
def get_health():
	"""For uptime monitors; says nothing about any campaign."""
	return success_response(
		data={"status": "healthy", "service": "oan_campaigns", "api_version": "v1"}, message=_("Healthy")
	)


@route("/campaign-areas", methods=("GET",), summary="List areas", tier=TIER_READ)
@handle_api_errors
@require_role(READ_ROLES)
@validate_request(AreaQuery)
@api_doc(
	summary="List areas",
	description="The local area tree synced from Master Data. Zones of a region or woredas of a "
	+ "zone with `parent`; woredas of a region with `region`. Sorted by name.",
	tags=["Areas"],
)
def list_areas(**kwargs):
	level = kwargs["level"]
	parent = kwargs["parent"]
	region = kwargs["region"]
	search = kwargs["search"]
	include_inactive = kwargs["include_inactive"]
	filters: dict = {"level": level}
	if not include_inactive:
		filters["active"] = 1
	if parent:
		filters["parent_oan_area"] = parent
	if region and level == "Woreda":
		zones = frappe.get_all("OAN Area", filters={"level": "Zone", "parent_oan_area": region}, pluck="name")
		filters["parent_oan_area"] = ["in", zones or [""]]
	if search:
		filters["area_name"] = ["like", f"%{search}%"]
	rows = frappe.get_all(
		"OAN Area",
		filters=filters,
		fields=["area_code", "area_name", "level", "parent_oan_area", "active"],
		order_by="area_name asc",
		limit_page_length=0,
	)
	return success_response(
		data={
			"areas": [
				{
					"code": r.area_code,
					"name": r.area_name,
					"level": r.level,
					"parent": r.parent_oan_area,
					"active": bool(r.active),
				}
				for r in rows
			]
		},
		message=_("Areas retrieved"),
	)


@route("/campaign-areas/sync", methods=("GET",), summary="Last area sync", tier=TIER_READ)
@handle_api_errors
@require_role(READ_ROLES)
@api_doc(summary="When the areas were last synced", tags=["Areas"])
def get_area_sync():
	last = areas.last_sync()
	return success_response(
		data={"synced_on": iso(last["synced_on"]), "summary": last["summary"]}, message=_("Last sync")
	)


@route("/campaign-areas/sync", methods=("POST",), status=202, summary="Sync the areas now", tier=TIER_WRITE)
@handle_api_errors
@require_role([MANAGER, SYSTEM_MANAGER])
@validate_request(NoInput)
@api_doc(
	summary="Sync the areas now",
	description="Queues a sync from Master Data; it runs in the background. Woredas it adds join "
	+ "running campaigns at the end of their plan.",
	tags=["Areas"],
)
def sync_areas(**kwargs):
	return success_response(data=areas.sync_now(), message=_("Sync queued"))


@route("/campaign-sponsors", methods=("GET",), summary="List sponsors", tier=TIER_READ)
@handle_api_errors
@require_role(READ_ROLES)
@api_doc(summary="List sponsors (clients)", tags=["Usage"])
def list_sponsors():
	rows = frappe.get_list(
		"Campaign Sponsor", fields=["name", "sponsor_name", "registry_reference"], order_by="sponsor_name asc"
	)
	return success_response(data={"sponsors": rows}, message=_("Sponsors retrieved"))


@route("/campaign-messages/count", methods=("POST",), summary="Count a message", tier=TIER_READ)
@handle_api_errors
@require_role(READ_ROLES)
@validate_request(MessageText)
@api_doc(
	summary="Count a message",
	description="Characters, encoding and SMS parts, counted as the message will be sent: with "
	+ "{bot_link} filled (a sample link when none is given).",
	tags=["Campaigns"],
)
def count_message(**kwargs):
	text = kwargs["text"]
	bot_link = kwargs["bot_link"]
	return success_response(data=messages.measure(messages.fill(text, bot_link)), message=_("Counted"))


@route("/campaign-messages/preview", methods=("POST",), summary="Preview messages", tier=TIER_READ)
@handle_api_errors
@require_role(READ_ROLES)
@validate_request(MessagePair)
@api_doc(summary="Preview both messages", tags=["Campaigns"])
def preview_messages(**kwargs):
	message_en = kwargs["message_en"]
	message_am = kwargs["message_am"]
	bot_link = kwargs["bot_link"]
	out = {}
	for key, value in (("en", message_en), ("am", message_am)):
		filled = messages.fill(value, bot_link)
		out[key] = {"text": filled, **messages.measure(filled)}
	return success_response(data=out, message=_("Preview"))


@route("/campaign-notifications", methods=("GET",), summary="Notifications", tier=TIER_READ)
@handle_api_errors
@require_role(READ_ROLES)
@api_doc(
	summary="Notifications",
	description="For the bell, newest first, from the last 30 days: `waiting_for_approval` "
	+ "(Campaign Approvers: campaigns made by someone else), and for the maker "
	+ "`started_sending`, `campaign_paused` and `campaign_rejected`. Built from the campaigns' "
	+ "current state; nothing is stored.",
	tags=["Campaigns"],
)
def list_notifications():
	user = frappe.session.user
	roles = set(frappe.get_roles())
	since = add_to_date(now_datetime(), days=-NOTIFICATION_DAYS)
	fields = ["name", "campaign_name", "status", "maker", "modified", "reject_reason"]
	items = []
	if APPROVER in roles:
		for r in frappe.get_list(
			"OAN Campaign",
			filters={"status": "Submitted", "maker": ["!=", user], "modified": [">=", since]},
			fields=fields,
		):
			items.append(_note("waiting_for_approval", r))
	if MANAGER in roles:
		kinds = {"Running": "started_sending", "Paused": "campaign_paused", "Rejected": "campaign_rejected"}
		for r in frappe.get_list(
			"OAN Campaign",
			filters={"status": ["in", list(kinds)], "maker": user, "modified": [">=", since]},
			fields=fields,
		):
			items.append(_note(kinds[r.status], r))
	items.sort(key=lambda n: n["at"] or "", reverse=True)
	return success_response(
		data={"notifications": items[:NOTIFICATION_LIMIT], "days": NOTIFICATION_DAYS},
		message=_("Notifications"),
	)


def _note(kind: str, row) -> dict:
	note = {"kind": kind, "campaign": row.name, "campaign_name": row.campaign_name, "at": iso(row.modified)}
	if kind == "campaign_rejected":
		note["reason"] = row.reject_reason
	return note

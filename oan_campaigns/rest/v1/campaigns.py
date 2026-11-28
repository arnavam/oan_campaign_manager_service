"""Campaigns: the Home list, the editor, the approval modal, the life cycle, statistics, QR.

Handlers stay thin. The rules (maker and checker, what may be edited when, part limits,
the wave plan) live in the `OAN Campaign` controller and its modules, so they hold for the
desk as well as the API. What is here is the request shape and the projection for the
screens.

    GET    /api/v1/campaigns                       Home list (search, filters, pages)
    POST   /api/v1/campaigns                       new draft (Campaign Manager)
    GET    /api/v1/campaigns/<name>                editor and approval modal
    PATCH  /api/v1/campaigns/<name>                save the draft (auto-save too)
    DELETE /api/v1/campaigns/<name>                delete a never-submitted draft
    POST   /api/v1/campaigns/<name>/duplicate      a new draft from this one
    POST   /api/v1/campaigns/<name>/submit         Draft or Rejected to Submitted
    POST   /api/v1/campaigns/<name>/approve        Submitted to Approved (not the maker)
    POST   /api/v1/campaigns/<name>/reject         Submitted to Rejected, with a reason
    POST   /api/v1/campaigns/<name>/pause|resume|cancel
    PUT    /api/v1/campaigns/<name>/woreda-order   the wave order
    GET    /api/v1/campaigns/<name>/statistics     analytics by Region, Zone, Woreda
    GET    /api/v1/campaigns/<name>/qr             tagged bot link and its SVG
    GET    /api/v1/campaigns/<name>/qr/download    PNG or SVG file
"""

from __future__ import annotations

import datetime as dt
from typing import Literal

import frappe
from frappe import _
from frappe.utils import cint
from oan_auth_service.api.utils import (
	PageParams,
	api_doc,
	handle_api_errors,
	page_meta,
	require_role,
	success_response,
	validate_request,
)
from pydantic import Field
from werkzeug.wrappers import Response

from oan_campaigns import messages, qr, statistics, waves
from oan_campaigns.clients import SETTINGS
from oan_campaigns.rest.v1._common import (
	APPROVER,
	MANAGER,
	READ_ROLES,
	TIER_READ,
	TIER_WRITE,
	Body,
	Name,
	NonBlank,
	Text,
	iso,
	route,
	text,
)

DOCTYPE = "OAN Campaign"
WOREDA_ROW = "Campaign Woreda"
STATUSES = ("Draft", "Submitted", "Rejected", "Approved", "Running", "Paused", "Completed", "Cancelled")
EDITABLE = ("Draft", "Rejected")
TOTALS = ("targeted", "queued", "sent", "delivered", "failed")
CONTENT = (
	"campaign_name",
	"purpose",
	"audience",
	"sponsor",
	"bot_link",
	"max_parts",
	"en_template",
	"am_template",
	"message_en",
	"message_am",
	"start_time",
	"daily_cap",
	"sending_from",
	"sending_to",
	"area_region",
)
TAGS = ["Campaigns"]


# ------------------------------------------------------------------ request schemas


class CampaignFields(Body):
	campaign_name: Text | None = Field(None, max_length=140)
	purpose: Literal["Invitation", "Announcement"] | None = None
	audience: Literal["Farmers", "Staff", "Participants"] | None = None
	sponsor: Text | None = Field(None, max_length=140, description="Campaign Sponsor (the client)")
	bot_link: Text | None = Field(None, max_length=500)
	max_parts: int | None = Field(None, ge=1, le=3)
	en_template: Text | None = Field(None, max_length=140)
	am_template: Text | None = Field(None, max_length=140)
	message_en: str | None = Field(None, max_length=1000)
	message_am: str | None = Field(None, max_length=1000)
	start_time: dt.datetime | None = None
	daily_cap: int | None = Field(None, ge=0)
	sending_from: dt.time | None = None
	sending_to: dt.time | None = None
	area_region: Text | None = Field(None, max_length=32, description="Region filter (not a pick)")
	area_zones: list[Name] | None = Field(None, description="Zone codes picked")
	area_woredas: list[Name] | None = Field(None, description="Woreda codes picked")


class CreateCampaign(CampaignFields):
	campaign_name: NonBlank = Field(..., max_length=140)
	purpose: Literal["Invitation", "Announcement"]
	audience: Literal["Farmers", "Staff", "Participants"]


class UpdateCampaign(CampaignFields):
	name: Name


class CampaignRef(Body):
	name: Name


class RejectCampaign(Body):
	name: Name
	reason: NonBlank = Field(..., max_length=1000)


class WoredaOrder(Body):
	name: Name
	codes: list[Name] = Field(..., min_length=1, description="Woreda codes in the new order")


class ListCampaigns(PageParams, Body):
	search: Text | None = Field(None, max_length=140)
	status: Text | None = Field(None, description="One status or several, comma separated")
	purpose: Literal["Invitation", "Announcement"] | None = None
	audience: Literal["Farmers", "Staff", "Participants"] | None = None
	sponsor: Text | None = Field(None, max_length=140)
	mine: bool = Field(False, description="Only campaigns the caller made")
	region: Text | None = Field(None, max_length=32, description="Campaigns with a woreda in this region")
	zones: Text | None = Field(None, description="Zone codes, comma separated")
	woredas: Text | None = Field(None, description="Woreda codes, comma separated")


class StatisticsQuery(Body):
	name: Name
	region: Text | None = Field(None, max_length=32)
	zones: Text | None = Field(None, description="Zone codes, comma separated")
	woredas: Text | None = Field(None, description="Woreda codes, comma separated")


class QrDownload(Body):
	name: Name
	kind: Literal["png", "svg"] = "png"


# ------------------------------------------------------------------ projections


def _settings():
	return frappe.get_cached_doc(SETTINGS)


def _bot_link(doc) -> str | None:
	return (doc.bot_link or "").strip() or (_settings().bot_link or "").strip() or None


def _message(doc, language: str, fieldname: str, template_field: str) -> dict:
	filled = messages.fill(doc.get(fieldname), _bot_link(doc))
	return {
		"language": language,
		"text": doc.get(fieldname) or "",
		"template": doc.get(template_field),
		"preview": filled if doc.get(fieldname) else "",
		**messages.measure(filled if doc.get(fieldname) else ""),
	}


def _area_names(codes) -> dict[str, str]:
	codes = [c for c in codes if c]
	if not codes:
		return {}
	return dict(
		frappe.get_all(
			"OAN Area", filters={"name": ["in", codes]}, fields=["name", "area_name"], as_list=True
		)
	)


def _plan(name: str) -> list[dict]:
	rows = frappe.get_all(
		WOREDA_ROW,
		filters={"campaign": name, "events_only": 0},
		fields=["woreda_code", "zone", "region", "wave_order", "state", "estimated_people", "added_by_sync"],
		order_by="wave_order asc, woreda_code asc",
	)
	names = _area_names({c for r in rows for c in (r.woreda_code, r.zone, r.region)})
	return [
		{
			"woreda_code": r.woreda_code,
			"woreda": names.get(r.woreda_code, r.woreda_code),
			"zone": r.zone,
			"zone_name": names.get(r.zone),
			"region": r.region,
			"region_name": names.get(r.region),
			"wave_order": cint(r.wave_order),
			"state": r.state,
			# Frappe keeps an unset Int as 0; a woreda not counted yet shows "not available".
			"estimated_people": cint(r.estimated_people) or None,
			"added_by_sync": bool(r.added_by_sync),
		}
		for r in rows
	]


def _estimate(doc, plan: list[dict], en: dict, am: dict) -> dict:
	"""The size block of the approval modal. An estimate: woredas not counted yet are left out."""
	people = sum(r["estimated_people"] or 0 for r in plan)
	parts_per_person = max(en["parts"], am["parts"])
	cap = waves.daily_cap(doc, _settings())
	total_parts = people * parts_per_person
	return {
		"woredas_in_plan": len(plan),
		"woredas_not_counted": sum(1 for r in plan if r["estimated_people"] is None),
		"estimated_people": people,
		"sms_parts_per_person": parts_per_person,
		"estimated_sms_parts": total_parts,
		"daily_cap": cap,
		"est_sms_parts_per_day": min(cap, total_parts),
	}


def _actions(doc) -> dict:
	roles = set(frappe.get_roles())
	user = frappe.session.user
	manager, approver = MANAGER in roles, APPROVER in roles
	status = doc.status
	return {
		"can_edit": manager and status in EDITABLE,
		"can_submit": manager and status in EDITABLE,
		"can_approve": approver and status == "Submitted" and user != doc.maker,
		"can_reject": approver and status == "Submitted",
		"cannot_approve_own": approver and status == "Submitted" and user == doc.maker,
		"can_pause": bool(roles & {MANAGER, APPROVER}) and status == "Running",
		"can_resume": bool(roles & {MANAGER, APPROVER}) and status == "Paused",
		"can_cancel": approver and status in ("Approved", "Running", "Paused"),
		"can_delete": manager and status == "Draft" and not doc.ever_submitted,
		"can_duplicate": manager,
		"can_reorder": manager and status in EDITABLE,
	}


def _detail(doc) -> dict:
	en = _message(doc, "English", "message_en", "en_template")
	am = _message(doc, "Amharic", "message_am", "am_template")
	plan = _plan(doc.name)
	return {
		"name": doc.name,
		"campaign_name": doc.campaign_name,
		"status": doc.status,
		"purpose": doc.purpose,
		"audience": doc.audience,
		"sponsor": doc.sponsor,
		"bot_link": doc.bot_link,
		"bot_link_in_use": _bot_link(doc),
		"max_parts": cint(doc.max_parts) or 1,
		"messages": {"en": en, "am": am},
		"start_time": iso(doc.start_time),
		"daily_cap": cint(doc.daily_cap) or None,
		"sending_from": text(doc.sending_from),
		"sending_to": text(doc.sending_to),
		"areas": {
			"region": doc.area_region,
			"zones": [r.zone for r in doc.area_zones or []],
			"woredas": [r.woreda for r in doc.area_woredas or []],
			"note": doc.area_note,
			"order_set_by_hand": bool(doc.woreda_order_custom),
		},
		"plan": plan,
		"estimate": _estimate(doc, plan, en, am),
		"workflow": {
			"maker": doc.maker,
			"submitted_on": iso(doc.modified) if doc.status == "Submitted" else None,
			"approver": doc.approver,
			"approved_on": iso(doc.approved_on),
			"reject_reason": doc.reject_reason,
			"ever_submitted": bool(doc.ever_submitted),
		},
		"actions": _actions(doc),
		"modified": iso(doc.modified),
	}


def _summary(row, totals: dict, picks: dict | None = None) -> dict:
	return {
		"name": row.name,
		"campaign_name": row.campaign_name,
		"status": row.status,
		"purpose": row.purpose,
		"audience": row.audience,
		"sponsor": row.sponsor,
		"maker": row.maker,
		"start_time": iso(row.start_time),
		# A campaign without a start time starts at the first wave run after approval.
		"approved_on": iso(row.get("approved_on")),
		"modified": iso(row.modified),
		"totals": totals,
		"zones": (picks or {}).get("zones", 0),
		"woredas": (picks or {}).get("woredas", 0),
	}


def _get(name: str):
	if not frappe.db.exists(DOCTYPE, name):
		frappe.throw(_("Campaign {0} not found.").format(name), frappe.DoesNotExistError)
	doc = frappe.get_doc(DOCTYPE, name)
	doc.check_permission("read")
	return doc


def _apply(doc, values: dict) -> None:
	"""Content fields and area picks onto the document. Workflow fields are not accepted."""
	for field in CONTENT:
		if field in values:
			value = values[field]
			if isinstance(value, dt.datetime) and value.tzinfo is not None:
				value = _to_system_time(value)
			doc.set(field, value)
	if "area_zones" in values:
		doc.set("area_zones", [{"zone": c} for c in values["area_zones"] or []])
	if "area_woredas" in values:
		doc.set("area_woredas", [{"woreda": c} for c in values["area_woredas"] or []])


def _to_system_time(value: dt.datetime) -> dt.datetime:
	from zoneinfo import ZoneInfo

	from frappe.utils import get_system_timezone

	return value.astimezone(ZoneInfo(get_system_timezone())).replace(tzinfo=None)


def _move(name: str, method: str, *args) -> dict:
	doc = _get(name)
	getattr(doc, method)(*args)
	doc.reload()
	return _detail(doc)


# ------------------------------------------------------------------ list and records


@route("/campaigns", methods=("GET",), summary="List campaigns", tier=TIER_READ)
@handle_api_errors
@require_role(READ_ROLES)
@validate_request(ListCampaigns)
@api_doc(
	summary="List campaigns",
	description="The Home list: newest change first. `search` matches the campaign name or id; "
	+ "`status` takes one status or several, comma separated. Each row carries the campaign's "
	+ "delivery totals from the last statistics roll-up.",
	tags=TAGS,
)
def list_campaigns(**kwargs):
	query = ListCampaigns(**kwargs)
	filters, or_filters = campaign_filters(query)
	if filters is None:
		return success_response(
			data={"campaigns": [], "status_counts": dict.fromkeys(STATUSES, 0)},
			message=_("Campaigns retrieved"),
			pagination=page_meta(0, query.page, query.page_size),
		)
	statuses = _statuses(query.status)
	# The chips count every status inside the other filters.
	counts = dict.fromkeys(STATUSES, 0)
	for status in frappe.get_list(DOCTYPE, filters=filters, or_filters=or_filters, pluck="status"):
		counts[status] = counts.get(status, 0) + 1
	if statuses:
		filters["status"] = ["in", statuses]
	total = sum(counts[s] for s in statuses) if statuses else sum(counts.values())
	rows = frappe.get_list(
		DOCTYPE,
		filters=filters,
		or_filters=or_filters,
		fields=[
			"name",
			"campaign_name",
			"status",
			"purpose",
			"audience",
			"sponsor",
			"maker",
			"start_time",
			"approved_on",
			"modified",
		],
		order_by="modified desc",
		start=query.start,
		page_length=query.page_size,
	)
	names = [r.name for r in rows]
	totals = {name: dict.fromkeys(TOTALS, 0) for name in names}
	picks = {name: {"zones": 0, "woredas": 0} for name in names}
	if rows:
		for w in frappe.get_all(
			WOREDA_ROW, filters={"campaign": ["in", names]}, fields=["campaign", *TOTALS]
		):
			for field in TOTALS:
				totals[w.campaign][field] += cint(w.get(field))
		for child, key in (("Campaign Area Zone", "zones"), ("Campaign Area Woreda", "woredas")):
			for parent in frappe.get_all(
				child, filters={"parenttype": DOCTYPE, "parent": ["in", names]}, pluck="parent"
			):
				picks[parent][key] += 1
	return success_response(
		data={
			"campaigns": [_summary(r, totals[r.name], picks[r.name]) for r in rows],
			"status_counts": counts,
		},
		message=_("Campaigns retrieved"),
		pagination=page_meta(total, query.page, query.page_size),
	)


def _statuses(value: str | None) -> list[str]:
	statuses = [s.strip() for s in (value or "").split(",") if s.strip()]
	unknown = [s for s in statuses if s not in STATUSES]
	if unknown:
		frappe.throw(_("Unknown status: {0}.").format(", ".join(unknown)))
	return statuses


def _codes(value: str | None) -> list[str]:
	return [c.strip() for c in (value or "").split(",") if c.strip()]


def area_campaigns(region=None, zones=None, woredas=None) -> set[str] | None:
	"""Campaigns with a woreda of the plan inside the area filters, or None with no area filter.
	The narrowest filter given wins: woredas, else zones, else the region."""
	zones, woredas = _codes(zones), _codes(woredas)
	if woredas:
		where = {"woreda_code": ["in", woredas]}
	elif zones:
		where = {"zone": ["in", zones]}
	elif region:
		where = {"region": region}
	else:
		return None
	return set(frappe.get_all(WOREDA_ROW, filters=where, pluck="campaign"))


def campaign_filters(query) -> tuple[dict | None, dict | None]:
	"""Filters for the Home list and analytics, except status. None: nothing can match."""
	filters: dict = {}
	for field in ("purpose", "audience", "sponsor"):
		if getattr(query, field, None):
			filters[field] = getattr(query, field)
	if getattr(query, "mine", False):
		filters["maker"] = frappe.session.user
	in_area = area_campaigns(query.region, query.zones, query.woredas)
	if in_area is not None:
		if not in_area:
			return None, None
		filters["name"] = ["in", sorted(in_area)]
	or_filters = None
	if query.search:
		like = f"%{query.search}%"
		or_filters = {"campaign_name": ["like", like], "name": ["like", like]}
	return filters, or_filters


@route("/campaigns", methods=("POST",), status=201, summary="Create a campaign", tier=TIER_WRITE)
@handle_api_errors
@require_role([MANAGER])
@validate_request(CreateCampaign, exclude_unset=True)
@api_doc(
	summary="Create a campaign",
	description="A new Draft made by the caller. Area picks expand to the wave plan.",
	tags=TAGS,
)
def create_campaign(**kwargs):
	doc = frappe.new_doc(DOCTYPE)
	_apply(doc, kwargs)
	doc.insert()
	return success_response(data={"campaign": _detail(doc)}, message=_("Campaign created"))


@route("/campaigns/<name>", methods=("GET",), summary="Get a campaign", tier=TIER_READ)
@handle_api_errors
@require_role(READ_ROLES)
@validate_request(CampaignRef)
@api_doc(
	summary="Get a campaign",
	description="Everything the editor and the approval modal show: messages with their character "
	+ "and SMS part counts, area picks, the wave plan with estimated people, the size estimate, "
	+ "the workflow and what the caller may do now (`actions`).",
	tags=TAGS,
)
def get_campaign(**kwargs):
	name = kwargs["name"]
	return success_response(data={"campaign": _detail(_get(name))}, message=_("Campaign retrieved"))


@route("/campaigns/<name>", methods=("PATCH",), summary="Save a campaign draft", tier=TIER_WRITE)
@handle_api_errors
@require_role([MANAGER])
@validate_request(UpdateCampaign, exclude_unset=True)
@api_doc(
	summary="Save a campaign draft",
	description="Partial update; omitted fields stay. Used for auto-save too. A Submitted, "
	+ "Running, Paused, Completed or Cancelled campaign cannot be edited. Editing an Approved "
	+ "campaign returns it to Draft (it needs a new approval).",
	tags=TAGS,
)
def update_campaign(name: str, **kwargs):
	doc = _get(name)
	if not kwargs:
		frappe.throw(_("No fields to update."))
	_apply(doc, kwargs)
	doc.save()
	doc.reload()
	return success_response(data={"campaign": _detail(doc)}, message=_("Draft saved"))


@route("/campaigns/<name>", methods=("DELETE",), summary="Delete a draft", tier=TIER_WRITE)
@handle_api_errors
@require_role([MANAGER])
@validate_request(CampaignRef)
@api_doc(summary="Delete a draft", description="Only a Draft that was never submitted.", tags=TAGS)
def delete_campaign(**kwargs):
	name = kwargs["name"]
	_get(name)
	frappe.delete_doc(DOCTYPE, name)
	return success_response(data={"name": name}, message=_("Draft deleted"))


@route("/campaigns/<name>/duplicate", methods=("POST",), status=201, summary="Duplicate", tier=TIER_WRITE)
@handle_api_errors
@require_role([MANAGER])
@validate_request(CampaignRef)
@api_doc(summary="Duplicate a campaign", description="A new Draft with this campaign's messages.", tags=TAGS)
def duplicate_campaign(**kwargs):
	name = kwargs["name"]
	new = _get(name).duplicate()
	return success_response(data={"campaign": _detail(frappe.get_doc(DOCTYPE, new))}, message=_("Copy made"))


# ------------------------------------------------------------------ life cycle


def _life_cycle(path: str, method: str, summary: str, description: str, roles: list[str]):
	@route(f"/campaigns/<name>/{path}", methods=("POST",), summary=summary, tier=TIER_WRITE)
	@handle_api_errors
	@require_role(roles)
	@validate_request(CampaignRef)
	@api_doc(summary=summary, description=description, tags=TAGS)
	def endpoint(**kwargs):
		name = kwargs["name"]
		return success_response(data={"campaign": _move(name, method)}, message=_(summary))

	endpoint.__name__ = f"{path}_campaign"
	return endpoint


submit_campaign = _life_cycle(
	"submit",
	"submit_for_approval",
	"Submit for approval",
	"Draft or Rejected to Submitted. Refused if a message is empty, over the allowed SMS parts, "
	+ "or uses {bot_link} with no bot link.",
	[MANAGER],
)
approve_campaign = _life_cycle(
	"approve",
	"approve",
	"Approve",
	"Submitted to Approved. The maker cannot approve their own campaign.",
	[APPROVER],
)
pause_campaign = _life_cycle(
	"pause", "pause", "Pause", "Running to Paused: no new SMS are queued.", [MANAGER, APPROVER]
)
resume_campaign = _life_cycle("resume", "resume", "Resume", "Paused to Running.", [MANAGER, APPROVER])
cancel_campaign = _life_cycle(
	"cancel", "cancel_campaign", "Cancel", "Approved, Running or Paused to Cancelled.", [APPROVER]
)


@route("/campaigns/<name>/reject", methods=("POST",), summary="Reject", tier=TIER_WRITE)
@handle_api_errors
@require_role([APPROVER])
@validate_request(RejectCampaign)
@api_doc(summary="Reject", description="Submitted to Rejected. The reason is shown to the maker.", tags=TAGS)
def reject_campaign(**kwargs):
	name = kwargs["name"]
	reason = kwargs["reason"]
	return success_response(data={"campaign": _move(name, "reject", reason)}, message=_("Campaign rejected"))


@route("/campaigns/<name>/woreda-order", methods=("PUT",), summary="Set the wave order", tier=TIER_WRITE)
@handle_api_errors
@require_role([MANAGER])
@validate_request(WoredaOrder)
@api_doc(
	summary="Set the wave order",
	description="Woreda codes in the new order; woredas of the plan not named follow them.",
	tags=TAGS,
)
def set_woreda_order(**kwargs):
	name = kwargs["name"]
	codes = kwargs["codes"]
	doc = _get(name)
	doc.set_woreda_order(codes)
	doc.reload()
	return success_response(data={"campaign": _detail(doc)}, message=_("Order saved"))


# ------------------------------------------------------------------ statistics and QR


@route("/campaigns/<name>/statistics", methods=("GET",), summary="Campaign statistics", tier=TIER_READ)
@handle_api_errors
@require_role(READ_ROLES)
@validate_request(StatisticsQuery)
@api_doc(
	summary="Campaign statistics",
	description="Delivery counts by woreda for the Region, Zones or Woredas chosen (the whole "
	+ "campaign when none), totals, failures by gateway code and provider status, and SMS "
	+ "queued and delivered per day. `linked` only on invitation campaigns.",
	tags=TAGS,
)
def get_campaign_statistics(**kwargs):
	name = kwargs["name"]
	region = kwargs["region"]
	zones = kwargs["zones"]
	woredas = kwargs["woredas"]
	data = statistics.get_statistics(name, region=region, zones=zones, woredas=woredas)
	return success_response(data={"statistics": data}, message=_("Statistics retrieved"))


@route("/campaigns/<name>/qr", methods=("GET",), summary="QR code", tier=TIER_READ)
@handle_api_errors
@require_role(READ_ROLES)
@validate_request(CampaignRef)
@api_doc(
	summary="QR code",
	description="The bot link tagged with the campaign's audience, and its QR code as SVG.",
	tags=TAGS,
)
def get_qr(**kwargs):
	name = kwargs["name"]
	return success_response(data=qr.qr_preview(name), message=_("QR code"))


@route(
	"/campaigns/<name>/qr/download",
	methods=("GET",),
	summary="Download the QR code",
	tier=TIER_READ,
	response_types=("image/png", "image/svg+xml"),
)
@handle_api_errors
@require_role(READ_ROLES)
@validate_request(QrDownload)
@api_doc(
	summary="Download the QR code",
	description="The QR code of the tagged bot link as a PNG or SVG file. Errors answer in the "
	+ "usual JSON envelope.",
	tags=TAGS,
)
def download_qr(**kwargs):
	name = kwargs["name"]
	kind = kwargs["kind"]
	content = qr.make(qr.campaign_link(_get(name).name), kind)
	# Marks the answer as a file, so the error handler passes it on unchanged.
	frappe.local.response["type"] = "download"
	response = Response(content, status=200, content_type=qr.KINDS[kind])
	response.headers["Content-Disposition"] = f'attachment; filename="{name}-qr.{kind}"'
	return response

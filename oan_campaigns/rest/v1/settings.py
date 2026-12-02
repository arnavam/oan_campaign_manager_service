"""Settings: sending defaults, registration events, people sources, service account.

    GET   /api/v1/campaign-settings
    PATCH /api/v1/campaign-settings

System Manager only, as the settings record itself. Secrets (the service-account client
secret, the Master Data token, the registration event token) are write-only: the answer
says whether each is set, never its value. Sending a secret as an empty string keeps it.
"""

from __future__ import annotations

import datetime as dt
from typing import Literal

import frappe
from frappe import _
from frappe.utils import cint
from oan_auth_service.api.utils import (
	api_doc,
	handle_api_errors,
	success_response,
	validate_request,
)
from pydantic import Field

from oan_campaigns.clients import SETTINGS
from oan_campaigns.rest.v1._common import TIER_READ, TIER_WRITE, Body, Text, iso, route, text

SECRETS = ("keycloak_client_secret", "master_data_token", "event_token")
PLAIN = (
	"beneficiary_base_url",
	"da_base_url",
	"keycloak_token_url",
	"keycloak_client_id",
	"master_data_url",
	"master_data_api",
	"area_code_format",
	"bot_services_url",
	"bot_link",
	"daily_cap",
	"sending_from",
	"sending_to",
	"time_zone",
	"batch_size",
	"scheduler_interval_minutes",
	"http_timeout_seconds",
	"farmers_event_campaign",
	"staff_event_campaign",
	"participants_event_campaign",
)
TAGS = ["Settings"]
Url = Field(None, max_length=500)


class UpdateSettings(Body):
	beneficiary_base_url: Text | None = Url
	da_base_url: Text | None = Url
	keycloak_token_url: Text | None = Url
	keycloak_client_id: Text | None = Field(None, max_length=140)
	keycloak_client_secret: str | None = Field(None, max_length=500)
	master_data_url: Text | None = Url
	master_data_api: Literal["Public catalogue", "Geo API"] | None = None
	master_data_token: str | None = Field(None, max_length=2000)
	area_code_format: Literal["Bare P-code", "Level-prefixed unit id"] | None = None
	bot_services_url: Text | None = Url
	bot_link: Text | None = Url
	daily_cap: int | None = Field(None, ge=1)
	sending_from: dt.time | None = None
	sending_to: dt.time | None = None
	time_zone: Text | None = Field(None, max_length=64)
	batch_size: int | None = Field(None, ge=1, le=500)
	scheduler_interval_minutes: int | None = Field(None, ge=1)
	http_timeout_seconds: int | None = Field(None, ge=1)
	event_token: str | None = Field(None, max_length=500)
	farmers_event_campaign: Text | None = Field(None, max_length=140)
	staff_event_campaign: Text | None = Field(None, max_length=140)
	participants_event_campaign: Text | None = Field(None, max_length=140)


def _data() -> dict:
	doc = frappe.get_single(SETTINGS)
	out = {}
	for field in PLAIN:
		value = doc.get(field)
		if field in ("sending_from", "sending_to"):
			value = text(value)
		elif field in ("daily_cap", "batch_size", "scheduler_interval_minutes", "http_timeout_seconds"):
			value = cint(value) or None
		out[field] = value
	for field in SECRETS:
		out[f"{field}_set"] = bool(doc.get_password(field, raise_exception=False))
	out["areas_last_synced_on"] = iso(doc.areas_last_synced_on)
	out["areas_last_sync_summary"] = doc.areas_last_sync_summary
	out["modified"] = iso(doc.modified)
	return {"settings": out}


@route("/campaign-settings", methods=("GET",), summary="Get the settings", tier=TIER_READ)
@handle_api_errors
@api_doc(summary="Get the settings", description="Secrets show only whether they are set.", tags=TAGS)
def get_settings():
	frappe.has_permission(SETTINGS, "read", throw=True)
	return success_response(data=_data(), message=_("Settings retrieved"))


@route("/campaign-settings", methods=("PATCH",), summary="Update the settings", tier=TIER_WRITE)
@handle_api_errors
@validate_request(UpdateSettings, exclude_unset=True)
@api_doc(
	summary="Update the settings",
	description="Partial update; omitted fields stay. A secret sent as an empty string is kept.",
	tags=TAGS,
)
def update_settings(**kwargs):
	frappe.has_permission(SETTINGS, "write", throw=True)
	if not kwargs:
		frappe.throw(_("No fields to update."))
	doc = frappe.get_single(SETTINGS)
	for field, value in kwargs.items():
		if field in SECRETS and not value:
			continue
		if isinstance(value, dt.time):
			value = value.isoformat()
		doc.set(field, value)
	doc.save()
	return success_response(data=_data(), message=_("Settings saved"))

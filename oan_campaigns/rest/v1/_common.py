"""Shared pieces of the v1 endpoints: roles, request base model, small converters."""

from __future__ import annotations

from typing import Annotated

from oan_auth_service.api.router import prefixed
from oan_auth_service.api.utils import to_tz_aware_iso
from pydantic import BaseModel, ConfigDict, StringConstraints

route = prefixed("/api/v1")

MANAGER = "Campaign Manager"
APPROVER = "Campaign Approver"
VIEWER = "Campaign Viewer"
SYSTEM_MANAGER = "System Manager"
READ_ROLES = [MANAGER, APPROVER, VIEWER, SYSTEM_MANAGER]

# Gateway throttling tiers (the APISIX generator maps each to a rate limit).
TIER_PUBLIC = "public-reference"
TIER_READ = "campaigns-read"
TIER_WRITE = "campaigns-write"

Text = Annotated[str, StringConstraints(strip_whitespace=True)]
NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
# Record names in paths: CAMP-00001, template names, area codes.
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=140)]


class Body(BaseModel):
	"""Refuses unknown fields. For PATCH, use `validate_request(..., exclude_unset=True)`."""

	model_config = ConfigDict(extra="forbid")


def iso(value) -> str | None:
	"""A date-time as the ISO-8601 text with time zone the other OAN services return."""
	return to_tz_aware_iso(value) if value else None


def text(value) -> str | None:
	"""A date or time as text, or None."""
	return str(value) if value not in (None, "") else None

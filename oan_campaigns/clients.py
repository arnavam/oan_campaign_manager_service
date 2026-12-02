"""Read-only clients for the people a campaign reaches.

* Farmers: the beneficiary API, ``GET /api/v1/farmers?level=woreda&code=`` with cursor
  paging (``BENEFICIARY-API-REQUIREMENTS.md`` in the DA broadcast kit).
* Staff: the DA backend, R6 ``GET /staff-by-area`` with page numbers (contract
  ``da-backend.openapi.yaml`` 0.3.0).

Both answer the same ``Page`` of ``Person``: a reference, a phone (or None) and a
language, so the scheduler treats the two audiences the same way. Phone numbers stay in
memory: they are never logged and never stored by this app (the connector stores the
recipient of each SMS and masks it after its retention period). The one exception is a
registration event that waits for the sending hours (see api.py).
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import frappe
import requests

SETTINGS = "OAN Campaigns Settings"
# A token is refreshed this many seconds before it expires.
TOKEN_SKEW_SECONDS = 30
ENGLISH, AMHARIC = "English", "Amharic"


class UpstreamError(Exception):
	"""A people source could not answer. ``code`` is short and safe to log (no personal data)."""

	def __init__(self, code: str):
		super().__init__(code)
		self.code = code


@dataclass(frozen=True)
class Person:
	reference: str  # Farmer ID, or "<register>:<ref>" for staff
	phone: str | None
	language: str  # English or Amharic: English only when the person's language is en


@dataclass(frozen=True)
class Page:
	people: list[Person]
	next_cursor: str | None  # None on the last page


def language_of(code: str | None, default: str | None = None) -> str | None:
	"""Map a language code or name (``en``/``English``, ``am``/``Amharic``); else ``default``."""
	normalized = (code or "").strip().lower()
	if normalized in ("en", "english"):
		return ENGLISH
	if normalized in ("am", "amharic"):
		return AMHARIC
	return default


class TokenSource:
	"""A Keycloak client-credentials token, fetched and refreshed by the app.

	The token is kept in the Frappe cache until shortly before it expires, so one token
	serves every run and worker. Neither the token nor the client secret is ever logged
	or put in an error.
	"""

	def __init__(self, token_url: str, client_id: str, client_secret: str | None, timeout: float):
		if not (token_url and client_id and client_secret):
			raise UpstreamError("token_not_configured")
		self.token_url, self.client_id, self.client_secret = token_url, client_id, client_secret
		self.timeout = timeout

	@property
	def cache_key(self) -> str:
		return f"oan_campaigns:token:{self.token_url}:{self.client_id}"

	def token(self) -> str:
		cached = frappe.cache.get_value(self.cache_key)
		if cached and cached.get("expires_at", 0) - TOKEN_SKEW_SECONDS > time.time():
			return cached["token"]
		return self._fetch()

	def drop(self) -> None:
		frappe.cache.delete_value(self.cache_key)

	def _fetch(self) -> str:
		try:
			response = requests.post(
				self.token_url,
				data={
					"grant_type": "client_credentials",
					"client_id": self.client_id,
					"client_secret": self.client_secret,
				},
				timeout=self.timeout,
			)
		except requests.RequestException:
			raise UpstreamError("token_unreachable") from None
		if response.status_code != 200:
			raise UpstreamError(f"token_http_{response.status_code}")
		try:
			body = response.json()
		except ValueError:
			raise UpstreamError("token_not_json") from None
		token = body.get("access_token") if isinstance(body, dict) else None
		if not isinstance(token, str) or not token:
			raise UpstreamError("token_malformed")
		try:
			lifetime = int(body.get("expires_in") or 60)
		except (TypeError, ValueError):
			lifetime = 60
		expires_at = time.time() + lifetime
		frappe.cache.set_value(
			self.cache_key,
			{"token": token, "expires_at": expires_at},
			expires_in_sec=max(1, lifetime - TOKEN_SKEW_SECONDS),
		)
		return token


class _Client:
	path = ""

	def __init__(self, base_url: str, tokens: TokenSource, timeout: float):
		if not base_url:
			raise UpstreamError("not_configured")
		self.base_url = base_url.rstrip("/")
		self.tokens = tokens
		self.timeout = timeout

	def _get(self, params: dict) -> dict:
		for attempt in (1, 2):
			headers = {"Accept": "application/json", "Authorization": f"Bearer {self.tokens.token()}"}
			try:
				response = requests.get(
					self.base_url + self.path, params=params, headers=headers, timeout=self.timeout
				)
			except requests.RequestException:
				raise UpstreamError("unreachable") from None
			if response.status_code == 401 and attempt == 1:
				self.tokens.drop()  # revoked or expired early: one fresh token, then give up
				continue
			break
		if response.status_code != 200:
			raise UpstreamError(f"http_{response.status_code}")
		try:
			body = response.json()
		except ValueError:
			raise UpstreamError("not_json") from None
		if not isinstance(body, dict):
			raise UpstreamError("malformed")
		return body


class BeneficiaryClient(_Client):
	path = "/api/v1/farmers"
	code_format: str | None = None  # "Level-prefixed unit id" sends <level>-<code> (B-1)

	def page(self, area_code: str, cursor: str | None, page_size: int, level: str = "Woreda") -> Page:
		lvl = (level or "Woreda").lower()
		code = f"{lvl}-{area_code}" if self.code_format == "Level-prefixed unit id" else area_code
		params = {"level": lvl, "code": code, "record_status": "ACTIVE", "page_size": page_size}
		if cursor:
			params["cursor"] = cursor
		body = self._get(params)
		items, nxt = body.get("items"), body.get("next_cursor")
		if not isinstance(items, list) or not (nxt is None or isinstance(nxt, str)):
			raise UpstreamError("malformed")
		people = [
			Person(
				reference=str(row["farmer_id"]),
				phone=row.get("primary_phone") or None,
				language=language_of(row.get("language_spoken")),
			)
			for row in items
			if isinstance(row, dict) and row.get("farmer_id")
		]
		return Page(people, nxt or None)


class StaffClient(_Client):
	path = "/staff-by-area"

	def page(self, area_code: str, cursor: str | None, page_size: int, level: str = "Woreda") -> Page:
		page = int(cursor or 1)
		body = self._get(
			{"level": (level or "Woreda").lower(), "code": area_code, "page": page, "page_size": page_size}
		)
		items, nxt = body.get("items"), body.get("next_page")
		if not isinstance(items, list) or not (nxt is None or isinstance(nxt, int)):
			raise UpstreamError("malformed")
		people = [
			Person(
				# One person may hold records in several registers: the register keeps them apart.
				reference=f"{row.get('register') or 'DA'}:{row['ref']}",
				phone=row.get("mobile") or None,
				language=language_of(row.get("preferred_language")),
			)
			for row in items
			if isinstance(row, dict) and row.get("ref")
		]
		return Page(people, str(nxt) if nxt else None)


def people_client(audience: str):
	"""The client for a campaign's audience, from OAN Campaigns Settings."""
	settings = frappe.get_cached_doc(SETTINGS)
	timeout = float(settings.http_timeout_seconds or 20)
	if audience not in ("Farmers", "Staff"):
		# Participants come from the Participant Registry once its lookup is built.
		raise UpstreamError("no_source_for_audience")
	tokens = TokenSource(
		settings.keycloak_token_url,
		settings.keycloak_client_id,
		settings.get_password("keycloak_client_secret", raise_exception=False),
		timeout,
	)
	if audience == "Farmers":
		client = BeneficiaryClient(settings.beneficiary_base_url, tokens, timeout)
		client.code_format = settings.area_code_format
		return client
	return StaffClient(settings.da_base_url, tokens, timeout)


class BotServicesClient(_Client):
	"""Bot Services ``GET /links/counts?since=``: new links per woreda since a date (counts
	only: no names, phones, chat ids or refs)."""

	path = "/links/counts"

	def counts(self, since: str) -> dict[str, dict[str, int]]:
		"""{woreda_code: {"farmer_links": n, "staff_links": n}} for links on or after ``since``."""
		body = self._get({"since": since})
		rows = body.get("woredas")
		if not isinstance(rows, list):
			raise UpstreamError("malformed")
		out = {}
		for row in rows:
			if isinstance(row, dict) and row.get("woreda_code"):
				out[str(row["woreda_code"])] = {
					"farmer_links": int(row.get("farmer_links") or 0),
					"staff_links": int(row.get("staff_links") or 0),
				}
		return out


def bot_services_client() -> BotServicesClient:
	settings = frappe.get_cached_doc(SETTINGS)
	timeout = float(settings.http_timeout_seconds or 20)
	tokens = TokenSource(
		settings.keycloak_token_url,
		settings.keycloak_client_id,
		settings.get_password("keycloak_client_secret", raise_exception=False),
		timeout,
	)
	return BotServicesClient(settings.bot_services_url, tokens, timeout)

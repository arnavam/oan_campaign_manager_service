"""Campaign areas: the local Region > Zone > Woreda tree and each campaign's wave plan.

**The tree** (``OAN Area``) is synced from Master Data, weekly and on "Sync now". Two
Master Data routes are supported, chosen in OAN Campaigns Settings:

* Public catalogue: ``GET /public/geography/units?level=&include_retired=true&page=&page_size=``
  (read-only, paged, marks retired units). The install must publish its geography.
* Geo API: ``POST /geo/get_all_geo_levels`` then ``POST /geo/get_geo_level_values`` with
  the OpenG2P request envelope, a bearer token and a CSRF value (the route the DA backend
  uses).

Area codes are stored as bare P-codes (``ET040801``). ``Area Code Format`` says whether
this environment writes them as level-prefixed unit ids (``woreda-ET040801``); see item
B-1 of the beneficiary API requirements. An area Master Data no longer lists, or lists
as retired, is marked inactive; nothing is deleted.

**The plan**: a campaign picks Zones and Woredas (the Region field only narrows the
lists). On save, the picks become ordered ``Campaign Woreda`` rows: a zone gives all its
active woredas, and a woreda picked both ways is counted once. A woreda the sync adds to a
zone that a Running or Paused campaign picked whole joins that campaign's plan at the end.
"""

from __future__ import annotations

import json
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import frappe
import requests
from frappe import _
from frappe.utils import cint, now_datetime

from oan_campaigns import clients
from oan_campaigns.clients import SETTINGS, UpstreamError

AREA = "OAN Area"
TARGET_ROW = "Campaign Target Area"
LEVELS = ("Region", "Zone", "Woreda")
PARENT_LEVEL = {"Zone": "Region", "Woreda": "Zone"}
PREFIXED = "Level-prefixed unit id"
JOINING_STATES = ("Running", "Paused")  # campaigns a woreda added by the sync joins
LOG_TITLE = "OAN Campaigns areas"
PAGE_SIZE = 1000


# ------------------------------------------------------------------ codes


def bare_code(value: str | None) -> str | None:
	"""``woreda-ET040801`` or ``ET040801`` -> ``ET040801``."""
	if not value:
		return None
	value = str(value).strip()
	head, sep, tail = value.partition("-")
	if sep and head.lower() in ("country", "region", "zone", "woreda", "kebele") and tail:
		return tail
	return value


def api_code(code: str, level: str, code_format: str | None) -> str:
	"""The code as this environment's people sources filter on it."""
	return f"{level.lower()}-{code}" if code_format == PREFIXED else code


# ------------------------------------------------------------------ Master Data sources


@dataclass(frozen=True)
class Unit:
	code: str  # bare P-code
	name: str
	parent: str | None  # bare P-code of the parent
	active: bool
	unit_id: str = ""  # as Master Data writes it


class PublicCatalogueSource:
	"""``GET /public/geography/units`` of the Master Data public catalogue."""

	def __init__(self, base_url: str, timeout: float):
		self.base_url, self.timeout = base_url.rstrip("/"), timeout

	def units(self, level: str) -> list[Unit]:
		out, page = [], 1
		while True:
			params = {"level": level.lower(), "include_retired": "true", "page": page, "page_size": PAGE_SIZE}
			body = _json(
				_call(
					requests.get,
					self.base_url + "/public/geography/units",
					timeout=self.timeout,
					params=params,
				)
			)
			rows = body.get("units")
			if not isinstance(rows, list):
				raise UpstreamError("master_data_malformed")
			for row in rows:
				if isinstance(row, dict) and row.get("unit_id"):
					out.append(
						Unit(
							code=bare_code(row["unit_id"]),
							name=str(row.get("name") or row["unit_id"]),
							parent=bare_code(row.get("parent_unit_id")),
							active=str(row.get("status") or "ACTIVE").upper() == "ACTIVE",
							unit_id=str(row["unit_id"]),
						)
					)
			if page * PAGE_SIZE >= cint(body.get("total")) or not rows:
				return out
			page += 1


class GeoApiSource:
	"""``POST /geo/get_all_geo_levels`` and ``/geo/get_geo_level_values`` (OpenG2P envelope)."""

	def __init__(self, base_url: str, token: str, timeout: float):
		self.base_url, self.token, self.timeout = base_url.rstrip("/"), token, timeout
		self._level_ids: dict[str, str] | None = None

	def units(self, level: str) -> list[Unit]:
		level_id = self._levels().get(level.lower())
		if not level_id:
			raise UpstreamError("master_data_level_missing")
		out, page = [], 1
		while True:
			rows, pages = self._post("/geo/get_geo_level_values", {"level_id": level_id}, page)
			for row in rows:
				if isinstance(row, dict) and row.get("level_value_id"):
					out.append(
						Unit(
							code=bare_code(row["level_value_id"]),
							name=str(row.get("level_value_mnemonic") or row["level_value_id"]),
							parent=bare_code(row.get("parent_level_value_id")),
							active=True,  # this route lists active values only
							unit_id=str(row["level_value_id"]),
						)
					)
			if page >= pages:
				return out
			page += 1

	def _levels(self) -> dict[str, str]:
		if self._level_ids is None:
			rows, _pages = self._post("/geo/get_all_geo_levels", {}, 1)
			self._level_ids = {
				str(r.get("level_mnemonic") or "").strip().lower(): r["level_id"]
				for r in rows
				if isinstance(r, dict) and r.get("level_id")
			}
		return self._level_ids

	def _post(self, path: str, payload: dict, page: int) -> tuple[list, int]:
		csrf = secrets.token_urlsafe(24)  # double submit: the same value in header and cookie
		envelope = {
			"request_header": {
				"request_id": str(uuid.uuid4()),
				"request_timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
				"sender_app_mnemonic": "oan-campaigns",
				"sender_app_url": "https://oan-campaigns",
			},
			"request_body": {
				"request_payload": payload,
				"pagination_request": {
					"current_page": page,
					"page_size": PAGE_SIZE,
					"filter_by": {},
					"search_text": "",
				},
			},
		}
		body = _json(
			_call(
				requests.post,
				self.base_url + path,
				timeout=self.timeout,
				json=envelope,
				headers={"Authorization": f"Bearer {self.token}", "X-CSRF-Token": csrf},
				cookies={"X-CSRF-Token": csrf},
			)
		)
		if (body.get("response_header") or {}).get("response_status") != "SUCCESS":
			raise UpstreamError("master_data_refused")
		response = body.get("response_body") or {}
		rows = response.get("response_payload")
		pages = cint((response.get("pagination_response") or {}).get("number_of_pages")) or 1
		return (rows if isinstance(rows, list) else []), pages


def _call(method, url, **kwargs):
	try:
		response = method(url, **kwargs)
	except requests.RequestException:
		raise UpstreamError("master_data_unreachable") from None
	if response.status_code != 200:
		raise UpstreamError(f"master_data_http_{response.status_code}")
	return response


def _json(response) -> dict:
	try:
		body = response.json()
	except ValueError:
		raise UpstreamError("master_data_not_json") from None
	if not isinstance(body, dict):
		raise UpstreamError("master_data_malformed")
	return body


def area_source(settings=None):
	"""The Master Data source named in OAN Campaigns Settings."""
	settings = settings or frappe.get_cached_doc(SETTINGS)
	if not settings.master_data_url:
		raise UpstreamError("master_data_not_configured")
	timeout = float(settings.http_timeout_seconds or 20)
	if (settings.master_data_api or "Public catalogue") == "Public catalogue":
		return PublicCatalogueSource(settings.master_data_url, timeout)
	token = settings.get_password("master_data_token", raise_exception=False)
	if not token:
		token = clients.TokenSource(
			settings.keycloak_token_url,
			settings.keycloak_client_id,
			settings.get_password("keycloak_client_secret", raise_exception=False),
			timeout,
		).token()
	return GeoApiSource(settings.master_data_url, token, timeout)


# ------------------------------------------------------------------ sync


def sync(source=None) -> dict:
	"""Bring OAN Area in line with Master Data. Returns the counts it changed.

	Nothing changes when a level comes back empty (a failing or half-configured
	source must not deactivate the whole country). Parents are written before
	children; an area whose parent Master Data does not list is skipped and counted.
	"""
	source = source or area_source()
	units = {level: source.units(level) for level in LEVELS}
	empty = [level for level in LEVELS if not units[level]]
	if empty:
		raise UpstreamError("master_data_empty_level")

	counts = {"created": 0, "updated": 0, "reactivated": 0, "deactivated": 0, "orphans": 0}
	joined: list[str] = []  # woredas new to the tree, or active again
	known: set[str] = set()
	for level in LEVELS:
		seen = set()
		for unit in units[level]:
			if level in PARENT_LEVEL and unit.parent not in known:
				counts["orphans"] += 1
				continue
			seen.add(unit.code)
			state = _upsert(level, unit)
			if state:
				counts[state] += 1
			if level == "Woreda" and unit.active and state in ("created", "reactivated"):
				joined.append(unit.code)
		known |= seen
		for name in frappe.get_all(AREA, filters={"level": level, "active": 1}, pluck="name"):
			if name not in seen:
				frappe.db.set_value(AREA, name, "active", 0)
				counts["deactivated"] += 1
	counts["joined_campaigns"] = join_running_campaigns(joined)
	frappe.db.set_single_value(SETTINGS, "areas_last_synced_on", now_datetime())
	frappe.db.set_single_value(SETTINGS, "areas_last_sync_summary", json.dumps(counts, sort_keys=True))
	return counts


def _upsert(level: str, unit: Unit) -> str | None:
	"""Create or update one area; returns created, reactivated, updated, deactivated or None."""
	values = {
		"area_name": unit.name[:140],
		"parent_oan_area": unit.parent if level in PARENT_LEVEL else None,
		"active": 1 if unit.active else 0,
	}
	if not frappe.db.exists(AREA, unit.code):
		frappe.get_doc(
			{
				"doctype": AREA,
				"area_code": unit.code,
				"level": level,
				"unit_id": unit.unit_id or unit.code,
				"is_group": 0 if level == "Woreda" else 1,
				**values,
			}
		).insert(ignore_permissions=True)
		return "created"
	doc = frappe.get_doc(AREA, unit.code)
	before = (doc.area_name, doc.parent_oan_area, cint(doc.active))
	after = (values["area_name"], values["parent_oan_area"], values["active"])
	if before == after:
		return None
	doc.update(values)
	doc.save(ignore_permissions=True)
	if not before[2] and after[2]:
		return "reactivated"
	return "deactivated" if before[2] and not after[2] else "updated"


def join_running_campaigns(woredas: list[str]) -> int:
	"""Add each new woreda to the plan of every Running or Paused campaign that picked
	an ancestor area (Region or Zone), at the end, and note it in that campaign's timeline."""
	from frappe.utils.nestedset import get_ancestors_of

	added = 0
	for code in woredas:
		ancestors = get_ancestors_of(AREA, code)
		if not ancestors:
			continue
		campaigns = frappe.get_all(
			"Campaign Area", filters={"area": ["in", ancestors], "parenttype": "OAN Campaign"}, pluck="parent"
		)
		for name in set(campaigns):
			if frappe.db.get_value("OAN Campaign", name, "status") not in JOINING_STATES:
				continue
			if frappe.db.exists(TARGET_ROW, {"campaign": name, "area_code": code}):
				continue
			_new_row(name, code, _last_order(name) + 1, added_by_sync=True)
			frappe.get_doc("OAN Campaign", name).add_comment(
				"Info", _("Area {0} added by sync at the end of the plan.").format(code)
			)
			added += 1
	return added


def run_scheduled_sync() -> None:
	"""Weekly scheduler job."""
	try:
		sync()
		frappe.db.commit()  # nosemgrep -- a scheduler job commits its own work
	except UpstreamError as exc:
		frappe.db.rollback()
		frappe.log_error(title=LOG_TITLE, message=f"area sync: {exc.code}")


@frappe.whitelist(methods=["POST"])
def sync_now() -> dict:
	""" "Sync now" on the campaign form: users with write permission on OAN Area. It only
	reads Master Data; the sync runs in the background."""
	frappe.has_permission("OAN Area", "write", throw=True)
	frappe.enqueue(
		"oan_campaigns.areas.run_scheduled_sync",
		queue="long",
		job_id="oan_campaigns_area_sync",
		deduplicate=True,
	)
	return {"queued": True}


@frappe.whitelist()
def last_sync() -> dict:
	"""When the areas were last synced, for the campaign form."""
	settings = frappe.get_cached_doc(SETTINGS)
	return {"synced_on": settings.areas_last_synced_on, "summary": settings.areas_last_sync_summary}


# ------------------------------------------------------------------ picker


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def zone_query(doctype: str, txt: str, searchfield: str, start: int, page_len: int, filters: dict | None):
	"""Active zones for the picker, in the region filter when one is set; by code or name."""
	conditions = {"level": "Zone", "active": 1}
	if (filters or {}).get("region"):
		conditions["parent_oan_area"] = filters["region"]
	return _search(conditions, txt, start, page_len)


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def woreda_query(doctype: str, txt: str, searchfield: str, start: int, page_len: int, filters: dict | None):
	"""Active woredas for the picker: in the chosen zones when there are any, else in the
	region filter, else all; searched by code or name."""
	filters = filters or {}
	zones = [z for z in (filters.get("zones") or []) if z]
	region = filters.get("region")
	conditions = {"level": "Woreda", "active": 1}
	if zones:
		conditions["parent_oan_area"] = ["in", zones]
	elif region:
		conditions["parent_oan_area"] = [
			"in",
			frappe.get_all(AREA, filters={"level": "Zone", "parent_oan_area": region}, pluck="name") or [""],
		]
	return _search(conditions, txt, start, page_len)


def _search(conditions: dict, txt: str, start, page_len) -> list:
	return frappe.get_all(
		AREA,
		filters=conditions,
		or_filters={"area_code": ["like", f"%{txt}%"], "area_name": ["like", f"%{txt}%"]} if txt else None,
		fields=["name", "area_name", "parent_oan_area"],
		order_by="area_code",
		start=cint(start),
		page_length=cint(page_len),
		as_list=True,
	)


# ------------------------------------------------------------------ plan


def chosen_areas(doc) -> set[str]:
	"""The target areas (at ``doc.target_level``, default Woreda) a campaign's picks cover:
	each active descendant at ``target_level`` plus any picked area already at ``target_level``,
	deduplicated."""
	from frappe.utils.nestedset import get_descendants_of

	target_level = doc.get("target_level") or "Woreda"
	picked = [r.area for r in doc.get("areas") or [] if r.area]
	if not picked:
		return set()
	rows = frappe.get_all(AREA, filters={"name": ["in", picked]}, fields=["name", "level", "active"])
	targets: set[str] = set()
	for r in rows:
		if r.level == target_level:
			targets.add(r.name)
		else:
			desc = get_descendants_of(AREA, r.name)
			if desc:
				targets.update(
					frappe.get_all(
						AREA, filters={"name": ["in", desc], "level": target_level, "active": 1}, pluck="name"
					)
				)
	return targets


def default_order(codes) -> list[str]:
	"""Region, then zone, then woreda code."""
	info = _chain(codes)
	return sorted(codes, key=lambda c: (info[c][1] or "", info[c][0] or "", c))


def expand_plan(doc) -> None:
	"""Make the campaign's Campaign Target Area rows match its picks.

	Rows of areas no longer picked go. New areas are added. Without an order set by
	hand every row follows the default order; with one, new rows go at the end.
	"""
	wanted = chosen_areas(doc)
	rows = {
		r.area_code: r
		for r in frappe.get_all(
			TARGET_ROW,
			filters={"campaign": doc.name, "events_only": 0},  # statistics-only rows are not the plan
			fields=["name", "area_code", "wave_order"],
		)
	}
	for code, row in rows.items():
		if code not in wanted:
			frappe.delete_doc(TARGET_ROW, row.name, ignore_permissions=True, force=True)
	new = [c for c in default_order(wanted) if c not in rows]
	if not cint(doc.woreda_order_custom):
		for order, code in enumerate(default_order(wanted), start=1):
			if code in rows:
				frappe.db.set_value(TARGET_ROW, rows[code].name, "wave_order", order, update_modified=False)
			else:
				_new_row(doc.name, code, order)
	else:
		last = _last_order(doc.name)
		for offset, code in enumerate(new, start=1):
			_new_row(doc.name, code, last + offset)
	if new:
		frappe.enqueue(
			"oan_campaigns.areas.estimate_people", queue="long", campaign=doc.name, enqueue_after_commit=True
		)


def set_order(campaign: str, codes: list[str]) -> None:
	"""Reorder the plan: ``codes`` first, in that order; any other row after them."""
	rows = {
		r.area_code: r.name
		for r in frappe.get_all(
			TARGET_ROW,
			filters={"campaign": campaign, "events_only": 0},
			fields=["name", "area_code", "wave_order"],
			order_by="wave_order asc",
		)
	}
	unknown = [c for c in codes if c not in rows]
	if unknown:
		frappe.throw(_("Not in this campaign's plan: {0}").format(", ".join(unknown)))
	ordered = list(dict.fromkeys(codes)) + [c for c in rows if c not in codes]
	for order, code in enumerate(ordered, start=1):
		frappe.db.set_value(TARGET_ROW, rows[code], "wave_order", order, update_modified=False)
	frappe.db.set_value("OAN Campaign", campaign, "woreda_order_custom", 1, update_modified=False)


def _new_row(campaign: str, code: str, order: int, added_by_sync: bool = False) -> None:
	zone, region = _chain([code])[code]
	row = frappe.get_doc(
		{
			"doctype": TARGET_ROW,
			"campaign": campaign,
			"area_code": code,
			"zone": zone,
			"region": region,
			"wave_order": order,
			"added_by_sync": 1 if added_by_sync else 0,
		}
	)
	row.flags.from_plan = True
	row.insert(ignore_permissions=True)


def _last_order(campaign: str) -> int:
	orders = frappe.get_all(TARGET_ROW, filters={"campaign": campaign}, pluck="wave_order")
	return max([cint(o) for o in orders] or [0])


def _chain(codes) -> dict[str, tuple[str | None, str | None]]:
	"""{woreda: (zone, region)}."""
	zones = {
		r.name: r.parent_oan_area
		for r in frappe.get_all(
			AREA, filters={"name": ["in", list(codes) or [""]]}, fields=["name", "parent_oan_area"]
		)
	}
	regions = {
		r.name: r.parent_oan_area
		for r in frappe.get_all(
			AREA,
			filters={"name": ["in", [z for z in zones.values() if z] or [""]]},
			fields=["name", "parent_oan_area"],
		)
	}
	return {c: (zones.get(c), regions.get(zones.get(c))) for c in codes}


# ------------------------------------------------------------------ estimated people


def estimate_people(campaign: str) -> None:
	"""Background job: count each target area's people by reading its pages (the people sources
	have no count route), for rows not estimated yet."""
	audience, target_level = frappe.db.get_value("OAN Campaign", campaign, ["audience", "target_level"])
	level = target_level or "Woreda"
	try:
		client = clients.people_client(audience)
	except UpstreamError as exc:
		frappe.log_error(title=LOG_TITLE, message=f"{campaign} estimate: {exc.code}")
		return
	for row in frappe.get_all(
		# Frappe keeps an unset Int as 0: an area counted as empty is counted again next time.
		TARGET_ROW,
		filters={"campaign": campaign, "estimated_people": 0},
		fields=["name", "area_code"],
	):
		total, cursor = 0, None
		try:
			while True:
				page = client.page(row.area_code, cursor, 500, level=level)
				total += len(page.people)
				cursor = page.next_cursor
				if not cursor:
					break
		except UpstreamError as exc:
			frappe.log_error(title=LOG_TITLE, message=f"{campaign} {row.area_code} estimate: {exc.code}")
			continue
		frappe.db.set_value(TARGET_ROW, row.name, "estimated_people", total, update_modified=False)
		frappe.db.commit()  # nosemgrep -- a long job keeps each woreda's count

"""Waves, queueing and registration events, with fake beneficiary and DA clients.

The connector's ``queue_sms`` is replaced by a recorder, so nothing is sent; the
scheduler's commits are switched off, so each test rolls back. Times are set in
Africa/Addis_Ababa on today's date. Test data only: +251900000xxx and example.invalid.
"""

import unittest
from datetime import datetime
from typing import ClassVar
from unittest import mock
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import get_system_timezone, now_datetime
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from oan_campaigns import api, clients, waves
from oan_campaigns.clients import Page, Person, UpstreamError

ADDIS = ZoneInfo("Africa/Addis_Ababa")
LINK = "https://bot.example.invalid/start"
EN = "Join the farmers bot: {bot_link}"
AM = "ወደ ቦቱ ይግቡ: {bot_link}"
TOKEN = "event-token-for-tests"
W1, W2, W3 = "ET040801", "ET040802", "ET040803"


def at(hour, minute=0):
	"""Today at ``hour:minute`` in Addis Ababa, as Frappe's naive system time."""
	today = now_datetime().replace(tzinfo=ZoneInfo(get_system_timezone())).astimezone(ADDIS).date()
	local = datetime(today.year, today.month, today.day, hour, minute, tzinfo=ADDIS)
	return local.astimezone(ZoneInfo(get_system_timezone())).replace(tzinfo=None)


def farmer(n, phone=True, language="am"):
	return Person(f"FR-W-{n:04d}", f"+251900000{n:03d}" if phone else None, clients.language_of(language))


class FakePeople:
	"""Pages of people by woreda; the cursor is an index (farmers) or a page number (staff)."""

	rows: ClassVar[dict[str, list[Person]]] = {}
	calls: ClassVar[list[tuple]] = []
	fail: UpstreamError | None = None

	def __init__(self, audience):
		self.audience = audience

	def page(self, area_code, cursor, page_size, level="Woreda"):
		FakePeople.calls.append((self.audience, area_code, cursor, page_size))
		if FakePeople.fail:
			raise FakePeople.fail
		items = FakePeople.rows.get(area_code, [])
		start = int(cursor or 0)
		chunk = items[start : start + page_size]
		nxt = str(start + page_size) if start + page_size < len(items) else None
		return Page(chunk, nxt)


class WavesTestBase(unittest.TestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		FakePeople.rows, FakePeople.calls, FakePeople.fail = {}, [], None
		self.queued = []
		patches = (
			mock.patch.object(clients, "people_client", side_effect=FakePeople),
			mock.patch.object(waves, "queue_sms", side_effect=self._queue_sms),
			mock.patch.object(frappe.db, "commit"),  # the job's commits; each test rolls back
		)
		for p in patches:
			p.start()
			self.addCleanup(p.stop)
		self.settings = frappe.get_single(clients.SETTINGS)
		self.settings.update(
			{
				"bot_link": LINK,
				"daily_cap": 20000,
				"sending_from": "08:00:00",
				"sending_to": "20:00:00",
				"time_zone": "Africa/Addis_Ababa",
				"batch_size": 500,
				"scheduler_interval_minutes": 5,
				"http_timeout_seconds": 20,
			}
		)
		self.settings.save(ignore_permissions=True)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.clear_cache(doctype=clients.SETTINGS)

	def _queue_sms(self, **kwargs):
		self.queued.append(kwargs)
		return f"OANMSG-TEST-{len(self.queued):05d}"

	def campaign(self, audience="Farmers", status="Running", woredas=(W1,), **values):
		doc = frappe.get_doc(
			{
				"doctype": "OAN Campaign",
				"campaign_name": "Wave test",
				"purpose": "Invitation",
				"audience": audience,
				"bot_link": LINK,
				"message_en": EN,
				"message_am": AM,
				"max_parts": 1,
				**values,
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("OAN Campaign", doc.name, "status", status)
		for code in woredas:
			order = None
			if isinstance(code, tuple):
				code, order = code
			frappe.get_doc(
				{
					"doctype": "Campaign Target Area",
					"campaign": doc.name,
					"area_code": code,
					"wave_order": order,
				}
			).insert(ignore_permissions=True)
		return doc.name

	def run_waves(self, name, when=None):
		return waves.run_campaign(name, self.settings, when or at(10))

	def woreda(self, name, code=W1):
		return frappe.get_doc("Campaign Target Area", {"campaign": name, "area_code": code})

	def recipients(self, name):
		return frappe.get_all(
			"Campaign Recipient",
			filters={"campaign": name},
			fields=[
				"name",
				"person_reference",
				"state",
				"language",
				"oan_message",
				"sms_parts",
				"area_code",
			],
			order_by="person_reference",
		)


class TestWaves(WavesTestBase):
	def test_queue_call_text_language_and_source_reference(self):
		FakePeople.rows = {W1: [farmer(1, language="en"), farmer(2, language="am"), farmer(3, language="om")]}
		name = self.campaign()
		self.assertEqual(self.run_waves(name), "completed")
		self.assertEqual(len(self.queued), 3)
		rows = {r.person_reference: r for r in self.recipients(name)}
		by_ref = {c["reference_name"]: c for c in self.queued}
		for ref, language, text in (
			("FR-W-0001", "en", EN),
			("FR-W-0002", "am", AM),
			("FR-W-0003", "am", AM),  # Oromo: Amharic, as every language but English
		):
			row = rows[ref]
			call = by_ref[row.name]
			self.assertEqual(call["text"], text.replace("{bot_link}", LINK))
			self.assertEqual(call["language"], language)
			self.assertEqual(call["purpose"], "broadcast")
			self.assertEqual(call["event"], "campaign")
			self.assertEqual(call["reference_doctype"], "Campaign Recipient")
			self.assertEqual(call["source_reference"], f"campaign:{name}:woreda:{W1}:{row.name}")
			self.assertEqual(call["max_parts"], 1)
			self.assertEqual((row.state, row.sms_parts), ("Queued", 1))
			self.assertTrue(row.oan_message.startswith("OANMSG-TEST-"))
			self.assertEqual(row.language, "English" if language == "en" else "Amharic")

	def test_settings_bot_link_fills_when_the_campaign_has_none(self):
		FakePeople.rows = {W1: [farmer(4, language="en")]}
		self.settings.bot_link = "https://bot.example.invalid/settings"
		name = self.campaign(bot_link=None)
		self.run_waves(name)
		self.assertEqual(self.queued[0]["text"], "Join the farmers bot: https://bot.example.invalid/settings")

	def test_skip_no_phone_and_already_invited(self):
		FakePeople.rows = {
			W1: [farmer(10), farmer(11, phone=False), Person("FR-W-0012", "12345", "Amharic"), farmer(13)],
		}
		name = self.campaign()
		frappe.get_doc(  # invited before (another woreda or a registration event)
			{
				"doctype": "Campaign Recipient",
				"campaign": name,
				"person_reference": "FR-W-0013",
				"state": "Queued",
			}
		).insert(ignore_permissions=True)
		self.run_waves(name)
		states = {r.person_reference: r.state for r in self.recipients(name)}
		self.assertEqual(
			states,
			{"FR-W-0010": "Queued", "FR-W-0011": "No Phone", "FR-W-0012": "No Phone", "FR-W-0013": "Queued"},
		)
		self.assertEqual(len(self.queued), 1)  # FR-W-0010 only
		w = self.woreda(name)
		self.assertEqual((w.targeted, w.no_phone, w.skipped, w.queued, w.state), (3, 2, 1, 1, "Done"))

	def test_paging_follows_the_cursor_to_the_last_page(self):
		FakePeople.rows = {W1: [farmer(n) for n in range(20, 25)]}
		self.settings.batch_size = 2
		name = self.campaign()
		self.assertEqual(self.run_waves(name), "queued")
		self.assertEqual((self.woreda(name).cursor, self.woreda(name).state), ("2", "Sending"))
		self.assertEqual(self.run_waves(name), "queued")
		self.assertEqual(self.run_waves(name), "completed")
		self.assertEqual([c[2] for c in FakePeople.calls], [None, "2", "4"])
		self.assertEqual({c[3] for c in FakePeople.calls}, {2})
		self.assertEqual(len(self.queued), 5)
		self.assertEqual(self.woreda(name).state, "Done")

	def test_woreda_order_then_completion(self):
		FakePeople.rows = {W1: [farmer(30)], W2: [farmer(31)], W3: [farmer(32)]}
		# W3 is first by the campaign's own order; W1 and W2 have none and go by code.
		name = self.campaign(woredas=((W3, 1), W2, W1))
		self.assertEqual(self.run_waves(name), "queued")
		self.assertEqual(self.run_waves(name), "queued")
		self.assertEqual(frappe.db.get_value("OAN Campaign", name, "status"), "Running")
		self.assertEqual(self.run_waves(name), "completed")
		self.assertEqual([c[1] for c in FakePeople.calls], [W3, W1, W2])
		self.assertEqual(frappe.db.get_value("OAN Campaign", name, "status"), "Completed")
		self.assertEqual(self.run_waves(name), "not_running")

	def test_staff_come_from_the_da_backend(self):
		FakePeople.rows = {
			W1: [
				Person("DA:DA-0001", "+251900000401", clients.language_of("am")),
				Person("DA:DA-0002", "+251900000402", clients.language_of("en")),
			]
		}
		name = self.campaign(audience="Staff")
		self.run_waves(name)
		self.assertEqual(FakePeople.calls[0][0], "Staff")
		self.assertEqual([r.person_reference for r in self.recipients(name)], ["DA:DA-0001", "DA:DA-0002"])
		self.assertEqual(sorted(c["language"] for c in self.queued), ["am", "en"])

	def test_daily_cap_counts_parts_and_resumes_without_duplicates(self):
		FakePeople.rows = {W1: [farmer(n) for n in range(40, 45)]}
		name = self.campaign(daily_cap=3)  # the campaign's own cap; each SMS is 1 part
		self.assertEqual(self.run_waves(name), "cap_reached")
		self.assertEqual(len(self.queued), 3)
		w = self.woreda(name)
		self.assertEqual((w.cursor, w.state, w.queued), (None, "Sending", 3))  # the page is read again later
		self.assertEqual(self.run_waves(name, at(11)), "cap_reached")  # same day: nothing more
		self.assertEqual(len(self.queued), 3)
		frappe.db.set_value("OAN Campaign", name, "daily_cap", 10)
		self.assertEqual(self.run_waves(name, at(12)), "completed")
		self.assertEqual(len(self.queued), 5)
		self.assertEqual(len({c["recipient"] for c in self.queued}), 5)  # no one twice
		w = self.woreda(name)
		self.assertEqual((w.targeted, w.skipped, w.queued), (5, 0, 5))  # the re-read is not a skip

	def test_settings_cap_applies_without_a_campaign_cap(self):
		FakePeople.rows = {W1: [farmer(n) for n in range(50, 54)]}
		self.settings.daily_cap = 2
		name = self.campaign()
		self.assertEqual(self.run_waves(name), "cap_reached")
		self.assertEqual(len(self.queued), 2)

	def test_sending_hours(self):
		FakePeople.rows = {W1: [farmer(60)]}
		name = self.campaign()
		self.assertEqual(self.run_waves(name, at(7, 59)), "outside_hours")
		self.assertEqual(self.run_waves(name, at(20, 0)), "outside_hours")
		self.assertEqual(FakePeople.calls, [])
		own = self.campaign(sending_from="06:00:00", sending_to="07:30:00")
		self.assertEqual(self.run_waves(own, at(7, 0)), "completed")  # the campaign's own hours
		self.assertEqual(self.run_waves(name, at(8, 0)), "completed")

	def test_pause_stops_new_queueing_only(self):
		FakePeople.rows = {W1: [farmer(n) for n in range(70, 74)]}
		self.settings.batch_size = 2
		name = self.campaign()
		self.run_waves(name)
		frappe.db.set_value("OAN Campaign", name, "status", "Paused")
		self.assertEqual(self.run_waves(name), "not_running")
		self.assertEqual(len(self.queued), 2)
		self.assertEqual(frappe.db.count("Campaign Recipient", {"campaign": name, "state": "Queued"}), 2)
		frappe.db.set_value("OAN Campaign", name, "status", "Running")
		self.assertEqual(self.run_waves(name), "completed")
		self.assertEqual(len(self.queued), 4)

	def test_approved_campaign_starts_at_its_start_time(self):
		later = self.campaign(status="Approved", start_time=at(23, 59))
		now = self.campaign(status="Approved", start_time=at(0, 0))
		with mock.patch.object(waves, "run_campaign", return_value="queued"):
			waves.run_once(self.settings, at(10))
		self.assertEqual(frappe.db.get_value("OAN Campaign", later, "status"), "Approved")
		self.assertEqual(frappe.db.get_value("OAN Campaign", now, "status"), "Running")

	def test_upstream_error_changes_nothing_and_logs_no_personal_data(self):
		FakePeople.rows = {W1: [farmer(80)]}
		FakePeople.fail = UpstreamError("http_503")
		name = self.campaign()
		with mock.patch.object(frappe, "log_error") as log_error:
			self.assertEqual(self.run_waves(name), "upstream_error")
		self.assertEqual((self.queued, self.recipients(name)), ([], []))
		self.assertEqual(self.woreda(name).state, "Waiting")
		logged = frappe.as_json(log_error.call_args_list)
		self.assertIn("http_503", logged)
		for secret in ("900000080", "Join the farmers bot", LINK):
			self.assertNotIn(secret, logged)

	def test_a_campaign_without_woredas_is_never_completed(self):
		name = self.campaign(woredas=())
		self.assertEqual(self.run_waves(name), "no_woredas")
		self.assertEqual(frappe.db.get_value("OAN Campaign", name, "status"), "Running")

	def test_scheduler_interval(self):
		frappe.cache.delete_value(waves.LAST_RUN_KEY)
		with mock.patch.object(waves, "run_once") as run_once:
			waves.run()
			waves.run()  # within the interval: skipped
		self.assertEqual(run_once.call_count, 1)
		frappe.cache.delete_value(waves.LAST_RUN_KEY)


class TestRegistrationEvent(WavesTestBase):
	def setUp(self):
		super().setUp()
		self.always_on = self.campaign(woredas=())
		clock = mock.patch.object(api, "now_datetime", return_value=at(10))  # inside the sending hours
		clock.start()
		self.addCleanup(clock.stop)
		self.settings.event_token = TOKEN
		self.settings.farmers_event_campaign = self.always_on
		self.settings.save(ignore_permissions=True)

	def post(self, body, token=TOKEN):
		headers = {api.HEADER: token} if token else {}
		env = EnvironBuilder(
			method="POST", path="/api/method/oan_campaigns.api.registration_event", json=body, headers=headers
		)
		previous = getattr(frappe.local, "request", None)
		frappe.local.request = Request(env.get_environ())
		try:
			return api.registration_event()
		finally:
			frappe.local.request = previous

	def event(self, n=1, **values):
		return {
			"event_id": f"farmer-registry:approved:FR-E-{n:04d}",
			"audience": "Farmers",
			"person_reference": f"FR-E-{n:04d}",
			"phone": f"+251900000{n:03d}",
			"language": "en",
			"area_code": W1,
			**values,
		}

	def test_token_is_required(self):
		for token in (None, "wrong-token"):
			with self.assertRaises(frappe.AuthenticationError):
				self.post(self.event(), token=token)
		self.settings.event_token = None
		self.settings.save(ignore_permissions=True)
		with self.assertRaises(frappe.AuthenticationError):
			self.post(self.event())  # no token set: every event is refused
		self.assertEqual(self.queued, [])

	def test_event_queues_one_invitation(self):
		out = self.post(self.event(101))
		self.assertEqual(out["result"], "queued")
		self.assertEqual(len(self.queued), 1)
		call = self.queued[0]
		self.assertEqual(call["text"], EN.replace("{bot_link}", LINK))
		self.assertEqual(
			call["source_reference"], f"campaign:{self.always_on}:woreda:{W1}:{out['recipient']}"
		)
		row = frappe.get_doc("Campaign Recipient", out["recipient"])
		self.assertEqual(
			(row.campaign, row.person_reference, row.state), (self.always_on, "FR-E-0101", "Queued")
		)

	def test_event_is_idempotent_by_event_id(self):
		first = self.post(self.event(102))
		again = self.post(self.event(102))
		self.assertEqual(again["result"], "duplicate")
		self.assertEqual(again["recipient"], first["recipient"])
		self.assertEqual(len(self.queued), 1)
		other = self.post(self.event(102, event_id="farmer-registry:updated:FR-E-0102"))
		self.assertEqual(other, {"result": "already_invited"})  # the same person, another event
		self.assertEqual(len(self.queued), 1)

	def test_event_without_phone_and_without_woreda(self):
		out = self.post(self.event(103, phone=None, area_code=None))
		self.assertEqual(out["result"], "no_phone")
		self.assertEqual(self.queued, [])
		out = self.post(self.event(104, area_code=None, language="am"))
		self.assertEqual(
			self.queued[0]["source_reference"], f"campaign:{self.always_on}:woreda:none:{out['recipient']}"
		)
		self.assertEqual(self.queued[0]["language"], "am")

	def test_event_at_night_waits_for_the_next_morning(self):
		from datetime import timedelta

		out = api.add_person(now=at(22, 0), **self.event(110))
		self.assertEqual(out["result"], "waiting")
		self.assertEqual(self.queued, [])
		row = frappe.get_doc("Campaign Recipient", out["recipient"])
		self.assertEqual((row.state, row.phone), ("Pending", "+251900000110"))  # kept until queued
		self.assertEqual(self.run_waves(self.always_on, at(23, 30)), "outside_hours")
		self.assertEqual(self.queued, [])
		tomorrow = at(8, 0) + timedelta(days=1)
		self.assertEqual(self.run_waves(self.always_on, tomorrow), "queued")
		self.assertEqual(len(self.queued), 1)
		self.assertEqual(self.queued[0]["recipient"], "+251900000110")
		self.assertEqual(
			self.queued[0]["source_reference"], f"campaign:{self.always_on}:woreda:{W1}:{row.name}"
		)
		row.reload()
		self.assertEqual((row.state, row.phone, row.sms_parts), ("Queued", None, 1))  # phone cleared
		self.assertEqual(row.queued_at, tomorrow)
		self.assertEqual(self.run_waves(self.always_on, tomorrow), "no_woredas")  # nothing left
		self.assertEqual(len(self.queued), 1)

	def test_event_counts_toward_the_daily_cap(self):
		frappe.db.set_value("OAN Campaign", self.always_on, "daily_cap", 1)
		self.assertEqual(self.post(self.event(111))["result"], "queued")
		second = self.post(self.event(112))
		self.assertEqual(second["result"], "waiting")  # the cap of 1 part is used
		self.assertEqual(len(self.queued), 1)
		frappe.db.set_value("OAN Campaign", self.always_on, "daily_cap", 2)
		self.assertEqual(self.run_waves(self.always_on, at(11)), "queued")
		self.assertEqual(len(self.queued), 2)
		self.assertIsNone(frappe.db.get_value("Campaign Recipient", second["recipient"], "phone"))

	def test_held_phone_is_cleared_when_the_campaign_is_cancelled(self):
		out = api.add_person(now=at(22, 0), **self.event(113))
		frappe.db.set_value("OAN Campaign", self.always_on, "status", "Cancelled")
		with mock.patch.object(waves, "run_campaign"):
			waves.run_once(self.settings, at(10))
		self.assertIsNone(frappe.db.get_value("Campaign Recipient", out["recipient"], "phone"))
		self.assertEqual(self.queued, [])

	def test_campaign_not_running_records_nothing(self):
		frappe.db.set_value("OAN Campaign", self.always_on, "status", "Paused")
		with self.assertRaises(api.NotAccepted):
			self.post(self.event(105))
		self.assertFalse(frappe.db.exists("Campaign Recipient", {"event_id": self.event(105)["event_id"]}))
		with self.assertRaises(api.NotAccepted):
			self.post(self.event(106, audience="Staff"))  # no staff campaign set

	def test_bad_events_are_refused(self):
		for body in (
			{},
			self.event(107, event_id=""),
			self.event(107, audience="Farmer-ish"),
			self.event(107, person_reference=None),
			self.event(107, area_code="bad code"),
			{**self.event(107), "name": "x"},
		):
			with self.assertRaises(api.BadEvent):
				self.post(body)
		self.assertEqual(self.queued, [])


class _Response:
	def __init__(self, body, status=200):
		self.status_code, self._body = status, body

	def json(self):
		return self._body


TOKEN_URL = "https://keycloak.example.invalid/realms/oan/protocol/openid-connect/token"
SECRET = "client-secret-for-tests"


class FakeTokenEndpoint:
	"""Answers requests.post like Keycloak's token endpoint; counts the calls."""

	def __init__(self, lifetime=300, status=200):
		self.lifetime, self.status, self.calls = lifetime, status, []

	def __call__(self, url, data=None, timeout=None):
		self.calls.append((url, dict(data or {})))
		if self.status != 200:
			return _Response({"error": "unauthorized_client"}, self.status)
		return _Response({"access_token": f"tok-{len(self.calls)}", "expires_in": self.lifetime})


class TestClients(unittest.TestCase):
	"""The two real clients and the Keycloak token: request parameters, paging, parsing,
	token fetch, cache, refresh and errors. Nothing leaves the process."""

	def setUp(self):
		self.tokens = clients.TokenSource(TOKEN_URL, "oan-campaigns", SECRET, 5)
		self.tokens.drop()
		self.addCleanup(self.tokens.drop)
		self.endpoint = FakeTokenEndpoint()
		patcher = mock.patch.object(clients.requests, "post", side_effect=self.endpoint)
		patcher.start()
		self.addCleanup(patcher.stop)

	def test_beneficiary_api_cursor_paging(self):
		client = clients.BeneficiaryClient("https://farmer-registry.example.invalid", self.tokens, 5)
		body = {
			"items": [
				{"farmer_id": "FR-C-0001", "primary_phone": "+251900000501", "language_spoken": "en"},
				{"farmer_id": "FR-C-0002", "primary_phone": None, "language_spoken": None},
			],
			"next_cursor": "abc",
		}
		with mock.patch.object(clients.requests, "get", return_value=_Response(body)) as get:
			page = client.page(W1, None, 500)
			client.page(W1, "abc", 500)
		self.assertEqual(
			get.call_args_list[0].args[0], "https://farmer-registry.example.invalid/api/v1/farmers"
		)
		first, second = (c.kwargs["params"] for c in get.call_args_list)
		self.assertEqual(first, {"level": "woreda", "code": W1, "record_status": "ACTIVE", "page_size": 500})
		self.assertEqual(second["cursor"], "abc")
		self.assertEqual(get.call_args_list[0].kwargs["headers"]["Authorization"], "Bearer tok-1")
		self.assertEqual(page.next_cursor, "abc")
		self.assertEqual(
			page.people,
			[Person("FR-C-0001", "+251900000501", "English"), Person("FR-C-0002", None, "Amharic")],
		)

	def test_da_backend_r6_page_numbers(self):
		client = clients.StaffClient("https://da.example.invalid/api/v1/da-services", self.tokens, 5)
		body = {
			"items": [
				{"ref": "DA-C-0001", "register": "DA", "mobile": "+251900000601", "preferred_language": "am"}
			],
			"page": 1,
			"page_size": 2,
			"next_page": 2,
		}
		last = {**body, "page": 2, "next_page": None}
		with mock.patch.object(
			clients.requests, "get", side_effect=[_Response(body), _Response(last)]
		) as get:
			page = client.page(W1, None, 2)
			end = client.page(W1, page.next_cursor, 2)
		self.assertEqual(
			get.call_args_list[0].args[0], "https://da.example.invalid/api/v1/da-services/staff-by-area"
		)
		self.assertEqual([c.kwargs["params"]["page"] for c in get.call_args_list], [1, 2])
		self.assertEqual((page.next_cursor, end.next_cursor), ("2", None))
		self.assertEqual(page.people, [Person("DA:DA-C-0001", "+251900000601", "Amharic")])

	def test_token_is_fetched_once_and_cached(self):
		self.assertEqual(self.tokens.token(), "tok-1")
		self.assertEqual(self.tokens.token(), "tok-1")  # from the cache
		self.assertEqual(len(self.endpoint.calls), 1)
		url, form = self.endpoint.calls[0]
		self.assertEqual(url, TOKEN_URL)
		self.assertEqual(
			form, {"grant_type": "client_credentials", "client_id": "oan-campaigns", "client_secret": SECRET}
		)

	def test_token_is_refreshed_before_it_expires(self):
		self.endpoint.lifetime = 300
		with mock.patch.object(clients.time, "time", return_value=1_000_000.0):
			self.assertEqual(self.tokens.token(), "tok-1")
		with mock.patch.object(clients.time, "time", return_value=1_000_000.0 + 260):
			self.assertEqual(self.tokens.token(), "tok-1")  # 40 s left: still used
		with mock.patch.object(clients.time, "time", return_value=1_000_000.0 + 275):
			self.assertEqual(self.tokens.token(), "tok-2")  # 25 s left: refreshed
		self.assertEqual(len(self.endpoint.calls), 2)

	def test_a_401_gets_one_fresh_token(self):
		client = clients.StaffClient("https://da.example.invalid/api/v1/da-services", self.tokens, 5)
		ok = _Response({"items": [], "page": 1, "page_size": 2, "next_page": None})
		with mock.patch.object(clients.requests, "get", side_effect=[_Response({}, 401), ok]) as get:
			client.page(W1, None, 2)
		self.assertEqual(
			[c.kwargs["headers"]["Authorization"] for c in get.call_args_list],
			["Bearer tok-1", "Bearer tok-2"],
		)
		with mock.patch.object(clients.requests, "get", return_value=_Response({}, 401)):
			with self.assertRaises(UpstreamError) as caught:
				client.page(W1, None, 2)
		self.assertEqual(caught.exception.code, "http_401")  # a second 401 is not retried again

	def test_token_errors_name_no_secret(self):
		self.endpoint.status = 401
		with self.assertRaises(UpstreamError) as caught:
			self.tokens.token()
		self.assertEqual(caught.exception.code, "token_http_401")
		self.assertNotIn(SECRET, str(caught.exception))
		for missing in (
			(None, "oan-campaigns", SECRET),
			(TOKEN_URL, "", SECRET),
			(TOKEN_URL, "oan-campaigns", None),
		):
			with self.assertRaises(UpstreamError) as caught:
				clients.TokenSource(*missing, 5)
			self.assertEqual(caught.exception.code, "token_not_configured")

	def test_people_client_uses_the_settings_service_account(self):
		settings = frappe.get_single(clients.SETTINGS)
		settings.update(
			{
				"beneficiary_base_url": "https://farmer-registry.example.invalid",
				"da_base_url": "https://da.example.invalid/api/v1/da-services",
				"keycloak_token_url": TOKEN_URL,
				"keycloak_client_id": "oan-campaigns",
				"keycloak_client_secret": SECRET,
			}
		)
		settings.save(ignore_permissions=True)
		self.addCleanup(frappe.clear_cache, doctype=clients.SETTINGS)  # runs after the rollback
		self.addCleanup(frappe.db.rollback)
		farmers = clients.people_client("Farmers")
		self.assertIsInstance(farmers, clients.BeneficiaryClient)
		self.assertEqual(
			(farmers.tokens.token_url, farmers.tokens.client_id, farmers.tokens.client_secret),
			(TOKEN_URL, "oan-campaigns", SECRET),
		)
		self.assertIsInstance(clients.people_client("Staff"), clients.StaffClient)
		with self.assertRaises(UpstreamError):
			clients.people_client("Participants")

	def test_upstream_errors(self):
		client = clients.StaffClient("https://da.example.invalid/api/v1/da-services", self.tokens, 5)
		for response, code in ((_Response({}, 503), "http_503"), (_Response({"items": "x"}), "malformed")):
			with mock.patch.object(clients.requests, "get", return_value=response):
				with self.assertRaises(UpstreamError) as caught:
					client.page(W1, None, 2)
			self.assertEqual(caught.exception.code, code)
		with self.assertRaises(UpstreamError):
			clients.StaffClient("", self.tokens, 5)

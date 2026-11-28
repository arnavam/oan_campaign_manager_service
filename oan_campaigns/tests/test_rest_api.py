"""The portal REST API (/api/v1/...): routes and schemes, roles, the campaign life cycle,
templates, settings, notifications, usage, QR. Handlers are called directly, as each role,
the way the other OAN Frappe services test theirs. Test data only."""

from contextlib import contextmanager
from unittest import mock

import frappe
from oan_auth_service.api import router as auth_router
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from oan_campaigns.rest import router
from oan_campaigns.rest.v1 import campaigns, reference, settings, templates, usage
from oan_campaigns.tests.test_campaigns import (
	AM,
	CHECKER,
	EN,
	MAKER,
	MAKER2,
	VIEWER,
	CampaignTestBase,
	as_user,
)

BOT = "https://bot.example.invalid/start"


@contextmanager
def keep_transaction():
	"""An error envelope rolls the request back; inside a test that would drop the test's own rows."""
	with mock.patch("oan_auth_service.api.utils._rollback"):
		yield


def ok(result):
	assert result.get("status") == "success", result
	return result["data"]


def refused(result, code=None):
	assert result.get("status") == "error", result
	if code:
		assert result.get("code") == code, result
	return result


def new_campaign(**values):
	body = {
		"campaign_name": "API invitation",
		"purpose": "Invitation",
		"audience": "Farmers",
		"bot_link": BOT,
		"message_en": EN,
		"message_am": AM,
		"max_parts": 1,
		**values,
	}
	return ok(campaigns.create_campaign(**body))["campaign"]


class ApiTestBase(CampaignTestBase):
	def setUp(self):
		# Each request starts with a fresh response. In a test run it is shared, and an earlier
		# file download (a CSV export) would make the error handler pass raw results through.
		frappe.local.response = frappe._dict()


class TestRoutes(ApiTestBase):
	def test_every_route_is_declared_with_its_scheme(self):
		router.ensure_routes_registered()
		declared = {
			(r["path"], m): r["auth"]
			for r in auth_router.declared_routes("oan_campaigns")
			for m in r["methods"]
		}
		expected = {
			("/api/v1/campaigns", "GET"),
			("/api/v1/campaigns", "POST"),
			("/api/v1/campaigns/<name>", "GET"),
			("/api/v1/campaigns/<name>", "PATCH"),
			("/api/v1/campaigns/<name>", "DELETE"),
			("/api/v1/campaigns/<name>/submit", "POST"),
			("/api/v1/campaigns/<name>/approve", "POST"),
			("/api/v1/campaigns/<name>/reject", "POST"),
			("/api/v1/campaigns/<name>/pause", "POST"),
			("/api/v1/campaigns/<name>/resume", "POST"),
			("/api/v1/campaigns/<name>/cancel", "POST"),
			("/api/v1/campaigns/<name>/duplicate", "POST"),
			("/api/v1/campaigns/<name>/woreda-order", "PUT"),
			("/api/v1/campaigns/<name>/statistics", "GET"),
			("/api/v1/campaigns/<name>/qr", "GET"),
			("/api/v1/campaigns/<name>/qr/download", "GET"),
			("/api/v1/campaign-templates", "GET"),
			("/api/v1/campaign-templates", "POST"),
			("/api/v1/campaign-templates/<name>/submit", "POST"),
			("/api/v1/campaign-templates/<name>/approve", "POST"),
			("/api/v1/campaign-areas", "GET"),
			("/api/v1/campaign-areas/sync", "POST"),
			("/api/v1/campaign-sponsors", "GET"),
			("/api/v1/campaign-messages/count", "POST"),
			("/api/v1/campaign-notifications", "GET"),
			("/api/v1/campaign-usage", "GET"),
			("/api/v1/campaign-settings", "GET"),
			("/api/v1/campaign-settings", "PATCH"),
			("/api/v1/campaigns/health", "GET"),
		}
		self.assertLessEqual(expected, set(declared))
		self.assertEqual(declared[("/api/v1/campaigns/health", "GET")], "public")
		for key, auth in declared.items():
			if key[0] != "/api/v1/campaigns/health":
				self.assertEqual(auth, "jwt", msg=key)

	def test_a_request_without_a_token_is_refused(self):
		from oan_auth_service.api.middleware import validate_jwt_request

		router.ensure_routes_registered()
		request = Request(EnvironBuilder(path="/api/v1/campaigns", method="GET").get_environ())
		frappe.local.request = request
		as_user("Guest")
		with self.assertRaises(frappe.AuthenticationError):
			validate_jwt_request(request)

	def test_health_is_public(self):
		as_user("Guest")
		self.assertEqual(ok(reference.get_health())["status"], "healthy")


class TestCampaignApi(ApiTestBase):
	def test_roles_for_create(self):
		as_user(MAKER)
		self.assertEqual(new_campaign()["status"], "Draft")
		for user in (VIEWER, CHECKER):
			as_user(user)
			with keep_transaction():
				refused(
					campaigns.create_campaign(campaign_name="x", purpose="Invitation", audience="Farmers"),
					"PERMISSION_DENIED",
				)

	def test_unknown_or_workflow_fields_are_refused(self):
		as_user(MAKER)
		with keep_transaction():
			refused(
				campaigns.create_campaign(
					campaign_name="x", purpose="Invitation", audience="Farmers", status="Approved"
				),
				"VALIDATION_ERROR",
			)
		name = new_campaign()["name"]
		with keep_transaction():
			refused(campaigns.update_campaign(name=name, approver=CHECKER), "VALIDATION_ERROR")

	def test_life_cycle_with_maker_and_checker(self):
		as_user(MAKER)
		created = new_campaign()
		name = created["name"]
		self.assertTrue(created["actions"]["can_submit"])
		self.assertEqual(created["messages"]["en"]["parts"], 1)
		saved = ok(campaigns.update_campaign(name=name, campaign_name="API invitation 2"))["campaign"]
		self.assertEqual(saved["campaign_name"], "API invitation 2")

		submitted = ok(campaigns.submit_campaign(name=name))["campaign"]
		self.assertEqual(submitted["status"], "Submitted")
		self.assertIsNotNone(submitted["workflow"]["submitted_on"])
		with keep_transaction():
			refused(campaigns.update_campaign(name=name, campaign_name="locked"))

		as_user(CHECKER)
		view = ok(campaigns.get_campaign(name=name))["campaign"]
		self.assertTrue(view["actions"]["can_approve"])
		self.assertFalse(view["actions"]["cannot_approve_own"])
		approved = ok(campaigns.approve_campaign(name=name))["campaign"]
		self.assertEqual((approved["status"], approved["workflow"]["approver"]), ("Approved", CHECKER))
		row = next(
			c
			for c in ok(campaigns.list_campaigns(search="API invitation 2"))["campaigns"]
			if c["name"] == name
		)
		self.assertIsNotNone(row["approved_on"])

		with keep_transaction():
			refused(campaigns.pause_campaign(name=name))  # only a Running campaign pauses
		ok(campaigns.cancel_campaign(name=name))
		self.assertEqual(frappe.db.get_value("OAN Campaign", name, "status"), "Cancelled")

	def test_maker_cannot_approve_own_even_with_both_roles(self):
		from oan_campaigns.tests.test_campaigns import BOTH

		as_user(BOTH)
		name = new_campaign()["name"]
		ok(campaigns.submit_campaign(name=name))
		view = ok(campaigns.get_campaign(name=name))["campaign"]
		self.assertTrue(view["actions"]["cannot_approve_own"])
		self.assertFalse(view["actions"]["can_approve"])
		with keep_transaction():
			refused(campaigns.approve_campaign(name=name), "PERMISSION_DENIED")

	def test_reject_needs_a_reason(self):
		as_user(MAKER)
		name = new_campaign()["name"]
		ok(campaigns.submit_campaign(name=name))
		as_user(CHECKER)
		with keep_transaction():
			refused(campaigns.reject_campaign(name=name, reason="  "), "VALIDATION_ERROR")
		rejected = ok(campaigns.reject_campaign(name=name, reason="Shorten the Amharic text"))["campaign"]
		self.assertEqual(rejected["status"], "Rejected")
		self.assertEqual(rejected["workflow"]["reject_reason"], "Shorten the Amharic text")

	def test_submit_refused_when_a_message_is_empty(self):
		as_user(MAKER)
		name = new_campaign(message_am="")["name"]
		with keep_transaction():
			refused(campaigns.submit_campaign(name=name))
		self.assertEqual(frappe.db.get_value("OAN Campaign", name, "status"), "Draft")

	def test_list_search_status_and_pages(self):
		as_user(MAKER)
		first = new_campaign(campaign_name="Alpha wave")["name"]
		new_campaign(campaign_name="Beta wave")
		ok(campaigns.submit_campaign(name=first))
		as_user(VIEWER)
		found = ok(campaigns.list_campaigns(search="Alpha"))["campaigns"]
		self.assertEqual([c["name"] for c in found], [first])
		self.assertIn("totals", found[0])
		submitted = ok(campaigns.list_campaigns(status="Submitted"))["campaigns"]
		self.assertIn(first, [c["name"] for c in submitted])
		page = campaigns.list_campaigns(page_size=1)
		self.assertEqual(len(page["data"]["campaigns"]), 1)
		self.assertTrue(page["pagination"]["has_next"])
		with keep_transaction():
			refused(campaigns.list_campaigns(status="Bogus"))

	def test_delete_only_a_never_submitted_draft(self):
		as_user(MAKER)
		name = new_campaign()["name"]
		ok(campaigns.delete_campaign(name=name))
		self.assertFalse(frappe.db.exists("OAN Campaign", name))
		other = new_campaign()["name"]
		ok(campaigns.submit_campaign(name=other))
		with keep_transaction():
			refused(campaigns.delete_campaign(name=other))

	def test_duplicate(self):
		as_user(MAKER)
		name = new_campaign()["name"]
		copy = ok(campaigns.duplicate_campaign(name=name))["campaign"]
		self.assertNotEqual(copy["name"], name)
		self.assertEqual(copy["status"], "Draft")
		self.assertEqual(copy["messages"]["en"]["text"], EN)

	def test_missing_campaign_is_not_found(self):
		as_user(VIEWER)
		with keep_transaction():
			result = refused(campaigns.get_campaign(name="CAMP-99999"))
		self.assertEqual(frappe.local.response.get("http_status_code"), 404, msg=result)

	def test_qr_link_and_file(self):
		as_user(MAKER)
		name = new_campaign()["name"]
		as_user(VIEWER)
		data = ok(campaigns.get_qr(name=name))
		self.assertTrue(data["link"].endswith("start=farmer"))
		self.assertIn("<svg", data["svg"])
		response = campaigns.download_qr(name=name, kind="png")
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.mimetype, "image/png")
		self.assertTrue(response.get_data().startswith(b"\x89PNG"))
		frappe.local.response = frappe._dict()
		with keep_transaction():
			missing = refused(campaigns.download_qr(name="CAMP-99999", kind="png"))
		self.assertEqual(missing["code"], "NOT_FOUND")

	def test_statistics_answer_for_a_draft(self):
		as_user(MAKER)
		name = new_campaign()["name"]
		as_user(VIEWER)
		data = ok(campaigns.get_campaign_statistics(name=name))["statistics"]
		self.assertEqual(data["campaign"], name)
		self.assertTrue(data["show_linked"])


class TestTemplateApi(ApiTestBase):
	def test_draft_submit_approve_and_edit_again(self):
		as_user(MAKER)
		made = ok(
			templates.create_template(template_name="API EN", language="English", text="Hello {bot_link}")
		)
		self.assertEqual(made["template"]["status"], "Draft")
		self.assertEqual(ok(templates.submit_template(name="API EN"))["template"]["status"], "Submitted")
		with keep_transaction():
			refused(templates.approve_template(name="API EN"), "PERMISSION_DENIED")
		as_user(CHECKER)
		approved = ok(templates.approve_template(name="API EN"))["template"]
		self.assertEqual((approved["status"], approved["approved_by"]), ("Approved", CHECKER))
		picker = ok(templates.list_templates(language="English", status="Approved"))["templates"]
		self.assertIn("API EN", [t["name"] for t in picker])
		as_user(MAKER)
		edited = ok(templates.update_template(name="API EN", text="Hello again {bot_link}"))["template"]
		self.assertEqual(edited["status"], "Draft")

	def test_duplicate_name_and_unknown_fields(self):
		as_user(MAKER)
		ok(templates.create_template(template_name="API AM", language="Amharic", text=AM))
		with keep_transaction():
			refused(templates.create_template(template_name="API AM", language="Amharic", text=AM))
			refused(
				templates.create_template(template_name="API X", language="Amharic", text=AM, approved=1),
				"VALIDATION_ERROR",
			)


class TestReferenceApi(ApiTestBase):
	def test_count_fills_the_link(self):
		as_user(VIEWER)
		data = ok(reference.count_message(text="Join {bot_link}", bot_link=BOT))
		self.assertEqual(data["characters"], len("Join " + BOT))
		self.assertEqual(data["parts"], 1)

	def test_notifications_for_approver_and_maker(self):
		as_user(MAKER)
		name = new_campaign()["name"]
		ok(campaigns.submit_campaign(name=name))
		self.assertNotIn(
			name, [n["campaign"] for n in ok(reference.list_notifications())["notifications"]]
		)  # not the maker's own approval request
		as_user(CHECKER)
		waiting = ok(reference.list_notifications())["notifications"]
		self.assertIn(("waiting_for_approval", name), [(n["kind"], n["campaign"]) for n in waiting])
		ok(campaigns.reject_campaign(name=name, reason="Please shorten"))
		as_user(MAKER)
		mine = ok(reference.list_notifications())["notifications"]
		self.assertIn(("campaign_rejected", name), [(n["kind"], n["campaign"]) for n in mine])
		as_user(MAKER2)
		self.assertNotIn(name, [n["campaign"] for n in ok(reference.list_notifications())["notifications"]])

	def test_areas_and_sync_roles(self):
		as_user(VIEWER)
		self.assertIn("areas", ok(reference.list_areas(level="Region")))
		with keep_transaction():
			refused(reference.sync_areas(), "PERMISSION_DENIED")
		as_user(MAKER)
		with mock.patch("frappe.enqueue") as enqueue:
			self.assertTrue(ok(reference.sync_areas())["queued"])
		enqueue.assert_called_once()


class TestUsageApi(ApiTestBase):
	def test_rows_monthly_and_totals(self):
		as_user(MAKER)
		name = new_campaign()["name"]
		frappe.set_user("Administrator")
		if not frappe.db.exists("Campaign Sponsor", "API Sponsor"):
			frappe.get_doc({"doctype": "Campaign Sponsor", "sponsor_name": "API Sponsor"}).insert()
		frappe.get_doc(
			{
				"doctype": "Campaign Usage",
				"month": "2026-11-01",
				"sponsor": "API Sponsor",
				"campaign": name,
				"parts_sent": 200,
				"parts_delivered": 150,
			}
		).insert()
		as_user(VIEWER)
		data = ok(usage.get_usage(month_from="2026-11", month_to="2026-11", sponsor="API Sponsor"))
		self.assertEqual(data["totals"], {"parts_sent": 200, "parts_delivered": 150, "delivery_rate": 0.75})
		self.assertEqual(data["monthly"][0]["month"], "2026-11")
		self.assertEqual(data["rows"][0]["campaign_name"], "API invitation")


class TestSettingsApi(ApiTestBase):
	def test_only_system_manager_and_secrets_write_only(self):
		for user in (MAKER, CHECKER, VIEWER):
			as_user(user)
			with keep_transaction():
				refused(settings.get_settings(), "PERMISSION_DENIED")
		frappe.set_user("Administrator")
		data = ok(settings.update_settings(event_token="test-event-token-not-real", bot_link=BOT))["settings"]
		self.assertTrue(data["event_token_set"])
		self.assertNotIn("event_token", data)
		self.assertEqual(data["bot_link"], BOT)
		kept = ok(settings.update_settings(event_token=""))["settings"]
		self.assertTrue(kept["event_token_set"])
		doc = frappe.get_single("OAN Campaigns Settings")
		self.assertEqual(doc.get_password("event_token"), "test-event-token-not-real")
		frappe.clear_document_cache("OAN Campaigns Settings", "OAN Campaigns Settings")


class TestHomeApi(ApiTestBase):
	"""Area filters, status counts and pick counts on the list; the Home analytics; template reject."""

	def setUp(self):
		super().setUp()
		from oan_campaigns import areas
		from oan_campaigns.tests.test_areas import FakeSource, tree

		frappe.set_user("Administrator")
		areas.sync(FakeSource(tree()))
		patcher = mock.patch.object(frappe, "enqueue")
		patcher.start()
		self.addCleanup(patcher.stop)

	def _campaign(self, name, zones=(), woredas=()):
		from oan_campaigns.tests.test_campaigns import MAKER as maker

		as_user(maker)
		return new_campaign(
			campaign_name=name,
			area_zones=list(zones),
			area_woredas=list(woredas),
		)["name"]

	def test_list_area_filters_status_counts_and_pick_counts(self):
		from oan_campaigns.tests.test_areas import R1, R2, W1, W4, Z1

		one = self._campaign("Area one", zones=[Z1])
		two = self._campaign("Area two", woredas=[W4])
		ok(campaigns.submit_campaign(name=two))
		as_user(VIEWER)
		data = ok(campaigns.list_campaigns(region=R1))
		self.assertEqual([c["name"] for c in data["campaigns"]], [one])
		self.assertEqual((data["campaigns"][0]["zones"], data["campaigns"][0]["woredas"]), (1, 0))
		self.assertEqual(ok(campaigns.list_campaigns(woredas=W1))["campaigns"][0]["name"], one)
		both = ok(campaigns.list_campaigns(search="Area", status="Submitted"))
		self.assertEqual([c["name"] for c in both["campaigns"]], [two])
		# The chips count every status inside the other filters.
		self.assertEqual((both["status_counts"]["Draft"], both["status_counts"]["Submitted"]), (1, 1))
		self.assertEqual(ok(campaigns.list_campaigns(region=R2, status="Draft"))["campaigns"], [])
		self.assertEqual(ok(campaigns.list_campaigns(woredas="XT999999"))["campaigns"], [])

	def test_overview_sums_the_filtered_rows(self):
		from oan_campaigns.rest.v1 import overview
		from oan_campaigns.tests.test_areas import R1, W1, Z1

		name = self._campaign("Overview one", zones=[Z1])
		frappe.set_user("Administrator")
		rows = frappe.get_all("Campaign Woreda", filters={"campaign": name}, pluck="name")
		self.assertEqual(len(rows), 2)
		for row, numbers in zip(
			rows,
			(
				{"targeted": 10, "queued": 8, "failed": 2, "linked": 3},
				{"targeted": 5, "queued": 4, "retried_messages": 1, "retry_attempts": 2},
			),
			strict=True,
		):
			frappe.db.set_value("Campaign Woreda", row, numbers)
		as_user(VIEWER)
		data = ok(overview.get_overview(region=R1))
		self.assertEqual(data["campaigns"], 1)
		self.assertEqual((data["breakdown"]["targeted"], data["breakdown"]["queued"]), (15, 12))
		self.assertEqual(data["kpis"]["failure_rate"], round(2 / 12, 4))
		self.assertEqual(data["kpis"]["new_bot_links"], 3)
		self.assertEqual(
			data["retries"], {"messages_retried": 1, "retried_share": round(1 / 12, 4), "total_attempts": 2}
		)
		self.assertEqual(data["kpis"]["active_campaigns"], 0)
		only_one = ok(overview.get_overview(woredas=W1))
		self.assertIn(only_one["breakdown"]["targeted"], (10, 5))
		self.assertEqual(ok(overview.get_overview(region="XT77"))["campaigns"], 0)
		with keep_transaction():
			refused(overview.get_overview(region=R1, status="Bogus"))

	def test_template_reject_returns_to_draft(self):
		as_user(MAKER)
		ok(templates.create_template(template_name="Reject me", language="English", text="Hi {bot_link}"))
		ok(templates.submit_template(name="Reject me"))
		with keep_transaction():
			refused(templates.reject_template(name="Reject me"), "PERMISSION_DENIED")
		as_user(CHECKER)
		self.assertEqual(ok(templates.reject_template(name="Reject me"))["template"]["status"], "Draft")
		with keep_transaction():
			refused(templates.reject_template(name="Reject me"))  # a draft cannot be rejected


class TestSettingsBotLink(ApiTestBase):
	def test_submit_uses_the_settings_bot_link_when_the_campaign_has_none(self):
		frappe.set_user("Administrator")
		settings = frappe.get_single("OAN Campaigns Settings")
		settings.bot_link = BOT
		settings.save()
		frappe.clear_document_cache("OAN Campaigns Settings", "OAN Campaigns Settings")
		as_user(MAKER)
		name = new_campaign(bot_link=None)["name"]
		self.assertEqual(ok(campaigns.submit_campaign(name=name))["campaign"]["status"], "Submitted")
		frappe.clear_document_cache("OAN Campaigns Settings", "OAN Campaigns Settings")

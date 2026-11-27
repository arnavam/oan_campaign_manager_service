"""Statistics: the roll-up from fixture outbox rows, area filters, linked counts, sponsor
usage, CSV export, who may see what, and the QR code.

Outbox rows are written straight into the connector's OAN Message table (no sending).
Bot Services is a fake. QR images are decoded with zxing-cpp. Test data only:
+251900000xxx, example.invalid, area codes starting with XT.
"""

import io
from datetime import datetime
from unittest import mock

import frappe

from oan_campaigns import areas, clients, qr, statistics, waves
from oan_campaigns.tests.test_areas import R1, R2, W1, W2, W3, W4, Z1, Z2, FakeSource, tree
from oan_campaigns.tests.test_campaigns import MAKER, VIEWER, CampaignTestBase, as_user

LINK = "https://bot.example.invalid/start"
NOBODY = "nobody.test@example.invalid"
_seq = iter(range(1, 10_000))


class StatisticsTestBase(CampaignTestBase):
	def setUp(self):
		frappe.set_user("Administrator")
		areas.sync(FakeSource(tree()))
		patcher = mock.patch.object(frappe, "enqueue")
		patcher.start()
		self.addCleanup(patcher.stop)

	def campaign(self, status="Running", purpose="Invitation", audience="Farmers", **values):
		doc = self.new_campaign(purpose=purpose, audience=audience, **values)
		frappe.db.set_value("OAN Campaign", doc.name, "status", status)
		as_user("Administrator")
		return doc.name

	def plan(self, campaign, *codes):
		for order, code in enumerate(codes, start=1):
			zone = frappe.db.get_value("OAN Area", code, "parent_oan_area")
			row = frappe.get_doc(
				{
					"doctype": "Campaign Woreda",
					"campaign": campaign,
					"woreda_code": code,
					"zone": zone,
					"region": frappe.db.get_value("OAN Area", zone, "parent_oan_area"),
					"wave_order": order,
				}
			)
			row.insert(ignore_permissions=True)

	def recipient(
		self,
		campaign,
		woreda,
		*,
		oan_status=None,
		state="accepted",
		attempts=1,
		code=None,
		provider=None,
		error_code=None,
		parts=1,
		queued_at=None,
		no_phone=False,
	):
		n = next(_seq)
		message = None
		if not no_phone:
			message = f"OANMSG-ST-{n:05d}"
			doc = frappe.new_doc("OAN Message")
			doc.update(
				{
					"name": message,
					"recipient": f"+251900000{n % 1000:03d}",
					"text": "test",
					"purpose": "broadcast",
					"source_reference": f"campaign:{campaign}:woreda:{woreda}:{n}",
					"state": state,
					"oan_status": oan_status,
					"attempts": attempts,
					"oan_failure_code": code,
					"oan_provider_status": provider,
					"error_code": error_code,
				}
			)
			doc.db_insert()
		frappe.get_doc(
			{
				"doctype": "Campaign Recipient",
				"name": f"CR-ST-{n:05d}",
				"campaign": campaign,
				"woreda_code": woreda,
				"person_reference": f"FR-ST-{n:05d}",
				"language": "Amharic",
				"state": "No Phone" if no_phone else "Queued",
				"oan_message": message,
				"sms_parts": 0 if no_phone else parts,
				"queued_at": None if no_phone else (queued_at or datetime(2026, 11, 20, 9, 0)),
			}
		).db_insert()

	def row(self, campaign, code):
		return frappe.get_doc("Campaign Woreda", {"campaign": campaign, "woreda_code": code})

	def fixture(self):
		name = self.campaign()
		self.plan(name, W1, W2)
		self.recipient(name, W1, oan_status="delivered")
		self.recipient(name, W1, oan_status="failed", code="E101", provider="UNDELIV")
		self.recipient(name, W1, oan_status="failed", code="E101", provider="UNDELIV")
		self.recipient(name, W1, oan_status="failed", code="E205", provider="REJECTD", attempts=3)
		self.recipient(name, W1, oan_status="expired", attempts=2)
		self.recipient(name, W1, no_phone=True)
		self.recipient(name, W2, oan_status="sent")
		self.recipient(name, W2, oan_status="accepted")
		self.recipient(name, W2, state="rejected", error_code="invalid_recipient")
		statistics.rollup_campaign(name)
		return name


class TestRollup(StatisticsTestBase):
	def test_counts_retries_and_failures_by_gateway_code(self):
		name = self.fixture()
		w1, w2 = self.row(name, W1), self.row(name, W2)
		self.assertEqual(
			(w1.targeted, w1.no_phone, w1.queued, w1.sent, w1.delivered, w1.failed, w1.expired),
			(6, 1, 5, 1, 1, 3, 1),
		)
		self.assertEqual((w1.retried_messages, w1.retry_attempts), (2, 3))  # 3 attempts and 2 attempts
		self.assertEqual(
			[(f.failure_code, f.provider_status, f.count) for f in w1.failures],
			[("E101", "UNDELIV", 2), ("E205", "REJECTD", 1)],
		)
		self.assertEqual((w2.queued, w2.sent, w2.delivered, w2.failed), (3, 1, 0, 1))
		self.assertEqual([(f.failure_code, f.count) for f in w2.failures], [("invalid_recipient", 1)])
		self.assertIsNotNone(w1.rolled_up_on)

	def test_a_second_roll_up_replaces_the_counts(self):
		name = self.fixture()
		frappe.db.set_value("OAN Message", {"oan_failure_code": "E205"}, "oan_status", "delivered")
		statistics.rollup_campaign(name)
		w1 = self.row(name, W1)
		self.assertEqual((w1.failed, w1.delivered), (2, 2))
		self.assertEqual([(f.failure_code, f.count) for f in w1.failures], [("E101", 2)])

	def test_events_outside_the_plan_get_a_statistics_only_row(self):
		name = self.campaign()  # no plan rows: an always-on event campaign
		self.recipient(name, W3, oan_status="delivered")
		self.recipient(name, None, oan_status="sent")
		statistics.rollup_campaign(name)
		self.assertEqual(self.row(name, W3).events_only, 1)
		self.assertEqual(self.row(name, statistics.NO_WOREDA).sent, 1)
		# The waves never read those rows: the always-on campaign is not completed.
		settings = frappe.get_single("OAN Campaigns Settings")
		self.assertIn(
			waves.run_campaign(name, settings, datetime(2026, 11, 20, 9, 0)), ("no_woredas", "outside_hours")
		)
		self.assertEqual(frappe.db.get_value("OAN Campaign", name, "status"), "Running")

	def test_nobody_edits_counts(self):
		name = self.fixture()
		row = self.row(name, W1)
		row.delivered, row.failed = 99, 0
		row.save(ignore_permissions=True)
		row.reload()
		self.assertEqual((row.delivered, row.failed), (1, 3))


class TestFilters(StatisticsTestBase):
	def test_totals_roll_up_to_the_chosen_level(self):
		name = self.campaign()
		self.plan(name, W1, W2, W3, W4)
		for code in (W1, W2, W3, W4):
			self.recipient(name, code, oan_status="delivered")
		self.recipient(name, W3, oan_status="delivered")
		statistics.rollup_campaign(name)
		get = statistics.get_statistics
		self.assertEqual(get(name)["totals"]["delivered"], 5)  # nothing chosen: the whole campaign
		self.assertEqual(get(name, region=R1)["totals"]["delivered"], 4)
		self.assertEqual(get(name, region=R2)["totals"]["delivered"], 1)
		zone = get(name, zones=[Z1])
		self.assertEqual(
			([r["woreda_code"] for r in zone["rows"]], zone["totals"]["delivered"]), ([W1, W2], 2)
		)
		self.assertEqual(get(name, zones=f'["{Z2}"]')["totals"]["delivered"], 2)  # as the page sends it
		self.assertEqual(get(name, zones=[Z1], woredas=[W2])["totals"]["delivered"], 1)
		self.assertEqual(sum(d["delivered"] for d in get(name, zones=[Z2])["daily"]), 2)


class TestLinked(StatisticsTestBase):
	def setUp(self):
		super().setUp()
		frappe.db.set_single_value(
			"OAN Campaigns Settings", "bot_services_url", "https://bot.example.invalid"
		)
		self.addCleanup(frappe.clear_cache, doctype="OAN Campaigns Settings")
		frappe.clear_cache(doctype="OAN Campaigns Settings")
		self.bot = mock.Mock()
		self.bot.counts.return_value = {
			W1: {"farmer_links": 7, "staff_links": 2},
			W2: {"farmer_links": 3, "staff_links": 0},
		}
		patcher = mock.patch.object(clients, "bot_services_client", return_value=self.bot)
		patcher.start()
		self.addCleanup(patcher.stop)

	def test_invitation_gets_linked_counts_since_its_start(self):
		name = self.campaign(start_time=datetime(2026, 11, 20, 8, 0))
		self.plan(name, W1, W2)
		statistics.rollup_campaign(name)
		self.bot.counts.assert_called_once_with("2026-11-20")
		self.assertEqual((self.row(name, W1).linked, self.row(name, W2).linked), (7, 3))
		data = statistics.get_statistics(name)
		self.assertTrue(data["show_linked"])
		self.assertEqual(data["totals"]["linked"], 10)

	def test_staff_campaign_counts_staff_links(self):
		name = self.campaign(audience="Staff", start_time=datetime(2026, 11, 20, 8, 0))
		self.plan(name, W1)
		statistics.rollup_campaign(name)
		self.assertEqual(self.row(name, W1).linked, 2)

	def test_announcement_has_no_linked_column(self):
		name = self.campaign(purpose="Announcement", start_time=datetime(2026, 11, 20, 8, 0))
		self.plan(name, W1)
		statistics.rollup_campaign(name)
		self.bot.counts.assert_not_called()
		data = statistics.get_statistics(name)
		self.assertFalse(data["show_linked"])
		self.assertNotIn("linked", data["columns"])
		self.assertNotIn("linked", data["totals"])

	def test_bot_services_down_keeps_the_last_counts(self):
		name = self.campaign(start_time=datetime(2026, 11, 20, 8, 0))
		self.plan(name, W1)
		statistics.rollup_campaign(name)
		self.bot.counts.side_effect = clients.UpstreamError("http_503")
		statistics.rollup_campaign(name)
		self.assertEqual(self.row(name, W1).linked, 7)


class TestUsage(StatisticsTestBase):
	def test_parts_sent_and_delivered_by_month(self):
		sponsor = frappe.get_doc({"doctype": "Campaign Sponsor", "sponsor_name": "Sponsor ST"}).insert(
			ignore_permissions=True
		)
		name = self.campaign(sponsor=sponsor.name)
		self.plan(name, W1)
		october, november = datetime(2026, 10, 30, 9, 0), datetime(2026, 11, 2, 9, 0)
		self.recipient(name, W1, oan_status="delivered", parts=2, queued_at=october)
		self.recipient(name, W1, oan_status="sent", parts=2, queued_at=october)
		self.recipient(name, W1, oan_status="failed", parts=2, queued_at=october)
		self.recipient(name, W1, oan_status="delivered", parts=3, queued_at=november)
		statistics.rollup_campaign(name)
		usage = {
			str(u.month): (u.sponsor, u.parts_sent, u.parts_delivered)
			for u in statistics.get_usage(campaign=name)
		}
		self.assertEqual(usage, {"2026-10-01": (sponsor.name, 4, 2), "2026-11-01": (sponsor.name, 3, 3)})
		self.assertEqual(len(statistics.get_usage(month_from="2026-11-15", campaign=name)), 1)
		statistics.rollup_campaign(name)  # again: no second row per month
		self.assertEqual(frappe.db.count("Campaign Usage", {"campaign": name}), 2)


class TestAccessAndExport(StatisticsTestBase):
	def test_viewer_sees_and_exports_and_nobody_else(self):
		name = self.fixture()
		as_user(VIEWER)
		self.assertEqual(statistics.get_statistics(name)["totals"]["failed"], 4)
		statistics.export_woredas(name, zones=[Z1])
		self.assertEqual(frappe.response["type"], "download")
		lines = frappe.response["filecontent"].splitlines()
		self.assertTrue(lines[0].startswith("woreda_code,woreda,zone,state,skipped,targeted"))
		self.assertTrue(lines[-1].startswith("TOTAL"))
		statistics.export_usage()
		self.assertTrue(
			frappe.response["filecontent"].startswith("month,sponsor,campaign,parts_sent,parts_delivered")
		)
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			statistics.get_statistics(name)
		with self.assertRaises(frappe.PermissionError):
			statistics.export_usage()

	def test_csv_cells_are_not_formulas(self):
		self.assertEqual(statistics.to_csv(["a"], [["=1+1"], ["fine"]]).splitlines()[1:], ["'=1+1", "fine"])


class TestQR(StatisticsTestBase):
	def decode(self, png: bytes) -> str:
		import zxingcpp
		from PIL import Image

		found = zxingcpp.read_barcodes(Image.open(io.BytesIO(png)))
		self.assertEqual(len(found), 1)
		return found[0].text

	def test_link_carries_the_audience_tag(self):
		self.assertEqual(qr.tagged_link(LINK, "Farmers"), LINK + "?start=farmer")
		self.assertEqual(qr.tagged_link(LINK, "Staff"), LINK + "?start=staff")
		self.assertEqual(
			qr.tagged_link(LINK + "?start=old&x=1", "Participants"), LINK + "?x=1&start=participant"
		)

	def test_png_decodes_back_to_the_exact_link(self):
		for audience, tag in (("Farmers", "farmer"), ("Staff", "staff"), ("Participants", "participant")):
			name = self.campaign(audience=audience, bot_link="https://t.me/oan_example_bot")
			link = qr.campaign_link(name)
			self.assertEqual(link, f"https://t.me/oan_example_bot?start={tag}")
			self.assertEqual(self.decode(qr.make(link, "png")), link)

	def test_manager_and_viewer_download_and_nobody_else(self):
		name = self.campaign(bot_link="https://t.me/oan_example_bot")
		for user in (MAKER, VIEWER):
			as_user(user)
			qr.qr_download(name, "png")
			self.assertEqual(frappe.response["filename"], f"{name}-qr.png")
			self.assertEqual(
				self.decode(frappe.response["filecontent"]), "https://t.me/oan_example_bot?start=farmer"
			)
			qr.qr_download(name, "svg")
			self.assertIn(b"<svg", frappe.response["filecontent"])
			preview = qr.qr_preview(name)
			self.assertEqual(preview["link"], "https://t.me/oan_example_bot?start=farmer")
			self.assertNotIn("+2519", preview["svg"])  # the public link only
		with self.assertRaises(frappe.ValidationError):
			qr.qr_download(name, "gif")
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			qr.qr_preview(name)

"""Campaign areas: the OAN Area sync, the picker queries, the expansion into the wave plan,
reordering, the approval rule, woredas added by the sync, and who may press Sync now.

Master Data is a fake source; the two real sources are checked against stubbed HTTP.
Area codes start with XT so they never meet real ones. Test data only.
"""

from unittest import mock

import frappe

from oan_campaigns import areas, clients
from oan_campaigns.areas import Unit
from oan_campaigns.clients import UpstreamError
from oan_campaigns.tests.test_campaigns import CHECKER, MAKER, VIEWER, CampaignTestBase, as_user

R1, R2 = "XT04", "XT01"
Z1, Z2, Z3 = "XT0403", "XT0404", "XT0101"
W1, W2, W3, W4 = "XT040301", "XT040302", "XT040401", "XT010101"


def tree(**changes):
	"""Two regions, three zones, four woredas; ``changes`` replaces or adds units by code."""
	units = {
		"Region": [Unit(R1, "Region One", None, True), Unit(R2, "Region Two", None, True)],
		"Zone": [
			Unit(Z1, "Zone One", R1, True),
			Unit(Z2, "Zone Two", R1, True),
			Unit(Z3, "Zone Three", R2, True),
		],
		"Woreda": [
			Unit(W1, "Woreda One", Z1, True),
			Unit(W2, "Woreda Two", Z1, True),
			Unit(W3, "Woreda Three", Z2, True),
			Unit(W4, "Woreda Four", Z3, True),
		],
	}
	for level, rows in changes.items():
		units[level] = rows
	return units


class FakeSource:
	def __init__(self, units):
		self._units = units

	def units(self, level):
		return list(self._units[level])


class AreasTestBase(CampaignTestBase):
	def setUp(self):
		frappe.set_user("Administrator")
		areas.sync(FakeSource(tree()))
		patcher = mock.patch.object(frappe, "enqueue")  # the estimate job and Sync now
		self.enqueue = patcher.start()
		self.addCleanup(patcher.stop)

	def campaign(self, zones=(), woredas=(), **values):
		return self.new_campaign(
			area_zones=[{"zone": z} for z in zones], area_woredas=[{"woreda": w} for w in woredas], **values
		)

	def plan(self, name):
		return frappe.get_all(
			"Campaign Woreda",
			filters={"campaign": name},
			fields=["woreda_code", "zone", "region", "wave_order", "added_by_sync", "state"],
			order_by="wave_order asc",
		)

	def codes(self, name):
		return [r.woreda_code for r in self.plan(name)]


class TestSync(AreasTestBase):
	def test_sync_creates_the_tree(self):
		self.assertEqual(
			frappe.db.get_value("OAN Area", W1, ["level", "parent_oan_area", "active"]), ("Woreda", Z1, 1)
		)
		self.assertEqual(frappe.db.get_value("OAN Area", Z1, "parent_oan_area"), R1)
		self.assertIsNone(frappe.db.get_value("OAN Area", R1, "parent_oan_area"))
		self.assertEqual(frappe.db.get_value("OAN Area", Z1, "is_group"), 1)
		self.assertIsNotNone(frappe.db.get_single_value(clients.SETTINGS, "areas_last_synced_on"))

	def test_removed_or_retired_areas_are_deactivated_not_deleted(self):
		woredas = [u for u in tree()["Woreda"] if u.code not in (W2, W3)] + [
			Unit(W3, "Woreda Three", Z2, False)
		]
		counts = areas.sync(FakeSource(tree(Woreda=woredas)))
		self.assertEqual(frappe.db.get_value("OAN Area", W2, "active"), 0)  # no longer listed
		self.assertEqual(frappe.db.get_value("OAN Area", W3, "active"), 0)  # listed as retired
		self.assertTrue(frappe.db.exists("OAN Area", W2))
		self.assertEqual(counts["deactivated"], 2)
		counts = areas.sync(FakeSource(tree()))  # back again
		self.assertEqual(frappe.db.get_value("OAN Area", W2, "active"), 1)
		self.assertEqual(counts["reactivated"], 2)

	def test_an_empty_level_changes_nothing(self):
		with self.assertRaises(UpstreamError):
			areas.sync(FakeSource(tree(Woreda=[])))
		self.assertEqual(frappe.db.get_value("OAN Area", W1, "active"), 1)

	def test_an_area_without_a_listed_parent_is_skipped(self):
		woredas = [*tree()["Woreda"], Unit("XT999901", "Orphan", "XT9999", True)]
		counts = areas.sync(FakeSource(tree(Woreda=woredas)))
		self.assertEqual(counts["orphans"], 1)
		self.assertFalse(frappe.db.exists("OAN Area", "XT999901"))

	def test_codes_in_either_format(self):
		self.assertEqual(areas.bare_code("woreda-ET040801"), "ET040801")
		self.assertEqual(areas.bare_code("ET040801"), "ET040801")
		self.assertEqual(areas.api_code("ET040801", "Woreda", "Level-prefixed unit id"), "woreda-ET040801")
		self.assertEqual(areas.api_code("ET040801", "Woreda", "Bare P-code"), "ET040801")


class TestPicker(AreasTestBase):
	def query(self, fn, txt="", **filters):
		return [r[0] for r in fn("OAN Area", txt, "name", 0, 50, filters)]

	def test_region_filter_limits_zones(self):
		self.assertEqual(sorted(self.query(areas.zone_query, region=R1)), [Z1, Z2])
		self.assertEqual(self.query(areas.zone_query, region=R2), [Z3])
		self.assertEqual(sorted(self.query(areas.zone_query)), sorted([Z1, Z2, Z3]))

	def test_woredas_follow_the_region_and_zones_with_search(self):
		self.assertEqual(self.query(areas.woreda_query, region=R1), [W1, W2, W3])
		self.assertEqual(self.query(areas.woreda_query, region=R1, zones=[Z2]), [W3])
		self.assertEqual(self.query(areas.woreda_query, txt="Two", region=R1), [W2])
		frappe.db.set_value("OAN Area", W2, "active", 0)
		self.assertEqual(self.query(areas.woreda_query, zones=[Z1]), [W1])  # inactive ones are not offered


class TestPlan(AreasTestBase):
	def test_zone_pick_expands_to_its_woredas(self):
		doc = self.campaign(zones=[Z1])
		plan = self.plan(doc.name)
		self.assertEqual([r.woreda_code for r in plan], [W1, W2])
		self.assertEqual({(r.zone, r.region, r.state) for r in plan}, {(Z1, R1, "Waiting")})
		self.enqueue.assert_called()  # the estimate of people is counted in the background

	def test_overlap_is_counted_once(self):
		doc = self.campaign(zones=[Z1], woredas=[W1, W4])
		self.assertEqual(self.codes(doc.name), [W4, W1, W2])  # region XT01 sorts before XT04

	def test_default_order_and_reorder(self):
		doc = self.campaign(zones=[Z1, Z2, Z3])
		self.assertEqual(self.codes(doc.name), [W4, W1, W2, W3])  # region, zone, woreda code
		doc.set_woreda_order([W3, W1])
		self.assertEqual(self.codes(doc.name), [W3, W1, W4, W2])
		doc.reload()
		doc.area_woredas = []
		doc.area_zones = [r for r in doc.area_zones if r.zone != Z3]  # drop a zone: its woreda goes
		doc.save()
		self.assertEqual(self.codes(doc.name), [W3, W1, W2])
		doc.append("area_zones", {"zone": Z3})  # add it back: with an order set by hand, it goes last
		doc.save()
		self.assertEqual(self.codes(doc.name), [W3, W1, W2, W4])

	def test_only_a_manager_reorders_and_only_while_editable(self):
		doc = self.campaign(zones=[Z1])
		as_user(VIEWER)
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc("OAN Campaign", doc.name).set_woreda_order([W2])
		as_user(MAKER)
		frappe.db.set_value("OAN Campaign", doc.name, "status", "Running")
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc("OAN Campaign", doc.name).set_woreda_order([W2])
		row = frappe.get_doc("Campaign Woreda", {"campaign": doc.name, "woreda_code": W2})
		row.wave_order = 1
		with self.assertRaises(frappe.ValidationError):  # nor through the row itself
			row.save(ignore_permissions=True)

	def test_changing_the_areas_after_approval_returns_to_draft(self):
		doc = self.approved_campaign()
		doc.append("area_zones", {"zone": Z1})
		doc.save()
		doc.reload()
		self.assertEqual(doc.status, "Draft")
		self.assertEqual(self.codes(doc.name), [W1, W2])
		doc = self.approved_campaign()
		doc.area_region = R2  # the filter is not a pick: no new approval needed
		doc.save()
		doc.reload()
		self.assertEqual(doc.status, "Approved")


class TestSyncJoinsCampaigns(AreasTestBase):
	def test_a_woreda_added_by_sync_joins_a_running_campaign_at_the_end(self):
		running = self.campaign(zones=[Z1], woredas=[W4]).name
		by_woreda = self.campaign(woredas=[W1, W2]).name  # picked woredas, not the zone
		frappe.db.set_value("OAN Campaign", running, "status", "Running")
		frappe.db.set_value("OAN Campaign", by_woreda, "status", "Running")
		new = Unit("XT040303", "Woreda New", Z1, True)
		counts = areas.sync(FakeSource(tree(Woreda=[*tree()["Woreda"], new])))
		self.assertEqual(counts["joined_campaigns"], 1)
		plan = self.plan(running)
		self.assertEqual([r.woreda_code for r in plan], [W4, W1, W2, "XT040303"])
		self.assertEqual((plan[-1].added_by_sync, plan[-1].state), (1, "Waiting"))
		self.assertEqual(self.codes(by_woreda), [W1, W2])
		comments = frappe.get_all(
			"Comment",
			filters={"reference_doctype": "OAN Campaign", "reference_name": running, "comment_type": "Info"},
			pluck="content",
		)
		self.assertTrue(any("XT040303" in c and "added by sync" in c for c in comments))

	def test_a_draft_takes_new_woredas_on_its_next_save_only(self):
		draft = self.campaign(zones=[Z1])
		areas.sync(FakeSource(tree(Woreda=[*tree()["Woreda"], Unit("XT040304", "Woreda Later", Z1, True)])))
		self.assertEqual(self.codes(draft.name), [W1, W2])
		draft.reload()
		draft.save()
		self.assertEqual(self.codes(draft.name), [W1, W2, "XT040304"])


class TestSyncNow(AreasTestBase):
	def test_manager_may_sync_now_and_viewer_may_not(self):
		as_user(MAKER)
		self.assertEqual(areas.sync_now(), {"queued": True})
		self.assertEqual(self.enqueue.call_args.args[0], "oan_campaigns.areas.run_scheduled_sync")
		for user in (VIEWER, CHECKER):
			as_user(user)
			with self.assertRaises(frappe.PermissionError):
				areas.sync_now()

	def test_viewer_sees_the_last_sync_time(self):
		as_user(VIEWER)
		self.assertIsNotNone(areas.last_sync()["synced_on"])


class _Response:
	def __init__(self, body, status=200):
		self.status_code, self._body = status, body

	def json(self):
		return self._body


class TestSources(AreasTestBase):
	def test_public_catalogue(self):
		pages = [
			_Response(
				{
					"total": 2,
					"page": 1,
					"page_size": 1000,
					"units": [
						{
							"unit_id": "woreda-ET040801",
							"name": "A",
							"parent_unit_id": "zone-ET0408",
							"status": "ACTIVE",
						},
						{
							"unit_id": "woreda-ET040802",
							"name": "B",
							"parent_unit_id": "zone-ET0408",
							"status": "RETIRED",
						},
					],
				}
			)
		]
		source = areas.PublicCatalogueSource("https://master-data.example.invalid", 5)
		with mock.patch.object(areas.requests, "get", side_effect=pages) as get:
			units = source.units("Woreda")
		self.assertEqual(get.call_args.args[0], "https://master-data.example.invalid/public/geography/units")
		self.assertEqual(get.call_args.kwargs["params"]["level"], "woreda")
		self.assertEqual(get.call_args.kwargs["params"]["include_retired"], "true")
		self.assertEqual(
			units,
			[
				Unit("ET040801", "A", "ET0408", True, "woreda-ET040801"),
				Unit("ET040802", "B", "ET0408", False, "woreda-ET040802"),
			],
		)

	def test_geo_api(self):
		def ok(payload, pages=1):
			return _Response(
				{
					"response_header": {"response_status": "SUCCESS"},
					"response_body": {
						"response_payload": payload,
						"pagination_response": {"number_of_pages": pages},
					},
				}
			)

		answers = [
			ok([{"level_id": "l3", "level_mnemonic": "woreda"}]),
			ok(
				[
					{
						"level_value_id": "ET040801",
						"level_value_mnemonic": "A",
						"parent_level_value_id": "ET0408",
					}
				],
				2,
			),
			ok(
				[
					{
						"level_value_id": "ET040802",
						"level_value_mnemonic": "B",
						"parent_level_value_id": "ET0408",
					}
				],
				2,
			),
		]
		source = areas.GeoApiSource("https://master-data.example.invalid", "tok", 5)
		with mock.patch.object(areas.requests, "post", side_effect=answers) as post:
			units = source.units("Woreda")
		self.assertEqual([u.code for u in units], ["ET040801", "ET040802"])
		calls = post.call_args_list
		self.assertEqual(calls[1].args[0], "https://master-data.example.invalid/geo/get_geo_level_values")
		self.assertEqual(calls[1].kwargs["json"]["request_body"]["request_payload"], {"level_id": "l3"})
		self.assertEqual(calls[2].kwargs["json"]["request_body"]["pagination_request"]["current_page"], 2)
		headers, cookies = calls[1].kwargs["headers"], calls[1].kwargs["cookies"]
		self.assertEqual(headers["Authorization"], "Bearer tok")
		self.assertEqual(headers["X-CSRF-Token"], cookies["X-CSRF-Token"])

	def test_beneficiary_api_gets_the_configured_code_format(self):
		tokens = mock.Mock(token=mock.Mock(return_value="t"))
		client = clients.BeneficiaryClient("https://farmer-registry.example.invalid", tokens, 5)
		client.code_format = "Level-prefixed unit id"
		with mock.patch.object(
			clients.requests, "get", return_value=_Response({"items": [], "next_cursor": None})
		) as get:
			client.page("ET040801", None, 10)
		self.assertEqual(get.call_args.kwargs["params"]["code"], "woreda-ET040801")

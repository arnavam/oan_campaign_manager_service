"""site_settings.sync: OAN Campaigns Settings (and the connector's settings) from the deploy
environment, as the Helm site-settings Job runs it. Test data only."""

import json
import os
import unittest
from unittest import mock

import frappe
from frappe.utils.password import get_decrypted_password

from oan_campaigns import site_settings

SETTINGS = site_settings.SETTINGS


class TestSiteSettings(unittest.TestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		patcher = mock.patch.dict("os.environ")
		patcher.start()
		self.addCleanup(patcher.stop)
		for name in (site_settings.SETTINGS_ENV, *site_settings.SECRET_ENVS.values()):
			os.environ.pop(name, None)
		self.commit = mock.patch.object(frappe.db, "commit")
		self.commit.start()
		self.addCleanup(self.commit.stop)

	def tearDown(self):
		frappe.db.rollback()
		frappe.clear_document_cache(SETTINGS, SETTINGS)

	def test_writes_fields_and_secrets(self):
		os.environ[site_settings.SETTINGS_ENV] = json.dumps(
			{"bot_link": "https://bot.example.invalid/start", "daily_cap": 9000, "beneficiary_base_url": ""}
		)
		os.environ["OAN_CAMPAIGNS_EVENT_TOKEN"] = "test-event-token-not-real"
		with mock.patch("oan_messaging_connector.site_settings.sync_settings") as connector:
			site_settings.sync()
		connector.assert_called_once()
		doc = frappe.get_single(SETTINGS)
		self.assertEqual((doc.bot_link, doc.daily_cap), ("https://bot.example.invalid/start", 9000))
		self.assertEqual(
			get_decrypted_password(SETTINGS, SETTINGS, "event_token"), "test-event-token-not-real"
		)

	def test_secret_in_the_json_is_refused(self):
		os.environ[site_settings.SETTINGS_ENV] = json.dumps({"event_token": "x"})
		with self.assertRaises(frappe.ValidationError):
			site_settings.campaign_values()

	def test_unknown_field_is_refused(self):
		os.environ[site_settings.SETTINGS_ENV] = json.dumps({"no_such_field": 1})
		with self.assertRaises(frappe.ValidationError):
			site_settings.campaign_values()

	def test_nothing_set_writes_nothing(self):
		self.assertEqual(site_settings.campaign_values(), {})

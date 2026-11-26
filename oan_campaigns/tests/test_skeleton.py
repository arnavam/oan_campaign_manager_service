"""Skeleton checks: the app loads and declares the connector it sends through."""

import unittest

import frappe


class TestSkeleton(unittest.TestCase):
	def test_app_is_installed_with_connector(self):
		apps = frappe.get_installed_apps()
		self.assertIn("oan_campaigns", apps)
		self.assertIn("oan_messaging_connector", apps)

	def test_connector_is_required(self):
		self.assertIn("oan_messaging_connector", frappe.get_hooks("required_apps", app_name="oan_campaigns"))

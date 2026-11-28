"""Skeleton checks: the app loads and declares the apps it needs (sign-in and sending)."""

import unittest

import frappe


class TestSkeleton(unittest.TestCase):
	def test_app_is_installed_with_required_apps(self):
		apps = frappe.get_installed_apps()
		self.assertIn("oan_campaigns", apps)
		self.assertIn("oan_messaging_connector", apps)
		self.assertIn("oan_auth_service", apps)

	def test_connector_is_required(self):
		self.assertIn("oan_messaging_connector", frappe.get_hooks("required_apps", app_name="oan_campaigns"))

	def test_auth_service_is_required(self):
		self.assertIn("oan_auth_service", frappe.get_hooks("required_apps", app_name="oan_campaigns"))

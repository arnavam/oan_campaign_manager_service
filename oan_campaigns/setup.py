"""Roles of the app. Created on install and on every migrate; safe to run again."""

import frappe

ROLES = ("Campaign Manager", "Campaign Approver", "Campaign Viewer")


def ensure_roles() -> None:
	for role in ROLES:
		if not frappe.db.exists("Role", role):
			frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(
				ignore_permissions=True
			)

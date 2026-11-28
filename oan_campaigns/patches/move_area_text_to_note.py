"""The free-text ``areas`` field became the Zones and Woredas picker. Its old text is kept in
the read-only ``area_note`` and the old column is cleared. Every campaign that had text is
moved, whatever its status, so nothing is lost; only drafts are expected to have any."""

import frappe


def execute():
	if not frappe.db.has_column("OAN Campaign", "areas"):
		return
	rows = frappe.db.sql(
		"select name, areas from `tabOAN Campaign` where coalesce(areas, '') != ''", as_dict=True
	)
	for row in rows:
		frappe.db.set_value("OAN Campaign", row.name, "area_note", row.areas, update_modified=False)
	frappe.db.sql("update `tabOAN Campaign` set areas = null where coalesce(areas, '') != ''")

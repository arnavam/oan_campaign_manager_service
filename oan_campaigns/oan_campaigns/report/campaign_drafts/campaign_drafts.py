import frappe
from frappe import _


def execute(filters=None):
	columns = [
		{
			"label": _("Campaign"),
			"fieldname": "name",
			"fieldtype": "Link",
			"options": "OAN Campaign",
			"width": 130,
		},
		{"label": _("Name"), "fieldname": "campaign_name", "fieldtype": "Data", "width": 220},
		{"label": _("Audience"), "fieldname": "audience", "fieldtype": "Data", "width": 110},
		{"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 90},
		{"label": _("Last changed"), "fieldname": "modified", "fieldtype": "Datetime", "width": 160},
		{
			"label": _("Changed by"),
			"fieldname": "modified_by",
			"fieldtype": "Link",
			"options": "User",
			"width": 180,
		},
		{"label": _("Rejection reason"), "fieldname": "reject_reason", "fieldtype": "Data", "width": 260},
	]
	data = frappe.get_list(
		"OAN Campaign",
		filters={"status": ["in", ["Draft", "Rejected"]]},
		fields=[c["fieldname"] for c in columns],
		order_by="modified desc",
	)
	return columns, data

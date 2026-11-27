import frappe
from frappe import _
from frappe.model.document import Document

EDITABLE = ("Draft", "Rejected")
PLAN_FIELDS = ("campaign", "woreda_code", "wave_order")


class CampaignWoreda(Document):
	def validate(self):
		"""The plan (which woredas, in which order) changes only while the campaign can be
		edited, or through the plan code itself (expansion, the area sync)."""
		if self.is_new() or self.flags.from_plan:
			return
		if not any(self.has_value_changed(f) for f in PLAN_FIELDS):
			return
		status = frappe.db.get_value("OAN Campaign", self.campaign, "status")
		if status not in EDITABLE:
			frappe.throw(_("The plan of a campaign that is {0} cannot be changed.").format(_(status)))
		if self.has_value_changed("wave_order"):
			frappe.db.set_value(
				"OAN Campaign", self.campaign, "woreda_order_custom", 1, update_modified=False
			)

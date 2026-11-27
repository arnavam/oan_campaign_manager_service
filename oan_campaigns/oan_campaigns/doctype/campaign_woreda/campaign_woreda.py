import frappe
from frappe import _
from frappe.model.document import Document

EDITABLE = ("Draft", "Rejected")
PLAN_FIELDS = ("campaign", "woreda_code", "wave_order")
# Written only by the waves and the statistics roll-up; nobody edits them by hand.
COUNT_FIELDS = (
	"targeted",
	"no_phone",
	"skipped",
	"queued",
	"sent",
	"delivered",
	"failed",
	"expired",
	"linked",
	"retried_messages",
	"retry_attempts",
	"rolled_up_on",
	"events_only",
)


class CampaignWoreda(Document):
	def validate(self):
		"""The plan (which woredas, in which order) changes only while the campaign can be
		edited, or through the plan code itself (expansion, the area sync). Counts are
		kept as the waves and the roll-up wrote them."""
		if self.is_new():
			return
		if not self.flags.counts_writer:
			before = self.get_doc_before_save()
			for field in COUNT_FIELDS:
				self.set(field, before.get(field))
			self.set("failures", [row.as_dict() for row in before.get("failures") or []])
		if self.flags.from_plan:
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

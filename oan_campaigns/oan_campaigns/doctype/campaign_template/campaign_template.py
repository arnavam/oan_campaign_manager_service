import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

from oan_campaigns import messages

APPROVER = "Campaign Approver"
APPROVAL_FIELDS = ("approved", "approved_by", "approved_on")


class CampaignTemplate(Document):
	def validate(self):
		self.sms_parts = messages.measure(messages.fill(self.text))["parts"]
		if self.flags.approving:
			return
		before = None if self.is_new() else self.get_doc_before_save()
		if before is None:
			self._clear_approval()
		elif self.has_value_changed("text") or self.has_value_changed("language"):
			self._clear_approval()  # changed text needs a new approval
		else:
			for field in APPROVAL_FIELDS:  # a form or API save cannot approve
				self.set(field, before.get(field))

	def _clear_approval(self):
		self.approved, self.approved_by, self.approved_on = 0, None, None

	@frappe.whitelist()
	def approve(self):
		if APPROVER not in frappe.get_roles():
			frappe.throw(_("You need the role {0} to do this.").format(APPROVER), frappe.PermissionError)
		self.reload()
		self.approved, self.approved_by, self.approved_on = 1, frappe.session.user, now_datetime()
		# Only this save may set the approval; reload() keeps flags, so clear it after.
		self.flags.approving = True
		try:
			self.save(ignore_permissions=True)
		finally:
			self.flags.approving = False
		return self.name


@frappe.whitelist()
def get_text(template: str, language: str) -> str:
	"""Text of an approved template, for "start from template". Managers cannot use others."""
	frappe.has_permission("Campaign Template", "read", throw=True)
	approved, template_language, text = frappe.db.get_value(
		"Campaign Template", template, ["approved", "language", "text"]
	)
	if not approved:
		frappe.throw(_("Template {0} is not approved yet.").format(template))
	if template_language != language:
		frappe.throw(_("Template {0} is not an {1} template.").format(template, language))
	return text

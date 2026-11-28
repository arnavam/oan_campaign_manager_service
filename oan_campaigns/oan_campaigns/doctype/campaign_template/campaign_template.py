import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

from oan_campaigns import messages

MANAGER, APPROVER = "Campaign Manager", "Campaign Approver"
APPROVAL_FIELDS = ("approved", "approved_by", "approved_on")
SUBMISSION_FIELDS = ("submitted", "submitted_by", "submitted_on")


class CampaignTemplate(Document):
	def validate(self):
		self.sms_parts = messages.measure(messages.fill(self.text))["parts"]
		if self.flags.approving:
			return
		before = None if self.is_new() else self.get_doc_before_save()
		if before is None:
			self._clear_approval()
			self._clear_submission()
		elif self.has_value_changed("text") or self.has_value_changed("language"):
			# Changed text needs a new approval, and is a draft again until it is submitted.
			self._clear_approval()
			self._clear_submission()
		else:
			for field in (*APPROVAL_FIELDS, *SUBMISSION_FIELDS):  # a form or API save cannot set them
				self.set(field, before.get(field))

	@property
	def status(self) -> str:
		"""Draft, Submitted or Approved: what the Templates screen shows."""
		if self.approved:
			return "Approved"
		return "Submitted" if self.submitted else "Draft"

	def _clear_approval(self):
		self.approved, self.approved_by, self.approved_on = 0, None, None

	def _clear_submission(self):
		self.submitted, self.submitted_by, self.submitted_on = 0, None, None

	def _save_flagged(self):
		# Only this save may set the approval or submission; reload() keeps flags, so clear it after.
		self.flags.approving = True
		try:
			self.save(ignore_permissions=True)
		finally:
			self.flags.approving = False

	@frappe.whitelist()
	def submit_for_approval(self):
		"""Ask a Campaign Approver to approve the template (Campaign Manager)."""
		if MANAGER not in frappe.get_roles():
			frappe.throw(_("You need the role {0} to do this.").format(MANAGER), frappe.PermissionError)
		self.reload()
		if self.approved:
			frappe.throw(_("Template {0} is already approved.").format(self.name))
		if not (self.text or "").strip():
			frappe.throw(_("A template needs a text before it is submitted."))
		self.submitted, self.submitted_by, self.submitted_on = 1, frappe.session.user, now_datetime()
		self._save_flagged()
		return self.name

	@frappe.whitelist()
	def reject(self):
		"""Send a submitted template back to Draft (Campaign Approver); the maker edits it."""
		if APPROVER not in frappe.get_roles():
			frappe.throw(_("You need the role {0} to do this.").format(APPROVER), frappe.PermissionError)
		self.reload()
		if not self.submitted or self.approved:
			frappe.throw(_("Only a submitted template can be rejected."))
		self._clear_submission()
		self._save_flagged()
		return self.name

	@frappe.whitelist()
	def approve(self):
		if APPROVER not in frappe.get_roles():
			frappe.throw(_("You need the role {0} to do this.").format(APPROVER), frappe.PermissionError)
		self.reload()
		self.approved, self.approved_by, self.approved_on = 1, frappe.session.user, now_datetime()
		self._save_flagged()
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

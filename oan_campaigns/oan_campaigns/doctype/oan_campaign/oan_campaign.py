import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

from oan_campaigns import areas, messages

MANAGER, APPROVER = "Campaign Manager", "Campaign Approver"

# What the Manager edits. A change to any of these after approval sends the campaign back to Draft.
CONTENT_FIELDS = (
	"campaign_name",
	"purpose",
	"audience",
	"sponsor",
	"bot_link",
	"max_parts",
	"en_template",
	"am_template",
	"message_en",
	"message_am",
	"start_time",
	"daily_cap",
	"sending_from",
	"sending_to",
)
# Set only by the life cycle methods, never by a form or API save.
WORKFLOW_FIELDS = ("status", "reject_reason", "maker", "approver", "approved_on", "ever_submitted")
# Content may be edited in these states only.
EDITABLE = ("Draft", "Rejected")


class OANCampaign(Document):
	def before_insert(self):
		self._reset_workflow()
		self.maker = frappe.session.user

	def validate(self):
		messages.clean_max_parts(self.max_parts)
		self._check_templates()
		if self.is_new():
			return
		before = self.get_doc_before_save()
		if self.flags.allow_transition:
			return
		for field in WORKFLOW_FIELDS:  # a form or API save cannot move the campaign on
			self.set(field, before.get(field))
		if not any(self.has_value_changed(f) for f in CONTENT_FIELDS) and not self._areas_changed(before):
			return
		if before.status == "Approved":
			# The approver must always see the exact text that goes out.
			self.status, self.approver, self.approved_on = "Draft", None, None
			frappe.msgprint(
				_("The campaign was changed after approval. It is a Draft again and needs a new approval."),
				alert=True,
			)
		elif before.status not in EDITABLE:
			frappe.throw(_("A campaign that is {0} cannot be edited.").format(_(before.status)))

	def on_update(self):
		# The plan follows the area picks while the campaign can be edited (Draft, Rejected,
		# and an Approved campaign that an edit just returned to Draft).
		if self.status in EDITABLE:
			areas.expand_plan(self)

	def on_trash(self):
		if self.ever_submitted or self.status != "Draft":
			frappe.throw(_("Only a draft that was never submitted can be deleted."))
		frappe.db.delete("Campaign Target Area", {"campaign": self.name})

	def _areas_changed(self, before) -> bool:
		"""The area picks differ from the saved ones."""

		def picks(doc):
			return sorted(r.area for r in doc.get("areas") or [] if r.area)

		return picks(self) != picks(before)

	def _reset_workflow(self):
		self.status, self.reject_reason = "Draft", None
		self.approver, self.approved_on, self.ever_submitted = None, None, 0

	def _check_templates(self):
		for field, language in (("en_template", "English"), ("am_template", "Amharic")):
			name = self.get(field)
			if not name or not (self.is_new() or self.has_value_changed(field)):
				continue
			approved, template_language = frappe.db.get_value(
				"Campaign Template", name, ["approved", "language"]
			)
			if not approved or template_language != language:
				frappe.throw(_("Template {0} is not an approved {1} template.").format(name, _(language)))

	# ----- life cycle

	def _move(self, to, allowed_from, roles, **values):
		"""One checked step of the life cycle. ``roles``: who may take it (any one of them)."""
		if not set(roles) & set(frappe.get_roles()):
			frappe.throw(
				_("You need the role {0} to do this.").format(" {0} ".format(_("or")).join(roles)),
				frappe.PermissionError,
			)
		self.reload()
		if self.status not in allowed_from:
			frappe.throw(_("A campaign that is {0} cannot be moved to {1}.").format(_(self.status), _(to)))
		self.status = to
		self.update(values)
		self._save_transition()
		return self.status

	def _save_transition(self):
		"""Save one life cycle step. The flag that lets it past the edit rules lives only for
		this save: reload() keeps flags, so a later ordinary save of the same object must
		meet every rule again."""
		self.flags.allow_transition = True
		try:
			self.save(ignore_permissions=True)
		finally:
			self.flags.allow_transition = False

	@frappe.whitelist()
	def submit_for_approval(self):
		self.reload()
		if self.status not in EDITABLE:
			frappe.throw(_("Only a Draft or a Rejected campaign can be submitted."))
		messages.check_ready(self)
		self._move(
			"Submitted",
			EDITABLE,
			[MANAGER],
			maker=frappe.session.user,
			reject_reason=None,
			ever_submitted=1,
		)
		self._notify_approvers()
		return self.status

	@frappe.whitelist()
	def approve(self):
		self.reload()
		if frappe.session.user == self.maker:
			frappe.throw(_("The maker and the approver must be different people."), frappe.PermissionError)
		return self._move(
			"Approved", ("Submitted",), [APPROVER], approver=frappe.session.user, approved_on=now_datetime()
		)

	@frappe.whitelist()
	def reject(self, reason: str):
		if not (reason or "").strip():
			frappe.throw(_("Give a reason for the rejection."))
		self._move("Rejected", ("Submitted",), [APPROVER], reject_reason=reason.strip())
		self._notify_maker(_("Campaign rejected: {0}").format(self.campaign_name), reason.strip())
		return self.status

	@frappe.whitelist()
	def pause(self):
		self._move("Paused", ("Running",), [MANAGER, APPROVER])
		self._notify_maker(_("Campaign paused: {0}").format(self.campaign_name))
		return self.status

	@frappe.whitelist()
	def resume(self):
		return self._move("Running", ("Paused",), [MANAGER, APPROVER])

	@frappe.whitelist()
	def cancel_campaign(self):
		return self._move("Cancelled", ("Approved", "Running", "Paused"), [APPROVER])

	@frappe.whitelist()
	def set_woreda_order(self, codes: list | str):
		"""Reorder the wave plan (Manager, while the campaign can be edited). ``codes``: woreda
		codes in the new order; any other woreda of the plan follows them."""
		if MANAGER not in frappe.get_roles():
			frappe.throw(_("You need the role {0} to do this.").format(MANAGER), frappe.PermissionError)
		self.reload()
		if self.status not in EDITABLE:
			frappe.throw(_("A campaign that is {0} cannot be edited.").format(_(self.status)))
		if isinstance(codes, str):
			codes = frappe.parse_json(codes)
		areas.set_order(self.name, [str(c) for c in codes or []])

	@frappe.whitelist()
	def duplicate(self):
		"""A new Draft with this campaign's message and settings."""
		if MANAGER not in frappe.get_roles():
			frappe.throw(_("You need the role {0} to do this.").format(MANAGER), frappe.PermissionError)
		new = frappe.copy_doc(self)
		new.campaign_name = _("{0} (copy)").format(self.campaign_name)[:140]
		for field in ("en_template", "am_template"):  # copied text stays, the template link does not
			new.set(field, None)
		new.woreda_order_custom = 0  # the copy's plan starts from the default order
		new.insert()
		return new.name

	# Used by the scheduler in a later change; the roles above do not apply to it.
	def mark_running(self):
		self.reload()
		if self.status != "Approved":
			frappe.throw(_("Only an Approved campaign can start."))
		self.status = "Running"
		self._save_transition()
		self._notify_maker(_("Campaign started sending: {0}").format(self.campaign_name))

	def _notify_approvers(self):
		from oan_auth_service.api.v1.notifications import notify_users

		approvers = frappe.get_all(
			"Has Role", filters={"role": APPROVER, "parenttype": "User"}, pluck="parent"
		)
		notify_users(
			approvers,
			_("Campaign waiting for approval: {0}").format(self.campaign_name),
			doctype=self.doctype,
			docname=self.name,
		)

	def _notify_maker(self, subject: str, message: str | None = None):
		if not self.maker:
			return
		from oan_auth_service.api.v1.notifications import notify_users

		notify_users([self.maker], subject, message=message, doctype=self.doctype, docname=self.name)

	def mark_completed(self):
		self.reload()
		if self.status != "Running":
			frappe.throw(_("Only a Running campaign can complete."))
		self.status = "Completed"
		self._save_transition()

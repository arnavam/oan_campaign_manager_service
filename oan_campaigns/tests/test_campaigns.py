"""Campaign records: roles, maker and checker, edit after approval, part counting,
duplicate, drafts and template approval. Test data only."""

import unittest

import frappe

from oan_campaigns import messages

MAKER = "maker.test@example.invalid"
MAKER2 = "maker2.test@example.invalid"
CHECKER = "checker.test@example.invalid"
VIEWER = "viewer.test@example.invalid"
BOTH = "both.test@example.invalid"
USERS = {
	BOTH: ["Campaign Manager", "Campaign Approver"],
	MAKER: "Campaign Manager",
	MAKER2: "Campaign Manager",
	CHECKER: "Campaign Approver",
	VIEWER: "Campaign Viewer",
}

EN = "Join the farmers bot: {bot_link}"
AM = "ወደ ቦቱ ይግቡ: {bot_link}"  # Amharic sample
LONG_AM = "ሰላም " * 38  # 152 Unicode characters: 3 parts (2 parts hold 134)


def make_user(email, role):
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": email.split(".")[0], "send_welcome_email": 0}
		).insert(ignore_permissions=True)
	user = frappe.get_doc("User", email)
	user.roles = []
	user.add_roles(*([role] if isinstance(role, str) else role))


def as_user(user):
	frappe.set_user(user)


class CampaignTestBase(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		for role in ("Campaign Manager", "Campaign Approver", "Campaign Viewer"):
			if not frappe.db.exists("Role", role):
				frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(
					ignore_permissions=True
				)
		for email, role in USERS.items():
			make_user(email, role)
		# The test users must outlive the rollback that ends each test.
		frappe.db.commit()  # nosemgrep

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def new_campaign(self, user=MAKER, **values):
		as_user(user)
		doc = frappe.get_doc(
			{
				"doctype": "OAN Campaign",
				"campaign_name": "Test invitation",
				"purpose": "Invitation",
				"audience": "Farmers",
				"bot_link": "https://bot.example.invalid/start",
				"message_en": EN,
				"message_am": AM,
				"max_parts": 1,
				**values,
			}
		)
		doc.insert()
		return doc

	def approved_campaign(self):
		doc = self.new_campaign()
		doc.submit_for_approval()
		as_user(CHECKER)
		doc.reload()
		doc.approve()
		as_user(MAKER)
		doc.reload()
		return doc


class TestRoles(CampaignTestBase):
	def test_roles_exist(self):
		for role in ("Campaign Manager", "Campaign Approver", "Campaign Viewer"):
			self.assertTrue(frappe.db.exists("Role", role))

	def test_manager_can_create_viewer_and_approver_cannot(self):
		self.assertEqual(self.new_campaign().status, "Draft")
		for user in (VIEWER, CHECKER):
			as_user(user)
			self.assertFalse(frappe.has_permission("OAN Campaign", "create"))
			self.assertFalse(frappe.has_permission("OAN Campaign", "write"))
			self.assertTrue(frappe.has_permission("OAN Campaign", "read"))

	def test_approver_cannot_edit_content(self):
		doc = self.new_campaign()
		as_user(CHECKER)
		doc.reload()
		doc.message_en = "Changed"
		self.assertRaises(frappe.PermissionError, doc.save)

	def test_viewer_cannot_submit_or_approve(self):
		doc = self.new_campaign()
		as_user(VIEWER)
		doc.reload()
		self.assertRaises(frappe.PermissionError, doc.submit_for_approval)

	def test_manager_cannot_approve(self):
		doc = self.new_campaign()
		doc.submit_for_approval()
		as_user(MAKER2)
		doc.reload()
		self.assertRaises(frappe.PermissionError, doc.approve)

	def test_form_save_cannot_set_status(self):
		doc = self.new_campaign()
		doc.status = "Approved"
		doc.approver = CHECKER
		doc.save()
		doc.reload()
		self.assertEqual(doc.status, "Draft")
		self.assertIsNone(doc.approver)


class TestLifeCycle(CampaignTestBase):
	def test_maker_cannot_approve_own_campaign(self):
		# A user who holds both roles may still not check their own work.
		doc = self.new_campaign(user=BOTH)
		doc.submit_for_approval()
		doc.reload()
		self.assertRaises(frappe.PermissionError, doc.approve)
		self.assertEqual(frappe.db.get_value("OAN Campaign", doc.name, "status"), "Submitted")

	def test_approve_records_approver_and_time(self):
		doc = self.new_campaign()
		doc.submit_for_approval()
		as_user(CHECKER)
		doc.reload()
		doc.approve()
		doc.reload()
		self.assertEqual((doc.status, doc.approver, doc.maker), ("Approved", CHECKER, MAKER))
		self.assertTrue(doc.approved_on)

	def test_reject_needs_reason_and_is_shown(self):
		doc = self.new_campaign()
		doc.submit_for_approval()
		as_user(CHECKER)
		doc.reload()
		self.assertRaises(frappe.ValidationError, doc.reject, "  ")
		doc.reject("Wrong woreda list")
		doc.reload()
		self.assertEqual((doc.status, doc.reject_reason), ("Rejected", "Wrong woreda list"))
		# The Manager fixes it and submits again; the old reason is cleared.
		as_user(MAKER)
		doc.reload()
		doc.message_en = "Join the bot: {bot_link}"
		doc.save()
		doc.submit_for_approval()
		doc.reload()
		self.assertEqual((doc.status, doc.reject_reason), ("Submitted", None))

	def test_submitted_is_locked(self):
		doc = self.new_campaign()
		doc.submit_for_approval()
		doc.reload()
		doc.message_en = "Other text"
		self.assertRaises(frappe.ValidationError, doc.save)

	def test_edit_after_approval_resets_to_draft(self):
		doc = self.approved_campaign()
		self.assertEqual(doc.status, "Approved")
		doc.message_am = "አዲስ ጽሑፍ {bot_link}"
		doc.save()
		doc.reload()
		self.assertEqual(doc.status, "Draft")
		self.assertIsNone(doc.approver)
		self.assertIsNone(doc.approved_on)

	def test_pause_resume_cancel(self):
		doc = self.approved_campaign()
		doc.mark_running()
		doc.pause()  # Manager may pause
		doc.reload()
		self.assertEqual(doc.status, "Paused")
		doc.resume()
		doc.reload()
		self.assertEqual(doc.status, "Running")
		self.assertRaises(frappe.PermissionError, doc.cancel_campaign)  # Manager may not cancel
		as_user(CHECKER)
		doc.cancel_campaign()
		doc.reload()
		self.assertEqual(doc.status, "Cancelled")
		self.assertRaises(frappe.ValidationError, doc.resume)

	def test_running_campaign_cannot_be_edited(self):
		doc = self.approved_campaign()
		doc.mark_running()
		doc.message_en = "Late change"
		self.assertRaises(frappe.ValidationError, doc.save)

	def test_complete(self):
		doc = self.approved_campaign()
		doc.mark_running()
		doc.mark_completed()
		doc.reload()
		self.assertEqual(doc.status, "Completed")


class TestMessages(CampaignTestBase):
	def test_english_parts(self):
		self.assertEqual(messages.measure("a" * 160)["parts"], 1)
		self.assertEqual(messages.measure("a" * 161)["parts"], 2)
		self.assertEqual(messages.measure("a" * 306)["parts"], 2)  # 2 x 153
		self.assertEqual(messages.measure("a" * 307)["parts"], 3)
		m = messages.measure("Hello")
		self.assertEqual(
			(m["characters"], m["encoding"], m["single_limit"], m["part_limit"]), (5, "GSM-7", 160, 153)
		)

	def test_amharic_parts(self):
		self.assertEqual(messages.measure("ሰ" * 70)["parts"], 1)
		self.assertEqual(messages.measure("ሰ" * 71)["parts"], 2)
		self.assertEqual(messages.measure("ሰ" * 134)["parts"], 2)  # 2 x 67
		self.assertEqual(messages.measure("ሰ" * 135)["parts"], 3)
		self.assertEqual(messages.measure("ሰላም")["encoding"], "Unicode")
		self.assertEqual(messages.measure("")["parts"], 0)

	def test_link_is_counted_as_filled(self):
		text = "a" * 150 + " {bot_link}"
		self.assertEqual(
			messages.measure(messages.fill(text, "https://bot.example.invalid/start"))["parts"], 2
		)
		self.assertEqual(messages.measure(messages.fill(text, "x"))["parts"], 1)

	def test_count_and_preview_endpoints(self):
		as_user(MAKER)
		self.assertEqual(messages.count_message("ሰላም")["parts"], 1)
		p = messages.preview(EN, AM, "https://bot.example.invalid/start")
		self.assertIn("https://bot.example.invalid/start", p["English"]["text"])
		self.assertNotIn("{bot_link}", p["Amharic"]["text"])

	def test_submit_refused_when_a_language_is_empty(self):
		for field in ("message_en", "message_am"):
			doc = self.new_campaign(**{field: ""})
			self.assertRaises(frappe.ValidationError, doc.submit_for_approval)
			self.assertEqual(frappe.db.get_value("OAN Campaign", doc.name, "status"), "Draft")

	def test_submit_refused_when_over_max_parts(self):
		doc = self.new_campaign(message_am=LONG_AM, max_parts=2)
		self.assertRaises(frappe.ValidationError, doc.submit_for_approval)
		doc.max_parts = 3
		doc.save()
		doc.submit_for_approval()
		self.assertEqual(frappe.db.get_value("OAN Campaign", doc.name, "status"), "Submitted")

	def test_submit_refused_when_link_missing(self):
		doc = self.new_campaign(bot_link="")
		self.assertRaises(frappe.ValidationError, doc.submit_for_approval)

	def test_max_parts_must_be_1_to_3(self):
		for bad in (0, 4):
			self.assertRaises(frappe.ValidationError, self.new_campaign, max_parts=bad)


class TestDrafts(CampaignTestBase):
	def test_duplicate_makes_new_draft(self):
		doc = self.approved_campaign()
		as_user(MAKER2)
		new_name = doc.duplicate()
		new = frappe.get_doc("OAN Campaign", new_name)
		self.assertNotEqual(new.name, doc.name)
		self.assertEqual(new.status, "Draft")
		self.assertEqual(
			(new.message_en, new.message_am, new.max_parts), (doc.message_en, doc.message_am, doc.max_parts)
		)
		self.assertEqual(new.maker, MAKER2)
		self.assertIsNone(new.approver)
		self.assertFalse(new.ever_submitted)
		self.assertEqual(frappe.db.get_value("OAN Campaign", doc.name, "status"), "Approved")

	def test_viewer_cannot_duplicate(self):
		doc = self.new_campaign()
		as_user(VIEWER)
		doc.reload()
		self.assertRaises(frappe.PermissionError, doc.duplicate)

	def test_delete_only_never_submitted_draft(self):
		doc = self.new_campaign()
		doc.delete()
		self.assertFalse(frappe.db.exists("OAN Campaign", doc.name))
		kept = self.new_campaign()
		kept.submit_for_approval()
		as_user(CHECKER)
		kept.reload()
		kept.reject("No")
		as_user(MAKER)
		kept.reload()
		self.assertRaises(frappe.ValidationError, kept.delete)  # rejected: it was submitted once

	def test_drafts_report(self):
		from oan_campaigns.oan_campaigns.report.campaign_drafts.campaign_drafts import execute

		draft = self.new_campaign(campaign_name="Draft one")
		other = self.new_campaign(campaign_name="Submitted one")
		other.submit_for_approval()
		as_user(VIEWER)
		columns, data = execute()
		names = {row["name"] for row in data}
		self.assertIn(draft.name, names)
		self.assertNotIn(other.name, names)
		self.assertEqual(
			[c["fieldname"] for c in columns][:6],
			["name", "campaign_name", "audience", "status", "modified", "modified_by"],
		)
		self.assertEqual(next(r for r in data if r["name"] == draft.name)["modified_by"], MAKER)


class TestTemplates(CampaignTestBase):
	def new_template(self, name="Welcome EN", language="English", text="Welcome. {bot_link}"):
		as_user(MAKER)
		return frappe.get_doc(
			{"doctype": "Campaign Template", "template_name": name, "language": language, "text": text}
		).insert()

	def test_template_needs_approval_before_use(self):
		t = self.new_template()
		self.assertEqual((t.approved, t.sms_parts), (0, 1))
		self.assertRaises(frappe.ValidationError, self.new_campaign, en_template=t.name)
		from oan_campaigns.oan_campaigns.doctype.campaign_template.campaign_template import get_text

		self.assertRaises(frappe.ValidationError, get_text, t.name, "English")
		as_user(CHECKER)
		t.reload()
		t.approve()
		t.reload()
		self.assertEqual((t.approved, t.approved_by), (1, CHECKER))
		as_user(MAKER)
		self.assertEqual(get_text(t.name, "English"), "Welcome. {bot_link}")
		self.assertEqual(self.new_campaign(en_template=t.name).en_template, t.name)

	def test_manager_cannot_approve_template(self):
		t = self.new_template()
		self.assertRaises(frappe.PermissionError, t.approve)
		t.approved = 1
		t.save()
		t.reload()
		self.assertEqual(t.approved, 0)

	def test_language_must_match(self):
		t = self.new_template(name="Welcome AM", language="Amharic", text="እንኳን ደህና መጡ")
		as_user(CHECKER)
		t.reload()
		t.approve()
		self.assertRaises(frappe.ValidationError, self.new_campaign, en_template=t.name)

	def test_editing_approved_template_needs_new_approval(self):
		t = self.new_template()
		as_user(CHECKER)
		t.reload()
		t.approve()
		as_user(MAKER)
		t.reload()
		t.text = "New wording {bot_link}"
		t.save()
		t.reload()
		self.assertEqual((t.approved, t.approved_by), (0, None))

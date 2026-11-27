import frappe
from frappe import _
from frappe.model.document import Document

MAX_BATCH = 500  # the DA backend's R6 page limit; the beneficiary API takes up to 1,000


class OANCampaignsSettings(Document):
	def validate(self):
		from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

		if (self.daily_cap or 0) < 1:
			frappe.throw(_("The daily cap must be 1 or more SMS parts."))
		if not 1 <= (self.batch_size or 0) <= MAX_BATCH:
			frappe.throw(_("The batch per run must be from 1 to {0}.").format(MAX_BATCH))
		if (self.scheduler_interval_minutes or 0) < 1:
			frappe.throw(_("The scheduler interval must be 1 minute or more."))
		if (self.http_timeout_seconds or 0) < 1:
			frappe.throw(_("The upstream timeout must be 1 second or more."))
		if str(self.sending_to or "") == str(self.sending_from or ""):
			frappe.throw(_("Sending From and Sending To must differ."))
		try:
			ZoneInfo(self.time_zone or "")
		except (ZoneInfoNotFoundError, ValueError):
			frappe.throw(_("Unknown time zone {0}.").format(self.time_zone))
		for field, audience in (
			("farmers_event_campaign", "Farmers"),
			("staff_event_campaign", "Staff"),
			("participants_event_campaign", "Participants"),
		):
			name = self.get(field)
			if name and frappe.db.get_value("OAN Campaign", name, "audience") != audience:
				frappe.throw(_("Campaign {0} is not for {1}.").format(name, _(audience)))

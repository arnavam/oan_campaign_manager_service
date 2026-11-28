"""Message rules: SMS character and part counting, placeholder filling and checks.

Part counting is the connector's own ``sms_parts`` (GSM-7 160/153, Unicode 70/67), so the
number shown here is the number the connector will enforce when it sends.
"""

import frappe
from frappe import _
from oan_messaging_connector.sms import GSM7_BASIC, GSM7_EXTENSION, sms_parts

MIN_PARTS, MAX_PARTS = 1, 3
PLACEHOLDER = "{bot_link}"
SAMPLE_LINK = "https://bot.example.invalid/start"
LANGUAGES = (("English", "message_en"), ("Amharic", "message_am"))


def fill(text: str | None, bot_link: str | None = None) -> str:
	"""``text`` with the placeholders replaced. An empty bot link shows a sample link."""
	return (text or "").replace(PLACEHOLDER, (bot_link or "").strip() or SAMPLE_LINK)


def measure(text: str | None) -> dict:
	"""Characters, encoding, size and SMS parts of ``text`` (already filled)."""
	text = text or ""
	gsm = all(c in GSM7_BASIC or c in GSM7_EXTENSION for c in text)
	if gsm:
		size = sum(2 if c in GSM7_EXTENSION else 1 for c in text)
		single, per_part = 160, 153
	else:
		size = sum(len(c.encode("utf-16-le")) // 2 for c in text)
		single, per_part = 70, 67
	return {
		"characters": len(text),
		"encoding": "GSM-7" if gsm else "Unicode",
		"size": size,
		"single_limit": single,
		"part_limit": per_part,
		"parts": sms_parts(text) if text else 0,
	}


@frappe.whitelist()
def count_message(text: str | None = None, bot_link: str | None = None) -> dict:
	"""Live count for the editor: the text is counted as it will be sent, with the link filled."""
	frappe.has_permission("OAN Campaign", "read", throw=True)
	return measure(fill(text, bot_link))


@frappe.whitelist()
def preview(message_en: str | None = None, message_am: str | None = None, bot_link: str | None = None):
	"""Both messages as a phone shows them, with the fields filled."""
	frappe.has_permission("OAN Campaign", "read", throw=True)
	out = {}
	for key, text in (("English", message_en), ("Amharic", message_am)):
		filled = fill(text, bot_link)
		out[key] = {"text": filled, **measure(filled)}
	return out


def check_ready(doc) -> None:
	"""Refuse a campaign whose message is empty, over ``max_parts`` or has no bot link to fill."""
	max_parts = clean_max_parts(doc.max_parts)
	# The link that will be sent: the campaign's own, else the one in OAN Campaigns Settings
	# (the same fallback the waves and the QR code use).
	link = (doc.bot_link or "").strip() or (
		frappe.get_cached_doc("OAN Campaigns Settings").bot_link or ""
	).strip()
	for language, fieldname in LANGUAGES:
		text = (doc.get(fieldname) or "").strip()
		if not text:
			frappe.throw(
				_("The {0} message is empty. Write both messages before submitting.").format(_(language))
			)
		if PLACEHOLDER in text and not link:
			frappe.throw(
				_("The {0} message uses {1} but the bot link is empty.").format(_(language), PLACEHOLDER)
			)
		parts = measure(fill(text, link))["parts"]
		if parts > max_parts:
			frappe.throw(
				_(
					"The {0} message needs {1} SMS parts. Only {2} allowed. Shorten it or allow more parts."
				).format(_(language), parts, max_parts)
			)


def clean_max_parts(value) -> int:
	try:
		parts = int(value)
	except (TypeError, ValueError):
		parts = 0
	if not MIN_PARTS <= parts <= MAX_PARTS:
		frappe.throw(_("Allowed SMS parts must be from {0} to {1}.").format(MIN_PARTS, MAX_PARTS))
	return parts

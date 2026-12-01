"""Registration events: invite one newly registered person through the always-on campaign.

``POST /api/method/oan_campaigns.api.registration_event``

How a registry's change reaches this app is not decided yet (a change feed or a hook in
the registry), so the endpoint is generic. The caller sends the token from OAN Campaigns
Settings ("Registration Event Token") in the ``X-OAN-Event-Token`` header and a JSON body:

    {
        "event_id": "farmer-registry:approved:FR-0001",   // unique per event, 1 to 140 characters
        "audience": "Farmers",                            // Farmers | Staff | Participants
        "person_reference": "FR-0001",                    // the same reference the waves use
        "phone": "+251900000101",                         // optional: none means No Phone
        "language": "en",                                 // optional: en gives English, else Amharic
        "woreda_code": "ET040801"                         // optional: for the woreda statistics
    }

The person is added to the audience's always-on invitation campaign named in the
settings. It waits for the campaign's sending hours and counts toward its daily cap.
Answers ``{"result": ...}``:

* ``queued``: the SMS is queued; ``no_phone``: recorded, nothing sent;
* ``waiting``: outside the sending hours or at the campaign's daily cap. The row keeps
  the phone until the scheduler queues the SMS in the next sending hours, then clears it;
  ``not_queued``: recorded, the connector did not queue it (it logged why);
* ``duplicate``: this event id was handled before (nothing new is done);
* ``already_invited``: the person is already in the campaign (nothing is recorded).

A campaign that is not set or not Running answers 409 and records nothing, so the caller
can send the event again later. The phone is never logged. It is kept on the Campaign
Recipient row (a hidden field) only while the invitation waits, and cleared once the SMS is
queued, or when the campaign is Cancelled or Completed.
"""

from __future__ import annotations

import hmac
import re

import frappe
from frappe import _
from frappe.utils import now_datetime

from oan_campaigns import waves
from oan_campaigns.clients import SETTINGS, Person, language_of

HEADER = "X-OAN-Event-Token"
AUDIENCE_FIELDS = {
	"Farmers": "farmers_event_campaign",
	"Staff": "staff_event_campaign",
	"Participants": "participants_event_campaign",
}
EVENT_ID = re.compile(r"^[\w.:@/-]{1,140}$")
REFERENCE = re.compile(r"^[\w.:@/-]{1,140}$")
WOREDA_CODE = re.compile(r"^[A-Za-z0-9_-]{2,32}$")
FIELDS = {"event_id", "audience", "person_reference", "phone", "language", "woreda_code"}


class BadEvent(frappe.ValidationError):
	http_status_code = 400


class NotAccepted(frappe.ValidationError):
	"""The event cannot be taken now (no campaign, or not Running); send it again later."""

	http_status_code = 409


# Guest on purpose: the caller is a registry service, not a user. _check_token refuses every
# request without the Registration Event Token, before anything is read or written.
@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep
def registration_event():
	_check_token()
	event = _read_event()
	return add_person(**event)


def add_person(
	*,
	now=None,
	event_id: str,
	audience: str,
	person_reference: str,
	phone: str | None = None,
	language: str | None = None,
	woreda_code: str | None = None,
) -> dict:
	"""Add one person to the audience's always-on campaign. Idempotent by ``event_id``."""
	done = frappe.db.get_value(waves.RECIPIENT, {"event_id": event_id}, ["name", "state"], as_dict=True)
	if done:
		return {"result": "duplicate", "recipient": done.name, "state": done.state}
	settings = frappe.get_cached_doc(SETTINGS)
	campaign = settings.get(AUDIENCE_FIELDS[audience])
	if not campaign:
		raise NotAccepted(_("No always-on campaign is set for {0}.").format(_(audience)))
	doc = frappe.get_doc("OAN Campaign", campaign)
	if doc.status != "Running" or doc.purpose != "Invitation" or doc.audience != audience:
		raise NotAccepted(
			_("Campaign {0} is not a Running invitation campaign for {1}.").format(campaign, _(audience))
		)
	if frappe.db.exists(waves.RECIPIENT, {"campaign": campaign, "person_reference": person_reference}):
		return {"result": "already_invited"}
	texts = waves.campaign_texts(doc, settings)
	if texts is None:
		raise NotAccepted(_("Campaign {0} uses {{bot_link}} but no bot link is set.").format(campaign))
	person = Person(reference=person_reference, phone=phone, language=language_of(language))
	now = now or now_datetime()
	text = texts[waves.resolve_language(person.language, settings)]
	# Outside the sending hours or at the cap the invitation waits; the scheduler queues it.
	hold = not waves.may_queue_now(doc, settings, text["parts"], now)
	try:
		state = waves.invite(doc, person, woreda_code, text, event_id=event_id, now=now, hold=hold)
	except (frappe.UniqueValidationError, frappe.DuplicateEntryError):
		# The same event arrived twice at once: the other request recorded it.
		frappe.db.rollback()
		done = frappe.db.get_value(waves.RECIPIENT, {"event_id": event_id}, ["name", "state"], as_dict=True)
		return {"result": "duplicate", "recipient": done.name if done else None}
	name = frappe.db.get_value(waves.RECIPIENT, {"event_id": event_id}, "name")
	result = {"Queued": "queued", "No Phone": "no_phone"}.get(state, "waiting" if hold else "not_queued")
	return {"result": result, "recipient": name, "state": state}


def _check_token() -> None:
	expected = frappe.get_cached_doc(SETTINGS).get_password("event_token", raise_exception=False)
	given = (frappe.get_request_header(HEADER) or "").strip()
	# No token set: every event is refused. compare_digest keeps the check constant-time.
	if not expected or not given or not hmac.compare_digest(given.encode(), expected.encode()):
		raise frappe.AuthenticationError(_("Not permitted."))


def _read_event() -> dict:
	data = frappe.request.get_json(silent=True) if frappe.request else None
	if not isinstance(data, dict):
		raise BadEvent(_("The body must be a JSON object."))
	unknown = sorted(set(data) - FIELDS)
	if unknown:
		raise BadEvent(_("Unknown fields: {0}.").format(", ".join(unknown)))
	event_id, reference = data.get("event_id"), data.get("person_reference")
	audience = str(data.get("audience") or "").strip().capitalize()
	if not (isinstance(event_id, str) and EVENT_ID.match(event_id)):
		raise BadEvent(_("event_id is required: 1 to 140 letters, digits or . : @ / - _"))
	if audience not in AUDIENCE_FIELDS:
		raise BadEvent(_("audience must be one of {0}.").format(", ".join(AUDIENCE_FIELDS)))
	if not (isinstance(reference, str) and REFERENCE.match(reference)):
		raise BadEvent(_("person_reference is required: 1 to 140 letters, digits or . : @ / - _"))
	phone, language, woreda = data.get("phone"), data.get("language"), data.get("woreda_code")
	if phone is not None and not isinstance(phone, str):
		raise BadEvent(_("phone must be text."))  # never echoed: it is a phone number
	if language is not None and not isinstance(language, str):
		raise BadEvent(_("language must be a language code such as en or am."))
	if woreda is not None and not (isinstance(woreda, str) and WOREDA_CODE.match(woreda)):
		raise BadEvent(_("woreda_code must be a Master Data area code."))
	return {
		"event_id": event_id,
		"audience": audience,
		"person_reference": reference,
		"phone": phone or None,
		"language": language,
		"woreda_code": woreda,
	}

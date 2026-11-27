"""QR code of a campaign's bot link, for posters, websites and social media.

The QR holds only the public link with the audience tag (``?start=farmer``, ``staff`` or
``participant``): no personal data and no token. It is made here, with segno; no online
QR service is called.
"""

from __future__ import annotations

import io
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import frappe
import segno
from frappe import _

SETTINGS = "OAN Campaigns Settings"
TAGS = {"Farmers": "farmer", "Staff": "staff", "Participants": "participant"}
READ_ROLES = ("Campaign Manager", "Campaign Approver", "Campaign Viewer", "System Manager")
KINDS = {"png": "image/png", "svg": "image/svg+xml"}


def tagged_link(bot_link: str, audience: str) -> str:
	"""``bot_link`` with ``start=<tag>``; any start value it had is replaced."""
	parts = urlsplit(bot_link.strip())
	query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "start"]
	query.append(("start", TAGS[audience]))
	return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def campaign_link(campaign: str) -> str:
	doc = frappe.get_doc("OAN Campaign", campaign)
	link = (doc.bot_link or "").strip() or (frappe.get_cached_doc(SETTINGS).bot_link or "").strip()
	if not link:
		frappe.throw(_("The campaign has no bot link, and OAN Campaigns Settings has none either."))
	if not link.startswith(("https://", "http://")):
		frappe.throw(_("The bot link must start with https://."))
	return tagged_link(link, doc.audience)


def make(link: str, kind: str) -> bytes:
	"""The QR code of ``link`` as PNG or SVG bytes (error correction M, a 4-module border)."""
	qr = segno.make(link, error="m", micro=False)
	out = io.BytesIO()
	if kind == "png":
		qr.save(out, kind="png", scale=10, border=4)
	else:
		qr.save(out, kind="svg", scale=10, border=4, xmldecl=False)
	return out.getvalue()


def _check(campaign: str) -> None:
	if not set(READ_ROLES) & set(frappe.get_roles()):
		frappe.throw(_("You need a campaign role to get the QR code."), frappe.PermissionError)
	if not frappe.db.exists("OAN Campaign", campaign):
		frappe.throw(_("Campaign {0} not found.").format(campaign), frappe.DoesNotExistError)


@frappe.whitelist()
def qr_preview(campaign: str) -> dict:
	"""The tagged link and its SVG, to show on the form."""
	_check(campaign)
	link = campaign_link(campaign)
	return {"link": link, "svg": make(link, "svg").decode()}


@frappe.whitelist()
def qr_download(campaign: str, kind: str = "png") -> None:
	"""The QR code as a PNG or SVG file."""
	_check(campaign)
	if kind not in KINDS:
		frappe.throw(_("kind must be png or svg."))
	frappe.response["type"] = "download"
	frappe.response["filename"] = f"{campaign}-qr.{kind}"
	frappe.response["filecontent"] = make(campaign_link(campaign), kind)

"""Saved texts (templates): the Templates and New template screens, and the editor's picker.

A template is a Draft until a Campaign Manager submits it, then Submitted until a Campaign
Approver approves it. Only approved templates can be picked in a campaign. Changing the
text of a template makes it a Draft again (it needs a new approval).

    GET    /api/v1/campaign-templates                 list (language, status, search)
    POST   /api/v1/campaign-templates                 new draft (Campaign Manager)
    GET    /api/v1/campaign-templates/<name>
    PATCH  /api/v1/campaign-templates/<name>          edit (Campaign Manager)
    DELETE /api/v1/campaign-templates/<name>          delete one no campaign uses
    POST   /api/v1/campaign-templates/<name>/submit   Draft to Submitted (Campaign Manager)
    POST   /api/v1/campaign-templates/<name>/approve  to Approved (Campaign Approver)
    POST   /api/v1/campaign-templates/<name>/reject   Submitted back to Draft (Campaign Approver)
"""

from __future__ import annotations

from typing import Literal

import frappe
from frappe import _
from oan_auth_service.api.utils import (
	PageParams,
	api_doc,
	handle_api_errors,
	page_meta,
	success_response,
	validate_request,
)
from pydantic import Field

from oan_campaigns import messages
from oan_campaigns.rest.v1._common import (
	TIER_READ,
	TIER_WRITE,
	Body,
	Name,
	NonBlank,
	Text,
	iso,
	route,
)

DOCTYPE = "Campaign Template"
TAGS = ["Templates"]
Language = Literal["English", "Amharic"]
Status = Literal["Draft", "Submitted", "Approved"]


class ListTemplates(PageParams, Body):
	language: Language | None = None
	status: Status | None = None
	search: Text | None = Field(None, max_length=140)


class CreateTemplate(Body):
	template_name: NonBlank = Field(..., max_length=140)
	language: Language
	text: NonBlank = Field(..., max_length=1000)


class UpdateTemplate(Body):
	name: Name
	language: Language | None = None
	text: NonBlank | None = Field(None, max_length=1000)


class TemplateRef(Body):
	name: Name


def _record(row) -> dict:
	measured = messages.measure(messages.fill(row.text))
	return {
		"name": row.name,
		"template_name": row.template_name,
		"language": row.language,
		"text": row.text,
		"status": "Approved" if row.approved else ("Submitted" if row.submitted else "Draft"),
		"characters": measured["characters"],
		"sms_parts": measured["parts"],
		"submitted_by": row.submitted_by,
		"submitted_on": iso(row.submitted_on),
		"approved_by": row.approved_by,
		"approved_on": iso(row.approved_on),
		"last_changed": iso(row.modified),
	}


def _get(name: str):
	if not frappe.db.exists(DOCTYPE, name):
		frappe.throw(_("Template {0} not found.").format(name), frappe.DoesNotExistError)
	doc = frappe.get_doc(DOCTYPE, name)
	doc.check_permission("read")
	return doc


FIELDS = [
	"name",
	"template_name",
	"language",
	"text",
	"approved",
	"approved_by",
	"approved_on",
	"submitted",
	"submitted_by",
	"submitted_on",
	"modified",
]


@route("/campaign-templates", methods=("GET",), summary="List templates", tier=TIER_READ)
@handle_api_errors
@validate_request(ListTemplates)
@api_doc(
	summary="List templates",
	description="Newest change first. `status=Approved` with a `language` is the editor's "
	+ "saved-texts picker.",
	tags=TAGS,
)
def list_templates(**kwargs):
	frappe.has_permission(DOCTYPE, "read", throw=True)
	query = ListTemplates(**kwargs)
	filters: dict = {}
	if query.language:
		filters["language"] = query.language
	if query.status == "Approved":
		filters["approved"] = 1
	elif query.status == "Submitted":
		filters.update(approved=0, submitted=1)
	elif query.status == "Draft":
		filters.update(approved=0, submitted=0)
	if query.search:
		filters["template_name"] = ["like", f"%{query.search}%"]
	total = len(frappe.get_list(DOCTYPE, filters=filters, pluck="name"))
	rows = frappe.get_list(
		DOCTYPE,
		filters=filters,
		fields=FIELDS,
		order_by="modified desc",
		start=query.start,
		page_length=query.page_size,
	)
	return success_response(
		data={"templates": [_record(r) for r in rows]},
		message=_("Templates retrieved"),
		pagination=page_meta(total, query.page, query.page_size),
	)


@route("/campaign-templates", methods=("POST",), status=201, summary="Create a template", tier=TIER_WRITE)
@handle_api_errors
@validate_request(CreateTemplate)
@api_doc(summary="Create a template", description="A new Draft template.", tags=TAGS)
def create_template(**kwargs):
	frappe.has_permission(DOCTYPE, "create", throw=True)
	template_name = kwargs["template_name"]
	language = kwargs["language"]
	text = kwargs["text"]
	if frappe.db.exists(DOCTYPE, template_name):
		frappe.throw(
			_("A template named {0} already exists.").format(template_name), frappe.DuplicateEntryError
		)
	doc = frappe.get_doc(
		{"doctype": DOCTYPE, "template_name": template_name, "language": language, "text": text}
	).insert()
	return success_response(data={"template": _record(doc)}, message=_("Template saved"))


@route("/campaign-templates/<name>", methods=("GET",), summary="Get a template", tier=TIER_READ)
@handle_api_errors
@validate_request(TemplateRef)
@api_doc(summary="Get a template", tags=TAGS)
def get_template(**kwargs):
	frappe.has_permission(DOCTYPE, "read", throw=True)
	name = kwargs["name"]
	return success_response(data={"template": _record(_get(name))}, message=_("Template retrieved"))


@route("/campaign-templates/<name>", methods=("PATCH",), summary="Edit a template", tier=TIER_WRITE)
@handle_api_errors
@validate_request(UpdateTemplate, exclude_unset=True)
@api_doc(
	summary="Edit a template",
	description="A changed text or language makes the template a Draft again; it needs a new approval.",
	tags=TAGS,
)
def update_template(name: str, **kwargs):
	frappe.has_permission(DOCTYPE, "write", throw=True)
	if not kwargs:
		frappe.throw(_("No fields to update."))
	doc = _get(name)
	doc.update(kwargs)
	doc.save()
	return success_response(data={"template": _record(doc)}, message=_("Template saved"))


@route("/campaign-templates/<name>", methods=("DELETE",), summary="Delete a template", tier=TIER_WRITE)
@handle_api_errors
@validate_request(TemplateRef)
@api_doc(summary="Delete a template", description="Refused while a campaign links to it.", tags=TAGS)
def delete_template(**kwargs):
	frappe.has_permission(DOCTYPE, "delete", throw=True)
	name = kwargs["name"]
	_get(name)
	frappe.delete_doc(DOCTYPE, name)
	return success_response(data={"name": name}, message=_("Template deleted"))


@route("/campaign-templates/<name>/submit", methods=("POST",), summary="Submit a template", tier=TIER_WRITE)
@handle_api_errors
@validate_request(TemplateRef)
@api_doc(summary="Submit a template for approval", tags=TAGS)
def submit_template(**kwargs):
	frappe.has_permission(DOCTYPE, "write", throw=True)
	name = kwargs["name"]
	doc = _get(name)
	doc.submit_for_approval()
	doc.reload()
	return success_response(data={"template": _record(doc)}, message=_("Template submitted"))


@route("/campaign-templates/<name>/approve", methods=("POST",), summary="Approve a template", tier=TIER_WRITE)
@handle_api_errors
@validate_request(TemplateRef)
@api_doc(summary="Approve a template", description="Approved once; it can then be picked.", tags=TAGS)
def approve_template(**kwargs):
	name = kwargs["name"]
	doc = _get(name)
	doc.approve()
	doc.reload()
	return success_response(data={"template": _record(doc)}, message=_("Template approved"))


@route("/campaign-templates/<name>/reject", methods=("POST",), summary="Reject a template", tier=TIER_WRITE)
@handle_api_errors
@validate_request(TemplateRef)
@api_doc(summary="Reject a template", description="A submitted template goes back to Draft.", tags=TAGS)
def reject_template(**kwargs):
	doc = _get(kwargs["name"])
	doc.reject()
	doc.reload()
	return success_response(data={"template": _record(doc)}, message=_("Template sent back to draft"))

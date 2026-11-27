#!/usr/bin/env python3
"""Builds the Postman collection and environment from openapi/openapi_v1.yaml (the internal
spec, whose `/api/v1/...` paths a bench site serves), so the collection cannot drift from the
routes. Do not edit the JSON by hand.

Usage (after regenerating the spec), from the bench root:

    env/bin/python apps/oan_campaigns/postman/generate_postman_collection.py

The environment holds placeholders only (`example.invalid` hosts, no token). Put your own
access token in Postman, never in this repository.
"""

import json
import re
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
SPEC = HERE.parent / "openapi" / "openapi_v1.yaml"
COLLECTION = HERE / "oan_campaigns_collection.json"
ENVIRONMENT = HERE / "oan_campaigns_environment.json"

# Fixed so a re-import replaces the collection in Postman instead of adding a second one.
COLLECTION_ID = "5f2d6c1e-8a43-4b7e-9c1d-0e6a4b2f7d31"
ENVIRONMENT_ID = "7a1e3b90-2c4d-4f68-8b5a-91d2c0e4f6a8"

FOLDERS = ["Campaigns", "Templates", "Areas", "Usage", "Settings"]

# Example values for request bodies and query strings: test data only.
EXAMPLES = {
	"campaign_name": "Kebele invitation, test",
	"purpose": "Invitation",
	"audience": "Farmers",
	"bot_link": "https://bot.example.invalid/start",
	"message_en": "Join the OAN bot: {bot_link}",
	"message_am": "ወደ OAN ቦት ይግቡ: {bot_link}",
	"max_parts": 1,
	"reason": "Please shorten the Amharic text.",
	"template_name": "Invitation EN, test",
	"language": "English",
	"text": "Join the OAN bot: {bot_link}",
	"codes": ["{{woreda_code}}"],
	"area_woredas": ["{{woreda_code}}"],
	"level": "Woreda",
	"month_from": "2026-11",
	"month_to": "2026-11",
}

VARIABLES = {
	"base_url": "https://campaigns.example.invalid",
	"access_token": "",
	"campaign": "CAMP-00001",
	"template": "Invitation EN, test",
	"woreda_code": "ET000000",
}


def _url(path: str) -> str:
	"""Path parameters become environment variables: the campaign or the template."""
	variable = "template" if path.startswith("/api/v1/campaign-templates/") else "campaign"
	return "{{base_url}}" + re.sub(r"\{[^}]+\}", "{{" + variable + "}}", path)


def _schema(spec: dict, schema: dict | None) -> dict:
	while schema and "$ref" in schema:
		schema = spec["components"]["schemas"][schema["$ref"].rsplit("/", 1)[-1]]
	return schema or {}


def _body(spec: dict, operation: dict) -> dict | None:
	content = (operation.get("requestBody") or {}).get("content", {}).get("application/json")
	if not content:
		return None
	schema = _schema(spec, content.get("schema"))
	props = schema.get("properties", {})
	required = schema.get("required", [])
	body = {k: EXAMPLES[k] for k in props if k in EXAMPLES and (k in required or k in EXAMPLES)}
	return {
		"mode": "raw",
		"raw": json.dumps(body, ensure_ascii=False, indent=2),
		"options": {"raw": {"language": "json"}},
	}


def _query(operation: dict) -> list[dict]:
	return [
		{"key": p["name"], "value": str(EXAMPLES.get(p["name"], "")), "disabled": p["name"] not in EXAMPLES}
		for p in operation.get("parameters", [])
		if p.get("in") == "query"
	]


def build() -> dict:
	spec = yaml.safe_load(SPEC.read_text())
	folders = {name: [] for name in FOLDERS}
	for path, methods in spec["paths"].items():
		for method, operation in methods.items():
			if method.startswith("x-") or method == "parameters":
				continue
			public = operation.get("security") == []
			headers = [] if public else [{"key": "Authorization", "value": "Bearer {{access_token}}"}]
			request = {"method": method.upper(), "header": headers, "url": _url(path)}
			query = _query(operation)
			if query:
				request["url"] = {
					"raw": _url(path),
					"host": ["{{base_url}}"],
					"path": _url(path).replace("{{base_url}}/", "").split("/"),
					"query": query,
				}
			body = _body(spec, operation)
			if body:
				request["header"] = [*headers, {"key": "Content-Type", "value": "application/json"}]
				request["body"] = body
			tag = (operation.get("tags") or ["Campaigns"])[0]
			folders.setdefault(tag, []).append(
				{
					"name": operation.get("summary") or f"{method.upper()} {path}",
					"request": {**request, "description": operation.get("description", "")},
				}
			)
	return {
		"info": {
			"_postman_id": COLLECTION_ID,
			"name": "OAN Campaigns API",
			"description": spec["info"].get("description", ""),
			"schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
		},
		"item": [{"name": name, "item": items} for name, items in folders.items() if items],
	}


def main() -> None:
	COLLECTION.write_text(json.dumps(build(), ensure_ascii=False, indent=2) + "\n")
	ENVIRONMENT.write_text(
		json.dumps(
			{
				"id": ENVIRONMENT_ID,
				"name": "OAN Campaigns (example)",
				"values": [
					{
						"key": k,
						"value": v,
						"type": "secret" if k == "access_token" else "default",
						"enabled": True,
					}
					for k, v in VARIABLES.items()
				],
			},
			ensure_ascii=False,
			indent=2,
		)
		+ "\n"
	)


if __name__ == "__main__":
	main()

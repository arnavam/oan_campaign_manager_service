#!/usr/bin/env python3
"""Writes openapi_v1.yaml (internal: Frappe paths), openapi_v1.public.yaml (the contract,
`/v1/...` behind the gateway) and the APISIX gateway config (apisix/) from the routes the app
declares.

Uses the generator shared by the OAN Frappe services (`oan_auth_service.openapi_generator`):
every route's path, methods, scheme and tier come from `@rest`, the request from
`@validate_request`, the summary and description from `@api_doc`. Do not edit the YAML by hand.

Run from the bench root, in a bench that has oan_auth_service and this app:

    env/bin/python apps/oan_campaigns/openapi/generate_openapi_spec.py

CI runs it and fails when the committed files differ from what the code declares.
"""

from pathlib import Path

from oan_auth_service.gateway_apisix import cli
from oan_auth_service.openapi_generator import generate_spec_and_gateway

HERE = Path(__file__).resolve().parent

# Gateway throttling tiers, per route (`tier=` on `@rest`). Requests per minute and hour.
# Counted on each gateway node (`local`); switch to `redis` with APISIX_REDIS_HOST/PORT set when
# generating, to count across nodes.
TIERS = {
	"public-reference": {"minute": 60, "hour": 1000, "limit_by": "ip", "policy": "local"},
	"campaigns-read": {"minute": 300, "hour": 10000, "limit_by": "consumer", "policy": "local"},
	"campaigns-write": {"minute": 60, "hour": 1000, "limit_by": "consumer", "policy": "local"},
}

DESCRIPTION = (
	"API of the OAN Campaigns app for the Campaign Manager portal: campaigns (draft, approval by "
	"a different person, waves, pause and cancel), saved texts, areas, statistics by area, usage "
	"per client and month, QR codes and settings. Sign-in is the shared OAN sign-in "
	"(oan_auth_service): send its access token as `Authorization: Bearer`. Every answer uses the "
	"shared envelope (`status`, `message`, `data`, `meta`; errors add `code` and `details`)."
)


def main() -> None:
	generate_spec_and_gateway(
		app_name="oan-campaigns",
		module="oan_campaigns",
		modules=[
			"oan_campaigns.rest.v1.campaigns",
			"oan_campaigns.rest.v1.overview",
			"oan_campaigns.rest.v1.templates",
			"oan_campaigns.rest.v1.reference",
			"oan_campaigns.rest.v1.usage",
			"oan_campaigns.rest.v1.settings",
		],
		title="OAN Campaigns API",
		description=DESCRIPTION,
		upstream_host_env="OAN_CAMPAIGNS_UPSTREAM_HOST",
		tiers=TIERS,
		openapi_dir=HERE,
		gateway_dir=HERE.parent / "apisix",
		servers=[{"url": "https://campaigns.example.invalid", "description": "A bench site (Frappe paths)"}],
		public_servers=[{"url": "https://gateway.example.invalid", "description": "The OAN API gateway"}],
		# apisix/adc.yaml (adc sync) and apisix/k8s/templates (APISIX Ingress Controller chart).
		gateway=True,
		# The portal reaches the backend inside the cluster and signs in through IAM, so the
		# public gateway carries only this app's routes, not oan_auth_service's login routes.
		gateway_options={"with_auth_routes": False},
		tags=[
			{"name": "Campaigns", "description": "Home, editor, approval, life cycle, statistics, QR"},
			{"name": "Templates", "description": "Saved texts and their approval"},
			{"name": "Areas", "description": "Region, Zone and Woreda pickers; sync from Master Data"},
			{"name": "Usage", "description": "SMS parts per month, client and campaign"},
			{"name": "Settings", "description": "Sending defaults, people sources, service account"},
		],
	)


if __name__ == "__main__":
	cli(main)

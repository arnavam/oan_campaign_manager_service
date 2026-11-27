#!/bin/bash
# Runs the oan_campaigns tests on a Frappe bench in Docker, with the OAN Messaging
# connector installed. Nothing is published on the host; the stack is removed at the end.
#
#   CONNECTOR_DIR=/path/to/oan_messaging_connector ci/run-tests.sh
#
# CONNECTOR_DIR must be a plain clone of the connector (default: ../oan_messaging_connector),
# AUTH_DIR a plain clone of oan_auth_service (default: ../oan_auth_service).
# COMPOSE_PROJECT overrides the compose project name (default oan-p6-checks).
# Set KEEP=1 to leave the stack running for inspection (remove it with the last command
# printed). Takes several minutes: it builds a bench from scratch.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export APP_DIR="$(cd "$here/.." && pwd)"
export CONNECTOR_DIR="$(cd "${CONNECTOR_DIR:-$APP_DIR/../oan_messaging_connector}" && pwd)"
export AUTH_DIR="$(cd "${AUTH_DIR:-$APP_DIR/../oan_auth_service}" && pwd)"
project="${COMPOSE_PROJECT:-oan-p6-checks}"
compose=(docker compose -p "$project" -f "$here/compose.yaml")

cleanup() {
	if [ "${KEEP:-0}" = 1 ]; then
		echo "Stack kept. Remove it with: ${compose[*]} down -v"
	else
		"${compose[@]}" down -v
	fi
}
trap cleanup EXIT

"${compose[@]}" up -d
"${compose[@]}" exec -T bench bash /checks/bench-setup.sh

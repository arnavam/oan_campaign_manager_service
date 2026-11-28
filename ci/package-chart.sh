#!/usr/bin/env bash
# Package helm/oan-campaigns-service for this build: chart version and appVersion = the image tag,
# into built-chart/. The frappe-service dependency is vendored in the chart's charts/ folder.
set -euo pipefail
: "${IMMUTABLE_TAG:?IMMUTABLE_TAG is required}"
rm -rf built-chart built-gateway-chart
helm lint helm/oan-campaigns-service -f "helm/environments/${DEPLOY_ENV:-dev}/oan-campaigns-service.yaml" --set frappe.image.tag="${IMMUTABLE_TAG}"
helm package helm/oan-campaigns-service --version "${IMMUTABLE_TAG}" --app-version "${IMMUTABLE_TAG}" -d built-chart
helm package apisix/k8s --version "${IMMUTABLE_TAG}" --app-version "${IMMUTABLE_TAG}" -d built-gateway-chart
ls built-chart built-gateway-chart

#!/usr/bin/env bash
# Install or upgrade the gateway routes (apisix/k8s, generated from the API spec) for the APISIX
# Ingress Controller. Rate limits count on each gateway node (policy local), so no Redis is needed.
set -euo pipefail

: "${KUBECONFIG:?KUBECONFIG is required}"
: "${CAMPAIGNS_NAMESPACE:?CAMPAIGNS_NAMESPACE is required}"

DEPLOY_ENV="${DEPLOY_ENV:-dev}"
RELEASE="${GATEWAY_RELEASE:-campaigns-gateway}"
PACKAGED="$(ls -v built-gateway-chart/oan-campaigns-gateway-*.tgz 2>/dev/null | tail -n 1 || true)"
CHART="${PACKAGED:-apisix/k8s}"
VALUES="helm/environments/${DEPLOY_ENV}/oan-campaigns-gateway.yaml"
NS="${CAMPAIGNS_NAMESPACE}"

echo "=== Gateway ${RELEASE}: namespace ${NS} ==="
helm lint "${CHART}" -f "${VALUES}"
if ! helm upgrade --install "${RELEASE}" "${CHART}" --namespace "${NS}" -f "${VALUES}" --wait --timeout 5m; then
  echo "=== helm upgrade failed ==="
  helm -n "${NS}" history "${RELEASE}" --max 3 || true
  exit 1
fi
helm -n "${NS}" status "${RELEASE}"
kubectl -n "${NS}" get apisixroute,apisixupstream
echo "=== gateway deploy complete: ${RELEASE} ==="

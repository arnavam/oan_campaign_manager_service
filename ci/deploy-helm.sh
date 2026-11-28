#!/usr/bin/env bash
# Install or upgrade the `campaigns` Helm release (helm upgrade --install makes the first install
# and every upgrade). Called by Jenkins after "Package chart". The agent needs helm and kubectl and
# the environment's kubeconfig (Jenkins binds it as KUBECONFIG). The chart generates the admin and
# JWT Secrets once and keeps them across upgrades; the other Secrets are created by hand once
# (docs/operations/deploy.md).
set -euo pipefail

: "${KUBECONFIG:?KUBECONFIG is required}"
: "${CAMPAIGNS_NAMESPACE:?CAMPAIGNS_NAMESPACE is required}"
: "${IMMUTABLE_TAG:?IMMUTABLE_TAG is required}"

DEPLOY_ENV="${DEPLOY_ENV:-dev}"
RELEASE="${CAMPAIGNS_RELEASE:-campaigns}"
CHART_TGZ="built-chart/oan-campaigns-service-${IMMUTABLE_TAG}.tgz"
VALUES="helm/environments/${DEPLOY_ENV}/oan-campaigns-service.yaml"
NS="${CAMPAIGNS_NAMESPACE}"

test -f "${CHART_TGZ}" || { echo "${CHART_TGZ} is missing: run ci/package-chart.sh first" >&2; exit 1; }
echo "=== Deploying ${RELEASE} ${IMMUTABLE_TAG} to ${DEPLOY_ENV}, namespace ${NS} ==="

kubectl get namespace "${NS}" >/dev/null 2>&1 || kubectl create namespace "${NS}"

# The database root password the create-site job uses, copied from the frappe-common release
# (the shared PostgreSQL of the OAN clusters). Skipped when that namespace does not exist.
if kubectl get namespace frappe-common >/dev/null 2>&1; then
  kubectl -n "${NS}" create secret generic oan-frappe-common-db \
    --from-literal=password="$(kubectl -n frappe-common get secret oan-frappe-common-db -o jsonpath='{.data.password}' | base64 -d)" \
    --dry-run=client -o yaml | kubectl apply -f -
fi

# --atomic only once a revision has deployed: before that, a failed install would be uninstalled
# with its volume (the site's files).
ATOMIC=()
if helm -n "${NS}" history "${RELEASE}" -o json 2>/dev/null | grep -q '"status":"deployed"'; then
  ATOMIC=(--atomic)
fi
if ! helm upgrade --install "${RELEASE}" "${CHART_TGZ}" --namespace "${NS}" -f "${VALUES}" \
  --set frappe.image.tag="${IMMUTABLE_TAG}" \
  ${ATOMIC[@]+"${ATOMIC[@]}"} \
  --wait --wait-for-jobs --timeout 30m; then
  echo "=== helm upgrade failed ==="
  helm -n "${NS}" history "${RELEASE}" --max 3 || true
  kubectl -n "${NS}" get jobs,pods || true
  exit 1
fi

helm -n "${NS}" status "${RELEASE}"
kubectl -n "${NS}" get pods
echo "=== ${DEPLOY_ENV} deploy complete: ${RELEASE} ${IMMUTABLE_TAG} ==="

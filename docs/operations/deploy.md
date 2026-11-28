# Deploying OAN Campaigns

The app runs as its own Frappe site, the same way as the other OAN Frappe services: one image
with `oan_auth_service`, `oan_messaging_connector` and `oan_campaigns`, the Helm chart
`helm/oan-campaigns-service` on the OAN `frappe-service` chart, PostgreSQL outside the chart, and
the API published through APISIX with the routes in `apisix/`.

| Piece                                         | Where                                                                                                 |
| --------------------------------------------- | ----------------------------------------------------------------------------------------------------- |
| Image build, chart packaging, deploy          | `Jenkinsfile`, `ci/package-chart.sh`, `ci/deploy-helm.sh`, `ci/deploy-gateway.sh`                     |
| Site chart                                    | `helm/oan-campaigns-service` (release `campaigns`, namespace `campaigns`)                             |
| Settings written on every install and upgrade | `templates/site-settings.yaml` runs `oan_campaigns.site_settings.sync`                                |
| Gateway routes                                | `apisix/` (generated from the API spec by `openapi/generate_openapi_spec.py`; CI fails if they drift) |
| Values per environment                        | `helm/environments/<env>/oan-campaigns-service.yaml` and `oan-campaigns-gateway.yaml`                 |

## Before the first deploy

### 1. Fill in the environment values

Every value marked **Fill in** in `helm/environments/<env>/`. Until then they hold
`example.invalid` hosts, and the chart refuses to render without the domain, the image repository
and the site name.

| Value                                                                                                                    | What it is                                                                                                                      |
| ------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------- |
| `global.baseDomain`                                                                                                      | the environment's domain                                                                                                        |
| `frappe.image.repository`                                                                                                | the registry repository the Jenkinsfile pushes to (`ECR_REPO`)                                                                  |
| `frappe.dbHost`                                                                                                          | the shared PostgreSQL Service                                                                                                   |
| `frappe.persistence.worker.storageClass`                                                                                 | a ReadWriteMany class (the other OAN Frappe services use `nfs-csi`)                                                             |
| `frappe.jobs.createSite.siteName`, `frappe.nginx.environment.frappeSiteNameHeader`, `frappe.siteConfig.values.host_name` | the site's public host                                                                                                          |
| `campaignsSettings.*`                                                                                                    | beneficiary API, DA backend (DA Services prefix), Master Data, Bot Services, the service-account client id, the public bot link |
| `messagingSettings.base_url`                                                                                             | OAN Messaging's HTTPS address                                                                                                   |
| gateway `hosts`, `siteName`, `web.healthCheck.host`, `corsOriginRegexes`                                                 | the API's public host and the portal's origin                                                                                   |

### 2. Create the Secrets (once per environment, by hand, never in Git)

In namespace `campaigns`:

| Secret                    | Keys                                                                         | Used for                                                                                                                      |
| ------------------------- | ---------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| `oan-campaigns-secrets`   | `keycloak_client_secret`, `master_data_token`, `event_token` (each optional) | the service account that reads people and areas; the Master Data token when the Geo API is used; the registration event token |
| `oan-campaigns-messaging` | `token`                                                                      | the OAN Messaging caller token of this app                                                                                    |
| `oan-campaigns-sentry`    | `dsn`                                                                        | optional                                                                                                                      |

```bash
kubectl -n campaigns create secret generic oan-campaigns-secrets \
  --from-literal=keycloak_client_secret='<from Keycloak>' \
  --from-literal=event_token='<a long random value shared with the registries>'
kubectl -n campaigns create secret generic oan-campaigns-messaging --from-literal=token='<from the OAN Messaging operator>'
```

`ci/deploy-helm.sh` copies `oan-frappe-common-db` (the database root password) from the
`frappe-common` namespace. The chart itself creates `oan-campaigns-admin` and `oan-campaigns-jwt`
once and keeps them.

### 3. Register the app with the services it calls

- **OAN Messaging**: a caller for this app with channel SMS and purpose `broadcast` (campaign
  messages may have up to three SMS parts). Its token goes into `oan-campaigns-messaging`.
- **Keycloak**: a confidential client with the client-credentials grant (the service account),
  allowed to read the beneficiary API, the DA backend's staff-by-area route and Master Data.
- **Bot Services**: the app reads `GET /links/counts` for the linked counts.

### 4. Jenkins

A multibranch pipeline on this repository with the credentials the `Jenkinsfile` header lists. The
branch `main` deploys to dev, `staging` to staging.

## Known limits of this release

- **Gateway failure details need this repository's connector.** The statistics "failures by
  gateway code" read two fields of the connector's outbox, `oan_failure_code` and
  `oan_provider_status`. They exist in `dineshriyer/oan_messaging_connector` (the copy this build
  installs), **not yet in the shared copy** of the connector. A site built with the shared copy
  runs, but that table stays empty until the shared connector takes the change.
- **Portal sign-in through the registry IAM is not configured by this chart.** The portal
  (`oan_campaigns_ui`) forwards the user's IAM token; the backend accepts it only after
  `oan_auth_service` is told how to map that IAM application's roles to Campaign Manager,
  Campaign Approver and Campaign Viewer (its "OAN IAM Service" records, as other OAN services
  configure them). Set that up with the platform team before the portal is used.
- **Rate limits count per gateway node** (`policy: local` in `openapi/generate_openapi_spec.py`).
  To count across nodes, switch the tiers to `redis` and set `APISIX_REDIS_HOST` and
  `APISIX_REDIS_PORT` when generating.
- Frappe's own set-up logs record the site-creation password inside the site volume. That is the
  framework's behaviour; the passwords come from Secrets and are not in Git.

## Checks

- `helm lint` and `helm template` of both charts with each environment's values
  (`ci/package-chart.sh` runs the lint).
- After a deploy: the site-settings Job completed; `GET https://<api host>/v1/campaigns/health`
  through the gateway answers 200; in the desk, OAN Campaigns Settings shows the hosts and the
  secrets as set.

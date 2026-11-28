# OAN Campaigns (Frappe app)

A Frappe app, on its own site, that creates **invitation and information campaigns**,
sends them by SMS through the **OAN Messaging connector**, and shows statistics by
woreda.

- Campaigns are made by a **Campaign Manager** (maker) and approved by a **Campaign
  Approver** (checker). A **Viewer** sees campaigns and statistics. Maker and checker are
  different people.
- Sending is done by the connector (`oan_messaging_connector`): outbox, retries and status
  polling. This app has no sending logic of its own. It builds the campaign, the recipient
  list, the waves and the statistics.
- Sign-in is the shared Keycloak sign-in of `oan_auth_service`.

Status: **not released**. The app has the records, roles, approval flow and the message
editor with drafts, and the waves that queue SMS through the connector (see "What is built"). Statistics, usage and the QR code are in "Statistics and usage". Licensed under
the MIT License, the same as the connector (see `LICENSE`).

## What is built

- **Roles**: Campaign Manager (maker), Campaign Approver (checker), Campaign Viewer. They
  are created on install and on every migrate.
- **Records**: OAN Campaign, Campaign Template, Campaign Woreda, Campaign Recipient,
  Campaign Sponsor, Campaign Usage.
- **Life cycle**: Draft, Submitted, Approved or Rejected, Running, Paused, Completed or
  Cancelled. Maker and approver must be different users. Any edit of an Approved campaign
  returns it to Draft. A Submitted, Running, Paused, Completed or Cancelled campaign cannot
  be edited. Waves and the scheduler that start and complete a campaign come later.
- **Message editor**: English and Amharic boxes, start from an approved template, insert
  `{bot_link}`, live character and SMS part count (the connector's `sms_parts`), preview.
  Submitting is refused if a language is empty, needs the bot link and has none, or is over
  `max_parts` (1 to 3).
- **Drafts**: save at any time, auto-save of the open draft every 30 seconds, the report
  "Campaign Drafts" (name, audience, last change, changed by, rejection reason), delete of a
  never-submitted draft, Duplicate.
- **Templates**: name, language, text; a Campaign Approver approves a template once before
  it can be picked. Changing the text of an approved template needs a new approval.
- **Waves and registration events**: OAN Campaigns Settings, the wave scheduler, queueing
  through the connector and the registration event endpoint (the next two sections).

## Waves and queueing

**Settings** (`OAN Campaigns Settings`, System Manager):

| Setting                                             | Default            | Meaning                                                                                                                                                                  |
| --------------------------------------------------- | ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Beneficiary API URL                                 | none               | Farmers: `GET /api/v1/farmers?level=woreda&code=`, cursor paging, `primary_phone`                                                                                        |
| DA Backend URL                                      | none               | Staff: R6 `GET /staff-by-area` of the DA backend (contract 0.3.0), page numbers. The URL is the DA Services prefix, e.g. `https://da.example.invalid/api/v1/da-services` |
| Master Data URL, Route, Token, Area Code Format     | none               | See "Areas and the wave plan"                                                                                                                                            |
| Bot Link                                            | none               | Fills `{bot_link}` when the campaign has no bot link of its own                                                                                                          |
| Daily Cap per Campaign                              | 20,000 SMS parts   | A campaign may set its own **Daily Cap**                                                                                                                                 |
| Sending From, Sending To                            | 08:00, 20:00       | A campaign may set its own hours (both ends)                                                                                                                             |
| Time Zone                                           | Africa/Addis_Ababa | The sending hours and the day of the cap                                                                                                                                 |
| Batch per Run                                       | 500                | People read per campaign per run: one page of one woreda (1 to 500, R6's page limit)                                                                                     |
| Scheduler Interval                                  | 5 minutes          | The job runs every minute and acts once per interval                                                                                                                     |
| Upstream Timeout                                    | 20 seconds         | For both people sources                                                                                                                                                  |
| Registration Event Token                            | none               | See "Registration events". Empty: every event is refused                                                                                                                 |
| Always-on Campaign for Farmers, Staff, Participants | none               | Where a registration event adds the person                                                                                                                               |

**Service account.** Both people sources take one Keycloak service account (client
credentials): **Token URL**, **Client ID** and **Client Secret** (a Password field). The app
fetches the token, keeps it in the Frappe cache, and fetches a new one 30 seconds before it
expires, or once when an upstream answers 401. The token is sent as `Authorization: Bearer`.
Neither the token nor the secret is ever logged.

**Each run**, for each campaign:

1. An Approved campaign starts (Running) at its start time, or at once without one.
2. A campaign is skipped when it is not Running, outside its sending hours, or at today's
   cap. **Pause stops new queueing only**: SMS already queued still go.
3. It takes the next woreda that is not Done, in the campaign's own order (`Wave Order` on
   Campaign Woreda), then by woreda code. It reads one page of that woreda's people:
   farmers from the beneficiary API, staff from the DA backend.
4. For each person:
   - already invited in this campaign: skipped;
   - no phone, or not a mobile number: a Campaign Recipient row in state No Phone;
   - otherwise a Campaign Recipient row, then `queue_sms(recipient, text, purpose="broadcast", source_reference="campaign:<campaign>:woreda:<code>:<recipient>", reference_doctype="Campaign Recipient", reference_name=<row>, event="campaign")`,
     with the campaign's `max_parts`. The text is English when the person's language is
     `en`, otherwise Amharic, with `{bot_link}` filled.
5. Only queued SMS count against the cap, by their SMS parts and the time they were queued
   (both kept on the row). Held registration events are queued first. When the
   next SMS would pass the cap, the run stops. The page is read again next time and the
   people already invited are passed over.
6. A woreda is Done when its last page is read. The campaign is Completed when every
   woreda is Done. A campaign with no woredas is never completed (the always-on event
   campaigns have none).

Counts on each Campaign Woreda: targeted, no phone, skipped (invited elsewhere), queued.
Phone numbers and message text are never logged and never stored by this app; the
connector stores each SMS and clears it after its retention period.

## Areas and the wave plan

**The area tree.** `OAN Area` holds Region > Zone > Woreda, synced from Master Data every
week and when a Campaign Manager presses **Sync areas now** on a campaign. The sync only
reads Master Data. The campaign form shows when it last ran.

- **Master Data Route** in Settings picks the source:
  - **Public catalogue** (default): `GET /public/geography/units?level=&include_retired=true`,
    paged. The install must publish its geography; no token is needed.
  - **Geo API**: `POST /geo/get_all_geo_levels`, then `POST /geo/get_geo_level_values`,
    with the OpenG2P request envelope, a bearer token and a CSRF value. The token is the
    **Master Data Token**, or the service account's when that is empty.
- Codes are kept as bare P-codes (`ET040801`). **Area Code Format** says whether this
  environment writes them as level-prefixed unit ids (`woreda-ET040801`); the beneficiary
  API then gets that form.
- An area that Master Data no longer lists, or lists as retired, is marked inactive. It is
  never deleted. A sync where a whole level comes back empty changes nothing.

**Picking areas.** A campaign picks **Zones** and **Woredas**. The **Region Filter** only
narrows the lists: the zones to that region, and the woredas to the chosen zones (or to
the region). A zone means all its active woredas; a woreda covers all its kebeles. A
woreda reached both through its zone and directly is counted once.

**The plan.** On save, the picks become `Campaign Woreda` rows: woreda, zone, region,
state and estimated people. The default order is region, zone, woreda code. A Campaign
Manager can reorder the plan (`set_woreda_order`) while the campaign is a Draft or
Rejected; after that, new woredas from a changed pick go at the end. Changing the picks of
an Approved campaign returns it to Draft. **Estimated people** is counted in the
background by reading the woreda's pages, because the people sources have no count route.

**Woredas added by the sync.** When the sync adds a woreda to a zone that a Running or
Paused campaign picked whole, it joins that campaign's plan at the end, and the
campaign's timeline notes it ("added by sync"). A Draft takes it on its next save.

The old free-text `areas` field is gone. A patch keeps its text in the read-only
**Old Area Text** field.

## Registration events

`POST /api/method/oan_campaigns.api.registration_event` adds one newly registered person
to the always-on invitation campaign of their audience. How a registry's change reaches
the app is not decided yet, so the endpoint is generic. The caller sends the Registration
Event Token in the `X-OAN-Event-Token` header and this body:

```json
{
  "event_id": "farmer-registry:approved:FR-0001",
  "audience": "Farmers",
  "person_reference": "FR-0001",
  "phone": "+251900000101",
  "language": "en",
  "woreda_code": "ET040801"
}
```

`phone`, `language` and `woreda_code` are optional. The answer is `{"result": ...}`:
`queued`, `waiting` (outside the sending hours or at the daily cap), `no_phone`,
`not_queued` (the connector did not queue it and logged why),
`duplicate` (this `event_id` was handled before) or `already_invited`. With no always-on
campaign set, or one that is not Running, the answer is 409 and nothing is recorded, so
the event can be sent again. A wrong or missing token is refused.

An event invitation waits for the campaign's sending hours and counts toward its daily
cap, like a wave. While it waits, the phone is kept on the Campaign Recipient row (a hidden
field no role can read). The next scheduler run inside the sending hours queues it, before
any woreda page, and clears the phone. A Cancelled or Completed campaign's held phones are
cleared too.

## Statistics and usage

**Roll-up** (every 15 minutes) for each campaign that is Running, Paused, Completed or
Cancelled. It reads the app's Campaign Recipient rows and the connector's outbox
(`OAN Message`) and writes the counts on each Campaign Woreda row:

| Column           | Meaning                                                                        |
| ---------------- | ------------------------------------------------------------------------------ |
| Targeted         | People of the woreda the campaign reached                                      |
| No phone         | No phone on the record; nothing sent                                           |
| Skipped          | Already invited elsewhere (counted by the waves)                               |
| Queued           | Handed to the connector                                                        |
| Sent             | OAN status `sent` or `delivered`                                               |
| Delivered        | OAN status `delivered`                                                         |
| Failed           | OAN status `failed`, or refused by OAN (outbox state `rejected` or `conflict`) |
| Expired          | OAN status `expired`                                                           |
| Messages retried | SMS that needed more than one attempt                                          |
| Retry attempts   | Attempts after the first, all SMS together                                     |
| Linked           | Invitations only: new bot links in the woreda since the campaign started       |

- **Failures by gateway code**: a table on each row with the failure code
  (`oan_failure_code`, or the `error_code` of a refusal), the provider status and the count.
- **Linked**: Bot Services `GET /links/counts?since=<start day>`, with the service
  account token (**Bot Services URL** in Settings). Farmer campaigns count `farmer_links`,
  staff campaigns `staff_links`. Announcements have no Linked column. When Bot Services
  cannot answer, the last counts stay.
- Invitations from registration events whose woreda is not in the plan are counted on a
  statistics-only row (hidden flag `events_only`) that the waves never read. An event
  without a woreda is counted under `NONE`.
- Counts are read-only: a save from the form or the API keeps the rolled-up values.

**Campaign page** (desk page **Campaign Statistics**, or **Statistics** on the campaign):
the same Region > Zone > Woreda filters as the picker. Totals roll up to the level chosen
(nothing chosen: the whole campaign). It shows the totals, a daily chart (SMS queued and
delivered per day), the woreda table and the failures by gateway code. Campaign Managers,
Approvers and Viewers may open it; nobody edits counts.

**Sponsor usage** (`Campaign Usage`): per month (Africa/Addis_Ababa), sponsor and campaign,
the SMS parts sent and the SMS parts delivered. Both are kept, because the charge basis is
not decided.

**CSV export**: the filtered woreda table (with a total line) and the usage, from the
campaign page. Viewers may export.

**QR code**: **QR code** on the campaign shows a QR of the bot link with the audience tag
(`?start=farmer`, `staff` or `participant`) and downloads it as PNG or SVG. It holds only
the public link. It is made in the app with `segno`; no online service is called.

## Design

The design is the Word document `OAN-Campaigns-App-Design-2026-11-26.docx` in the
`oan_messaging_documentation` folder. It is not copied into this repository; the document
wins over this README.

## Install on its own site

The app needs Frappe 16 and Python 3.14 (it declares `requires-python >=3.11`, like the
connector), and two apps on the same site: `oan_auth_service` (sign-in) and the connector
(sending). It runs on PostgreSQL (the database the OAN Frappe services are deployed on) and on
MariaDB; the tests run on both. Install the apps in this order:

```
bench get-app https://github.com/dineshriyer/oan_messaging_connector
bench get-app <oan_auth_service repository URL>
bench get-app https://github.com/dineshriyer/oan_campaigns

bench new-site campaigns.<your-domain>
bench --site campaigns.<your-domain> install-app oan_auth_service
bench --site campaigns.<your-domain> install-app oan_messaging_connector
bench --site campaigns.<your-domain> install-app oan_campaigns
```

This repository is private, so `bench get-app` needs access to it (for example a
deploy key or a signed-in `gh`). Then configure the connector as its own README says
(OAN Messaging Settings, or `oan_messaging_*` keys in `site_config.json`), and the Keycloak
sign-in as the `oan_auth_service` README says. The scheduler and a worker for the `short`
queue must be running: `bench --site <site> enable-scheduler` and
`bench worker --queue short,default`.

`required_apps` in `hooks.py` names `oan_auth_service` and the connector, so Frappe refuses
to install this app on a site that does not have them.

## Deploy

The image build, the Helm chart (`helm/oan-campaigns-service`), the gateway routes (`apisix/`) and
the Jenkins pipeline are described in `docs/operations/deploy.md`, with the values and Secrets to
set before the first deploy. **Gateway failure details need this repository's connector**: the
statistics' failures by gateway code read `oan_failure_code` and `oan_provider_status`, which the
shared copy of the connector does not have yet.

## Tests

GitHub Actions also runs these tests on every pull request (`.github/workflows/tests.yml`),
once on MariaDB 11.8 and once on PostgreSQL 16, with `oan_auth_service` (branch `develop`, read
only) and the connector installed. It needs the repository secret `CONNECTOR_READ_TOKEN`: a fine-grained token with read-only access to
the `dineshriyer/oan_messaging_connector` repository.

The tests run on a throw-away Frappe bench in Docker (Frappe v16.56.0, Python 3.14,
MariaDB 11.8, Redis) with `oan_auth_service` and the connector installed. No ports are published and the stack
is removed when the run ends. It builds a bench from scratch, so it takes several minutes.

Clone the connector and `oan_auth_service` as plain clones next to this repository (not git
worktrees: `bench get-app --soft-link` fails on a worktree checkout), then run from this
repository:

```
gh repo clone dineshriyer/oan_messaging_connector ../oan_messaging_connector
git clone -b develop <oan_auth_service repository URL> ../oan_auth_service
ci/run-tests.sh
```

Other places for the clones: `CONNECTOR_DIR=/path/to/clone AUTH_DIR=/path/to/clone ci/run-tests.sh`.
`COMPOSE_PROJECT=<name>` changes the compose project name. `KEEP=1` leaves the stack running; remove it with
`docker compose -p oan-p6-checks -f ci/compose.yaml down -v`.

The script (`ci/run-tests.sh`) starts the stack with `ci/compose.yaml` (compose project
`oan-p6-checks`) and runs `ci/bench-setup.sh` in the bench container. That script
installs `oan_auth_service`, the connector and this app, then runs
`bench --site campaigns.example.invalid run-tests --app oan_campaigns`.

On an existing bench you can run the tests directly:

```
bench --site <test-site> set-config allow_tests true
bench --site <test-site> run-tests --app oan_campaigns
```

## Code standard

Same checks as the connector and the other OAN Frappe apps:

- **pre-commit** (`.pre-commit-config.yaml`): file hygiene, ruff import sorting, ruff
  lint and ruff format (line length 110, tab indentation, settings in `pyproject.toml`),
  prettier on Markdown, and gitleaks.
- **CI** (`.github/workflows/linters.yml`) calls the shared Linters workflow of
  `oan_auth_service`: conventional commit titles (`feat:`, `fix:`, ...), pre-commit,
  Semgrep and pip-audit.

Run the checks locally:

```
pre-commit install            # once
pre-commit run --all-files
ruff check .
```

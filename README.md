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
editor with drafts (see "What is built"). Waves, sending and statistics come in later changes. Licensed under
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

## Design

The design is the Word document `OAN-Campaigns-App-Design-2026-11-26.docx` in the
`oan_messaging_documentation` folder. It is not copied into this repository; the document
wins over this README.

## Install on its own site

The app needs Frappe 16 and Python 3.14 (it declares `requires-python >=3.11`, like the
connector), and the connector on the same site. Install the apps in this order:

```
bench get-app https://github.com/dineshriyer/oan_messaging_connector
bench get-app <oan_auth_service repository URL>
bench get-app https://github.com/dineshriyer/oan_campaigns

bench new-site campaigns.<your-domain>
bench --site campaigns.<your-domain> install-app oan_messaging_connector
bench --site campaigns.<your-domain> install-app oan_auth_service
bench --site campaigns.<your-domain> install-app oan_campaigns
```

This repository is private, so `bench get-app` needs access to it (for example a
deploy key or a signed-in `gh`). Then configure the connector as its own README says
(OAN Messaging Settings, or `oan_messaging_*` keys in `site_config.json`), and the Keycloak
sign-in as the `oan_auth_service` README says. The scheduler and a worker for the `short`
queue must be running: `bench --site <site> enable-scheduler` and
`bench worker --queue short,default`.

`required_apps` in `hooks.py` names the connector, so Frappe refuses to install this app
on a site that does not have it.

## Tests

GitHub Actions also runs these tests on every pull request (`.github/workflows/tests.yml`). It
needs the repository secret `CONNECTOR_READ_TOKEN`: a fine-grained token with read-only access to
the `dineshriyer/oan_messaging_connector` repository.

The tests run on a throw-away Frappe bench in Docker (Frappe v16.56.0, Python 3.14,
MariaDB 11.8, Redis) with the connector installed. No ports are published and the stack
is removed when the run ends. It builds a bench from scratch, so it takes several minutes.

Clone the connector as a plain clone (not a git worktree; `bench get-app --soft-link` fails
on a worktree checkout), then run from this repository:

```
gh repo clone dineshriyer/oan_messaging_connector ../oan_messaging_connector
ci/run-tests.sh
```

Another place for the connector clone: `CONNECTOR_DIR=/path/to/clone ci/run-tests.sh`.
`COMPOSE_PROJECT=<name>` changes the compose project name. `KEEP=1` leaves the stack running; remove it with
`docker compose -p oan-p6-checks -f ci/compose.yaml down -v`.

The script (`ci/run-tests.sh`) starts the stack with `ci/compose.yaml` (compose project
`oan-p6-checks`) and runs `ci/bench-setup.sh` in the bench container. That script
installs the connector and this app, then runs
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

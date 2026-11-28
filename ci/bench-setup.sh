#!/bin/bash
# Runs inside the bench container: builds a bench, installs the connector and this app
# from plain copies of the source, and runs the app tests.
set -euo pipefail
FRAPPE_BRANCH="${FRAPPE_BRANCH:-v16.56.0}"
SITE=campaigns.example.invalid

cd /home/frappe
bench init --frappe-branch "$FRAPPE_BRANCH" --skip-redis-config-generation --skip-assets bench
cd bench
bench set-config -g db_host db
bench set-config -g redis_cache redis://redis:6379/0
bench set-config -g redis_queue redis://redis:6379/1
bench set-config -g redis_socketio redis://redis:6379/2

# Plain copies: get-app --soft-link fails on a git worktree checkout and the mounts are read-only.
cp -R /source/oan_auth_service /home/frappe/oan_auth_service
cp -R /source/oan_messaging_connector /home/frappe/oan_messaging_connector
cp -R /source/oan_campaigns /home/frappe/oan_campaigns
bench get-app --soft-link /home/frappe/oan_auth_service
bench get-app --soft-link /home/frappe/oan_messaging_connector
bench get-app --soft-link /home/frappe/oan_campaigns

admin_password=$(python -c 'import secrets; print(secrets.token_urlsafe(32))')
# The empty line answers the empty database root password prompt.
printf '\n' | bench new-site "$SITE" --force --mariadb-user-host-login-scope=% \
	--db-root-password '' --admin-password "$admin_password"
unset admin_password
bench --site "$SITE" install-app oan_auth_service
bench --site "$SITE" install-app oan_messaging_connector
bench --site "$SITE" install-app oan_campaigns
bench --site "$SITE" set-config allow_tests true
bench version
bench --site "$SITE" run-tests --app oan_campaigns

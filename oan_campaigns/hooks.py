app_name = "oan_campaigns"
app_title = "OAN Campaigns"
app_publisher = "OpenAgriNet"
app_description = "Invitation and information campaigns over the OAN Messaging connector"
app_email = "admin@openagrinet.org"
app_license = "MIT"

# Sending (outbox, retries, status polling) is done by the connector. This app builds the
# campaign, the recipient list, the waves and the statistics. Sign-in is the shared Keycloak
# sign-in of oan_auth_service (JWT checks on the app's API), installed on the same site, the
# same pair of apps the other OAN Frappe services require.
required_apps = ["oan_auth_service", "oan_messaging_service"]

# The portal's REST API (/api/v1/campaigns...), declared with oan_auth_service's router.
before_request = ["oan_campaigns.rest.router.ensure_routes_registered"]

# Roles are synced on install and migrate via fixtures.
fixtures = [
	{"dt": "Role", "filters": [["name", "in", ["Campaign Manager", "Campaign Approver", "Campaign Viewer"]]]}
]

# Waves: every minute the job checks the interval in OAN Campaigns Settings (default 5
# minutes), then builds each Running campaign's queue through the connector.
# Areas: the Region > Zone > Woreda tree is synced from Master Data every week (and on
# "Sync now" on the campaign form).
scheduler_events = {
	"cron": {
		"* * * * *": ["oan_campaigns.waves.run"],
		# Statistics: counts by woreda, failures by gateway code, linked counts, usage.
		"*/15 * * * *": ["oan_campaigns.statistics.run_rollup"],
	},
	"weekly": ["oan_campaigns.areas.run_scheduled_sync"],
}

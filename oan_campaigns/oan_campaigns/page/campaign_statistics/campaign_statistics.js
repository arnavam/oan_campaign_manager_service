// Campaign statistics: the woreda table, totals, a daily chart and failures by gateway code,
// for the areas chosen with the same Region > Zone > Woreda filters as the campaign picker.
// Read-only: counts come from the roll-up every 15 minutes.
const LABELS = {
	skipped: __("Skipped"),
	targeted: __("Targeted"),
	no_phone: __("No phone"),
	queued: __("Queued"),
	sent: __("Sent"),
	delivered: __("Delivered"),
	failed: __("Failed"),
	expired: __("Expired"),
	retried_messages: __("Messages retried"),
	retry_attempts: __("Retry attempts"),
	linked: __("Linked"),
};

frappe.pages["campaign-statistics"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Campaign Statistics"), single_column: true });
	const esc = (v) => frappe.utils.escape_html(v == null ? "" : String(v));
	const search = (method, filters) => (txt) =>
		frappe
			.xcall(method, { doctype: "OAN Area", txt: txt || "", searchfield: "name", start: 0, page_len: 50, filters })
			.then((rows) => rows.map((r) => ({ value: r[0], description: r[1] })));

	const campaign = page.add_field({
		fieldname: "campaign", label: __("Campaign"), fieldtype: "Link", options: "OAN Campaign", change: () => load(),
	});
	const region = page.add_field({
		fieldname: "region", label: __("Region"), fieldtype: "Link", options: "OAN Area",
		get_query: () => ({ filters: { level: "Region" } }), change: () => load(),
	});
	const zones = page.add_field({
		fieldname: "zones", label: __("Zones"), fieldtype: "MultiSelectList",
		get_data: (txt) => search("oan_campaigns.areas.zone_query", { region: region.get_value() || "" })(txt),
		change: () => load(),
	});
	const woredas = page.add_field({
		fieldname: "woredas", label: __("Woredas"), fieldtype: "MultiSelectList",
		get_data: (txt) =>
			search("oan_campaigns.areas.woreda_query", { region: region.get_value() || "", zones: zones.get_value() || [] })(txt),
		change: () => load(),
	});
	const args = () => ({
		campaign: campaign.get_value(),
		region: region.get_value() || "",
		zones: JSON.stringify(zones.get_value() || []),
		woredas: JSON.stringify(woredas.get_value() || []),
	});
	page.add_button(__("Export woredas (CSV)"), () => {
		if (!campaign.get_value()) return;
		window.open(`/api/method/oan_campaigns.statistics.export_woredas?${new URLSearchParams(args())}`);
	});
	page.add_button(__("Export usage (CSV)"), () => window.open("/api/method/oan_campaigns.statistics.export_usage"));

	const body = $(`<div class="campaign-statistics"></div>`).appendTo(page.main);
	const route = frappe.get_route();
	if (route[1]) campaign.set_value(route[1]);

	function load() {
		if (!campaign.get_value()) {
			body.html(`<p class="text-muted">${__("Choose a campaign.")}</p>`);
			return;
		}
		frappe.xcall("oan_campaigns.statistics.get_statistics", args()).then(render);
	}

	function render(d) {
		const cols = d.columns;
		const head = ["Woreda", "Zone", "State", ...cols.map((c) => LABELS[c] || c)];
		const cards = cols
			.map((c) => `<div class="col-sm-2 mb-2"><div class="text-muted small">${esc(LABELS[c] || c)}</div><div class="h4">${esc(d.totals[c])}</div></div>`)
			.join("");
		const rows = d.rows
			.map((r) => `<tr><td>${esc(r.woreda)} <span class="text-muted">${esc(r.woreda_code)}</span></td><td>${esc(r.zone)}</td><td>${esc(r.state)}</td>${cols.map((c) => `<td class="text-right">${esc(r[c])}</td>`).join("")}</tr>`)
			.join("");
		const fails = d.failures.length
			? d.failures.map((f) => `<tr><td>${esc(f.failure_code || __("(none)"))}</td><td>${esc(f.provider_status)}</td><td class="text-right">${esc(f.count)}</td></tr>`).join("")
			: `<tr><td colspan="3" class="text-muted">${__("No failures")}</td></tr>`;
		body.html(`
			<p class="text-muted small">${__("Counted on")}: ${esc(d.rolled_up_on ? frappe.datetime.str_to_user(d.rolled_up_on) : __("not yet"))}</p>
			<div class="row">${cards}</div>
			<div class="daily-chart"></div>
			<h5>${__("Woredas")}</h5>
			<div class="table-responsive"><table class="table table-bordered table-sm">
				<thead><tr>${head.map((h) => `<th>${esc(__(h))}</th>`).join("")}</tr></thead><tbody>${rows}</tbody></table></div>
			<h5>${__("Failures by gateway code")}</h5>
			<table class="table table-bordered table-sm"><thead><tr><th>${__("Failure code")}</th><th>${__("Provider status")}</th><th>${__("Count")}</th></tr></thead><tbody>${fails}</tbody></table>`);
		if (d.daily.length) {
			new frappe.Chart(body.find(".daily-chart")[0], {
				type: "line",
				height: 220,
				data: {
					labels: d.daily.map((x) => x.day),
					datasets: [
						{ name: __("Queued"), values: d.daily.map((x) => x.queued) },
						{ name: __("Delivered"), values: d.daily.map((x) => x.delivered) },
					],
				},
			});
		}
	}
	load();
};

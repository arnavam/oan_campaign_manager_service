// Message editor, life cycle buttons and 30-second auto-save for OAN Campaign.
const AUTOSAVE_SECONDS = 30;
const EDITABLE = ["Draft", "Rejected"];
const LANGS = [
	{ key: "en", message: "message_en", counter: "en_counter", template: "en_template", language: "English" },
	{ key: "am", message: "message_am", counter: "am_counter", template: "am_template", language: "Amharic" },
];

frappe.ui.form.on("OAN Campaign", {
	setup(frm) {
		for (const l of LANGS) {
			frm.set_query(l.template, () => ({
				filters: { approved: 1, language: l.language },
			}));
		}
		// Areas: the Region filter narrows the zones; the zones (or the region) narrow the woredas.
		frm.set_query("area_region", () => ({ filters: { level: "Region", active: 1 } }));
		frm.set_query("area_zones", () => ({
			query: "oan_campaigns.areas.zone_query",
			filters: { region: frm.doc.area_region || "" },
		}));
		frm.set_query("area_woredas", () => ({
			query: "oan_campaigns.areas.woreda_query",
			filters: {
				region: frm.doc.area_region || "",
				zones: (frm.doc.area_zones || []).map((r) => r.zone),
			},
		}));
	},

	add_statistics_and_qr_buttons(frm) {
		if (frm.is_new()) return;
		frm.add_custom_button(__("Statistics"), () => frappe.set_route("campaign-statistics", frm.doc.name));
		frm.add_custom_button(__("QR code"), () => {
			frappe.xcall("oan_campaigns.qr.qr_preview", { campaign: frm.doc.name }).then((r) => {
				const url = (kind) =>
					`/api/method/oan_campaigns.qr.qr_download?campaign=${encodeURIComponent(frm.doc.name)}&kind=${kind}`;
				const d = new frappe.ui.Dialog({
					title: __("QR code"),
					fields: [{ fieldtype: "HTML", fieldname: "qr" }],
					primary_action_label: __("Download PNG"),
					primary_action: () => window.open(url("png")),
					secondary_action_label: __("Download SVG"),
					secondary_action: () => window.open(url("svg")),
				});
				// The SVG is made on the server from the public link only.
				d.fields_dict.qr.$wrapper.html(
					`<div style="max-width:280px;margin:auto">${r.svg}</div>
					<p class="text-muted small text-center">${frappe.utils.escape_html(r.link)}</p>`
				);
				d.show();
			});
		});
	},

	sync_areas(frm) {
		frappe
			.xcall("oan_campaigns.areas.sync_now")
			.then(() => frappe.show_alert({ message: __("Area sync started"), indicator: "blue" }));
	},

	render_area_sync(frm) {
		frm.toggle_display("sync_areas", frappe.user_roles.includes("Campaign Manager"));
		frappe.xcall("oan_campaigns.areas.last_sync").then((r) => {
			const when = r && r.synced_on ? frappe.datetime.str_to_user(r.synced_on) : __("never");
			frm.get_field("area_sync_info").$wrapper.html(
				`<p class="text-muted small">${__("Areas last synced from Master Data")}: ${frappe.utils.escape_html(when)}</p>`
			);
		});
	},

	refresh(frm) {
		frm.trigger("render_reject_reason");
		frm.trigger("render_area_sync");
		frm.trigger("add_statistics_and_qr_buttons");
		frm.trigger("add_life_cycle_buttons");
		frm.trigger("update_counters");
		frm.trigger("lock_when_not_editable");
		frm.trigger("start_autosave");
	},

	render_reject_reason(frm) {
		if (frm.doc.status === "Rejected" && frm.doc.reject_reason) {
			frm.dashboard.set_headline_alert(
				`<b>${__("Rejected")}:</b> ${frappe.utils.escape_html(frm.doc.reject_reason)}`,
				"red"
			);
		}
	},

	lock_when_not_editable(frm) {
		if (frm.is_new()) return;
		const editable = EDITABLE.includes(frm.doc.status) || frm.doc.status === "Approved";
		if (!editable) frm.disable_form();
	},

	add_life_cycle_buttons(frm) {
		if (frm.is_new()) return;
		const roles = frappe.user_roles;
		const call = (method, args, msg) =>
			frm.call(method, args).then(() => frm.reload_doc()).then(() => msg && frappe.show_alert({ message: msg, indicator: "green" }));
		const add = (label, fn, group) => frm.add_custom_button(label, fn, group);

		if (EDITABLE.includes(frm.doc.status) && roles.includes("Campaign Manager")) {
			add(__("Submit for approval"), () => frm.save().then(() => call("submit_for_approval", {}, __("Submitted"))));
		}
		if (frm.doc.status === "Submitted" && roles.includes("Campaign Approver")) {
			add(__("Approve"), () => call("approve", {}, __("Approved")));
			add(__("Reject"), () => {
				frappe.prompt(
					{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 },
					(v) => call("reject", { reason: v.reason }, __("Rejected")),
					__("Reject campaign"),
					__("Reject")
				);
			});
		}
		const can_pause = roles.includes("Campaign Manager") || roles.includes("Campaign Approver");
		if (frm.doc.status === "Running" && can_pause) add(__("Pause"), () => call("pause", {}));
		if (frm.doc.status === "Paused" && can_pause) add(__("Resume"), () => call("resume", {}));
		if (["Approved", "Running", "Paused"].includes(frm.doc.status) && roles.includes("Campaign Approver")) {
			add(__("Cancel campaign"), () =>
				frappe.confirm(__("Stop this campaign for good?"), () => call("cancel_campaign", {}))
			);
		}
		if (roles.includes("Campaign Manager")) {
			add(__("Duplicate"), () =>
				frm.call("duplicate").then((r) => frappe.set_route("Form", "OAN Campaign", r.message))
			);
		}
	},

	// ----- message editor

	message_en(frm) { frm.trigger("update_counters"); },
	message_am(frm) { frm.trigger("update_counters"); },
	bot_link(frm) { frm.trigger("update_counters"); },
	max_parts(frm) { frm.trigger("update_counters"); },

	update_counters(frm) {
		clearTimeout(frm._counter_timer);
		frm._counter_timer = setTimeout(() => {
			for (const l of LANGS) {
				frappe
					.xcall("oan_campaigns.messages.count_message", {
						text: frm.doc[l.message] || "",
						bot_link: frm.doc.bot_link || "",
					})
					.then((m) => frm.fields_dict[l.counter] && frm.fields_dict[l.counter].$wrapper.html(counter_html(m, frm.doc.max_parts)));
			}
		}, 300);
	},

	insert_link_en(frm) { insert_bot_link(frm, "message_en"); },
	insert_link_am(frm) { insert_bot_link(frm, "message_am"); },
	apply_en_template(frm) { apply_template(frm, LANGS[0]); },
	apply_am_template(frm) { apply_template(frm, LANGS[1]); },

	preview_message(frm) {
		frappe
			.xcall("oan_campaigns.messages.preview", {
				message_en: frm.doc.message_en || "",
				message_am: frm.doc.message_am || "",
				bot_link: frm.doc.bot_link || "",
			})
			.then((p) => {
				const box = (title, m) =>
					`<div style="margin-bottom:16px"><b>${title}</b>
					<div style="background:#e8f5e9;border-radius:12px;padding:10px 14px;margin:6px 0;white-space:pre-wrap;max-width:320px">${frappe.utils.escape_html(m.text) || "&nbsp;"}</div>
					<span class="text-muted">${counter_text(m, frm.doc.max_parts)}</span></div>`;
				frappe.msgprint({ title: __("Preview"), message: box(__("English"), p.English) + box(__("Amharic"), p.Amharic) });
			});
	},

	// ----- auto-save: the open draft is saved every 30 seconds so text is not lost

	start_autosave(frm) {
		clearInterval(frm._autosave_timer);
		if (frm.is_new() || !EDITABLE.includes(frm.doc.status)) return;
		// Stop once the user leaves this form (another route) or it is no longer editable.
		const route = frappe.get_route_str();
		frm._autosave_timer = setInterval(() => {
			if (frappe.get_route_str() !== route || !EDITABLE.includes(frm.doc.status)) {
				clearInterval(frm._autosave_timer);
				return;
			}
			if (frm.is_dirty() && !frm.is_saving) {
				frm.save(undefined, () => frappe.show_alert({ message: __("Draft saved"), indicator: "blue" }, 2));
			}
		}, AUTOSAVE_SECONDS * 1000);
	},

	on_page_hide(frm) { clearInterval(frm._autosave_timer); },
});

function counter_text(m, max_parts) {
	const over = max_parts && m.parts > max_parts;
	return `${m.characters} ${__("characters")}, ${m.parts} ${__("SMS parts")} (${m.encoding}: ${m.single_limit} / ${m.part_limit} ${__("per part")})` +
		(over ? ` – ${__("over the {0} allowed", [max_parts])}` : "");
}

function counter_html(m, max_parts) {
	const over = max_parts && m.parts > max_parts;
	return `<p class="${over ? "text-danger" : "text-muted"}" style="margin-top:6px">${counter_text(m, max_parts)}</p>`;
}

function insert_bot_link(frm, fieldname) {
	const el = frm.fields_dict[fieldname].$input && frm.fields_dict[fieldname].$input[0];
	const text = frm.doc[fieldname] || "";
	const at = el && el.selectionStart != null ? el.selectionStart : text.length;
	const end = el && el.selectionEnd != null ? el.selectionEnd : at;
	frm.set_value(fieldname, text.slice(0, at) + "{bot_link}" + text.slice(end));
}

function apply_template(frm, l) {
	const name = frm.doc[l.template];
	if (!name) return frappe.msgprint(__("Pick a template first."));
	const copy = () =>
		frappe
			.xcall("oan_campaigns.oan_campaigns.doctype.campaign_template.campaign_template.get_text", { template: name, language: l.language })
			.then((text) => frm.set_value(l.message, text));
	if (frm.doc[l.message]) frappe.confirm(__("Replace the text in the box with the template?"), copy);
	else copy();
}

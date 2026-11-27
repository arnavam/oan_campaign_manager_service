frappe.listview_settings["OAN Campaign"] = {
	add_fields: ["status", "audience"],
	get_indicator(doc) {
		const colors = {
			Draft: "gray", Submitted: "orange", Rejected: "red", Approved: "blue",
			Running: "green", Paused: "yellow", Completed: "green", Cancelled: "gray",
		};
		return [__(doc.status), colors[doc.status] || "gray", "status,=," + doc.status];
	},
	onload(listview) {
		listview.page.add_inner_button(__("Drafts"), () => frappe.set_route("query-report", "Campaign Drafts"));
	},
};

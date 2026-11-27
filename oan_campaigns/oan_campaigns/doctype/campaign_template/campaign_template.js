frappe.ui.form.on("Campaign Template", {
	refresh(frm) {
		if (!frm.is_new() && !frm.doc.approved && frappe.user_roles.includes("Campaign Approver")) {
			frm.add_custom_button(__("Approve template"), () =>
				frm.call("approve").then(() => frm.reload_doc())
			);
		}
	},
});

from frappe.utils.nestedset import NestedSet


class OANArea(NestedSet):
	"""Region > Zone > Woreda, synced from Master Data by oan_campaigns.areas.sync."""

	nsm_parent_field = "parent_oan_area"

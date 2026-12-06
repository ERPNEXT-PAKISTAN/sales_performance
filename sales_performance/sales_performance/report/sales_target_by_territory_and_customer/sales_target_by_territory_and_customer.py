import frappe

from sales_performance.sales_performance.report.sales_target_by_customer.sales_target_by_customer import (
	TERRITORY_CUSTOMER_GROUP_BY,
	execute as execute_customer_report,
)


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if not filters.get("group_by"):
		filters.group_by = TERRITORY_CUSTOMER_GROUP_BY
	columns, data, message, chart, summary, skip_total_rows = execute_customer_report(filters)
	if filters.get("group_by") == TERRITORY_CUSTOMER_GROUP_BY:
		for column in columns:
			if column.get("fieldname") in {"sales_person", "territory", "customer_name", "customer", "item_group", "item_code"}:
				column["hidden"] = True
		item_codes = sorted({row.get("item_code") for row in data or [] if row.get("item_code")})
		items = {
			item.name: item.item_name
			for item in frappe.get_all("Item", filters={"name": ["in", item_codes or [""]]}, fields=["name", "item_name"])
		}
		for row in data or []:
			if row.get("_node_type") == "detail" and row.get("item_code"):
				row["group_value"] = items.get(row["item_code"]) or row["item_code"]
				row["_link_value"] = row["item_code"]
				row["_node_type"] = "item_code"
		return columns, data, message, chart, summary, skip_total_rows
	return columns, data, message, chart, summary, skip_total_rows

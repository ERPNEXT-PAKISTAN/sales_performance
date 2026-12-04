import frappe
from frappe.utils import getdate

from sales_performance.services.access import scoped_filters
from sales_performance.services.customer_achievement import fetch_customer_sales, split_target_by_customer
from sales_performance.services.incentive_engine import (
	allocate_item_incentives,
	calculation_level,
	collect_period_incentive_rows,
	filter_period_buckets_by_dates,
	period_buckets,
	scheme_settings,
)
from sales_performance.services.numbers import nflt
from sales_performance.services.planning_engine import calendar_previous_year_dates, fiscal_year_dates
from sales_performance.sales_performance.report.sales_target_achievement import sales_target_achievement as source_report
from sales_performance.sales_performance.report.sales_target_achievement.sales_target_achievement import (
	execute as execute_sales_target_achievement,
)

CUSTOMER_GROUP_BY = "Sales Person → Customer"
TERRITORY_CUSTOMER_GROUP_BY = "Sales Person → Territory → Customer → Item Group"
source_report.TREE_GROUPINGS[CUSTOMER_GROUP_BY] = ("sales_person", "customer")
source_report.TREE_GROUPINGS[TERRITORY_CUSTOMER_GROUP_BY] = ("sales_person", "territory", "customer", "item_group")


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if filters.get("group_by") == CUSTOMER_GROUP_BY:
		result = execute_customer_view(filters, CUSTOMER_GROUP_BY)
		return _single_column_hierarchy(result, ("sales_person", "customer", "item_group"))
	if filters.get("group_by") == TERRITORY_CUSTOMER_GROUP_BY:
		result = execute_customer_view(filters, TERRITORY_CUSTOMER_GROUP_BY)
		return _single_column_hierarchy(result, ("sales_person", "territory", "customer", "item_group"))

	columns, data, message, chart, summary, skip_total_rows = execute_sales_target_achievement(filters)
	columns = [column for column in columns if column.get("fieldname") != "customer_group"]
	group_by = filters.get("group_by") or ""
	if group_by in source_report.TREE_GROUPINGS:
		return _single_column_hierarchy(
			(columns, data, message, chart, summary, skip_total_rows),
			source_report.TREE_GROUPINGS[group_by],
		)
	return columns, data, message, chart, summary, skip_total_rows


def _single_column_hierarchy(result, group_fields):
	columns, data, message, chart, summary, skip_total_rows = result
	for column in columns:
		if column.get("fieldname") in set(group_fields) | {"customer_name", "customer", "item_code"}:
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


def execute_customer_view(filters, group_by=CUSTOMER_GROUP_BY):
	period = filters.get("period") or "Monthly"
	filters.period = period
	columns = source_report.get_columns(period, grouped=True, group_by=group_by)
	columns = [column for column in columns if column.get("fieldname") != "customer_group"]
	customer_column = {"fieldname": "customer_name", "label": frappe._("Customer Name"), "fieldtype": "Data", "width": 190}
	person_index = next((i for i, col in enumerate(columns) if col.get("fieldname") == "sales_person"), -1)
	if group_by == TERRITORY_CUSTOMER_GROUP_BY:
		territory_index = next((i for i, col in enumerate(columns) if col.get("fieldname") == "territory"), person_index)
		columns.insert(territory_index + 1, customer_column)
	else:
		columns.insert(person_index + 1, customer_column)
	# Keep hierarchy dimensions and customer name visible in the customer views.
	for column in columns:
		visible_fields = {"sales_person", "customer"}
		if group_by == TERRITORY_CUSTOMER_GROUP_BY:
			visible_fields.add("territory")
		if column.get("fieldname") in visible_fields:
			column["hidden"] = False

	base_rows = collect_period_incentive_rows(filters)
	if not base_rows:
		return columns, [], None, None, None, True
	base_rows = [row for row in base_rows if not row.get("is_total_row")]
	item_codes = sorted({row.get("item_code") for row in base_rows if row.get("item_code")})
	current_start, current_end = fiscal_year_dates(filters.fiscal_year, filters.company)
	from_date = getdate(filters.get("from_date") or current_start)
	to_date = getdate(filters.get("to_date") or current_end)
	previous_start, previous_end, _previous_year = calendar_previous_year_dates(filters.fiscal_year, filters.company)
	scoped = scoped_filters(filters)
	common_args = {
		"company": filters.company,
		"item_codes": item_codes,
		"sales_person": filters.get("sales_person"),
		"territory": filters.get("territory"),
		"item_group": filters.get("item_group"),
		"customer_group": filters.get("customer_group"),
		"allowed_sales_persons": scoped.get("_allowed_sales_persons"),
	}
	current_sales = fetch_customer_sales(from_date=from_date, to_date=to_date, **common_args)
	previous_sales = fetch_customer_sales(from_date=previous_start, to_date=previous_end, **common_args)
	month, quarter = filters.get("month"), filters.get("quarter")
	buckets = period_buckets(period, month, quarter)
	buckets = filter_period_buckets_by_dates(buckets, period, from_date, to_date)
	months_by_period = {label: month_set for label, month_set in buckets}
	monthly_labels = {name: i for i, name in enumerate(("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"), 1)}
	customer_rows = []
	for row in base_rows:
		months = months_by_period.get(row.get("period"))
		if not months:
			month_number = int(row.get("month_number") or monthly_labels.get(row.get("period"), 0))
			months = [month_number] if month_number else list(range(1, 13))
		customer_rows.extend(split_target_by_customer(row, current_sales, previous_sales, months))

	slabs, based_on, pay_on = scheme_settings(filters)
	data = allocate_item_incentives(customer_rows, slabs, based_on, pay_on, calculation_level(filters))
	band = filters.get("incentive_band") or "All"
	if band in ("Min", "Max"):
		data = [row for row in data if row.get("incentive_band") == band]
	elif band in ("Not Achieve", "Not Achive"):
		data = [row for row in data if not row.get("incentive_band")]
	data.sort(key=lambda row: (
		row.get("month_number") or 0, row.get("period") or "",
		row.get("sales_person") or "", row.get("customer") or "", row.get("item_code") or "",
	))
	report_data = source_report.build_tree_data(data, group_by, period in ("Monthly", "Quarterly"), filters)
	customer_names = {row.get("customer"): row.get("customer_name") for row in data if row.get("customer")}
	for row in report_data:
		if row.get("customer"):
			row["customer_name"] = customer_names.get(row["customer"], row["customer"])
	if data:
		total = source_report.compute_metrics(
			sum(nflt(row.get("raw_target_qty", row.get("target_qty"))) for row in data),
			sum(nflt(row.get("raw_actual_qty", row.get("actual_qty"))) for row in data),
			sum(nflt(row.get("raw_target_amount", row.get("target_amount"))) for row in data),
			sum(nflt(row.get("raw_actual_amount", row.get("actual_amount"))) for row in data),
		)
		earned_rates = {nflt(row.get("incentive_rate_percent")) for row in data if nflt(row.get("incentive_amount")) > 0}
		total.update({
			"group_value": frappe._("Total"),
			"incentive_amount": sum(nflt(row.get("incentive_amount")) for row in data),
			"incentive_rate_percent": next(iter(earned_rates)) if len(earned_rates) == 1 else 0,
			"_node": "sales-target-by-customer-total", "_parent_node": "", "_node_type": "total",
			"indent": 0, "is_total_row": True,
		})
		report_data.append(total)
	return columns, report_data, frappe._("Customer targets are allocated by each customer's share of prior-year sales; incentive totals preserve the existing report calculation."), None, None, True

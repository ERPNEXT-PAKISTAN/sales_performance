"""Customer-level sales actuals and target allocation for the customer report view."""

import frappe
from frappe.utils import getdate

from sales_performance.services.achievement_engine import compute_metrics
from sales_performance.services.historical_sales import (
	EXCLUDED_ITEM_GROUPS,
	customer_group_subtree_sql,
	item_group_subtree_sql,
)
from sales_performance.services.numbers import nflt


def fetch_customer_sales(
	company,
	from_date,
	to_date,
	item_codes,
	sales_person=None,
	territory=None,
	item_group=None,
	customer_group=None,
	allowed_sales_persons=None,
):
	"""Return monthly actuals by salesperson, territory, item, group and customer."""
	if not item_codes:
		return {}

	conditions = [
		"si.docstatus = 1",
		"si.company = %(company)s",
		"si.posting_date between %(from_date)s and %(to_date)s",
		"sii.item_group not in %(excluded_groups)s",
		"sii.item_code in %(item_codes)s",
	]
	values = {
		"company": company,
		"from_date": getdate(from_date),
		"to_date": getdate(to_date),
		"excluded_groups": EXCLUDED_ITEM_GROUPS,
		"item_codes": tuple(item_codes),
	}
	if sales_person or allowed_sales_persons is not None:
		sales_join = "inner join `tabSales Team` st on st.parent = si.name and st.parenttype = 'Sales Invoice'"
	else:
		sales_join = "left join `tabSales Team` st on st.parent = si.name and st.parenttype = 'Sales Invoice'"
	if sales_person:
		conditions.append("st.sales_person = %(sales_person)s")
		values["sales_person"] = sales_person
	if allowed_sales_persons is not None:
		conditions.append("st.sales_person in %(allowed_sales_persons)s")
		values["allowed_sales_persons"] = tuple(allowed_sales_persons or ("",))
	if territory:
		conditions.append("si.territory in (select child.name from `tabTerritory` child inner join `tabTerritory` parent on child.lft >= parent.lft and child.rgt <= parent.rgt where parent.name = %(territory)s)")
		values["territory"] = territory
	if item_group:
		conditions.append(item_group_subtree_sql())
		values["item_group"] = item_group
	if customer_group:
		conditions.append(customer_group_subtree_sql())
		values["customer_group"] = customer_group

	share = "ifnull(nullif(st.allocated_percentage, 0), 100) / 100"
	rows = frappe.db.sql(
		f"""
		select ifnull(st.sales_person, '') as sales_person,
			ifnull(si.territory, '') as territory,
			ifnull(si.customer_group, '') as customer_group,
			ifnull(si.customer, '') as customer,
			max(c.customer_name) as customer_name,
			sii.item_code, month(si.posting_date) as month_number,
			sum(sii.stock_qty * {share}) as qty,
			sum(sii.base_net_amount * {share}) as amount
		from `tabSales Invoice Item` sii
		inner join `tabSales Invoice` si on si.name = sii.parent
		left join `tabCustomer` c on c.name = si.customer
		{sales_join}
		where {' and '.join(conditions)}
		group by ifnull(st.sales_person, ''), ifnull(si.territory, ''),
			ifnull(si.customer_group, ''), ifnull(si.customer, ''), sii.item_code,
			month(si.posting_date)
		having sum(sii.stock_qty * {share}) != 0
		""",
		values,
		as_dict=True,
	)
	result = {}
	for row in rows:
		key = (row.sales_person or "", row.territory or "", row.item_code, row.customer_group or "", row.customer or "")
		bucket = result.setdefault(key, {"month_qty": {}, "month_amount": {}, "customer_name": row.customer_name or row.customer or ""})
		month = int(row.month_number)
		bucket["month_qty"][month] = bucket["month_qty"].get(month, 0) + nflt(row.qty)
		bucket["month_amount"][month] = bucket["month_amount"].get(month, 0) + nflt(row.amount)
	return result


def split_target_by_customer(row, current_sales, previous_sales, months):
	"""Split each planned item target by its prior-year customer contribution."""
	grain = (row.get("sales_person") or "", row.get("territory") or "", row.get("item_code") or "", row.get("customer_group") or "")
	def matching(source):
		return {
			key[4]: value
			for key, value in source.items()
			if key[:4] == grain
		}

	current = matching(current_sales)
	previous = matching(previous_sales)
	customers = sorted(set(current) | set(previous))
	if not customers:
		customers = [""]

	def weights(metric):
		field = "month_qty" if metric == "qty" else "month_amount"
		prior = {customer: max(sum(nflt(previous.get(customer, {}).get(field, {}).get(month)) for month in months), 0) for customer in customers}
		if sum(prior.values()):
			return prior
		return {customer: max(sum(nflt(current.get(customer, {}).get(field, {}).get(month)) for month in months), 0) for customer in customers}

	qty_weights = weights("qty")
	amount_weights = weights("amount")
	qty_total = sum(qty_weights.values())
	amount_total = sum(amount_weights.values())

	result = []
	for customer in customers:
		entry = dict(row)
		customer_sales = current.get(customer, {})
		entry["customer"] = customer
		entry["customer_name"] = (
			customer_sales.get("customer_name")
			or previous.get(customer, {}).get("customer_name")
			or customer
		)
		entry["actual_qty"] = nflt(sum(nflt(customer_sales.get("month_qty", {}).get(month)) for month in months))
		entry["actual_amount"] = nflt(sum(nflt(customer_sales.get("month_amount", {}).get(month)) for month in months))
		entry["target_qty"] = nflt(row.get("target_qty")) * (qty_weights.get(customer, 0) / qty_total if qty_total else 1 / len(customers))
		entry["target_amount"] = nflt(row.get("target_amount")) * (amount_weights.get(customer, 0) / amount_total if amount_total else 1 / len(customers))
		entry.update(compute_metrics(
			entry["target_qty"], entry["actual_qty"], entry["target_amount"], entry["actual_amount"]
		))
		result.append(entry)
	return result

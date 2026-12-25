# Copyright (c) 2026, Finbyz Tech Pvt Ltd and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.query_builder.functions import Max
from frappe.utils import cint, flt
from frappe.utils.nestedset import get_descendants_of

from erpnext.accounts.report.utils import validate_date_range
from erpnext.stock.report.stock_balance.stock_balance import StockBalanceReport

BASE_ITEM_GROUPS = [
	"Packing Material",
	"Power & Fuel",
	"Raw Material",
	"Stores",
	"TRADING",
]

AGGREGATED_FIELDS = (
	"opening_qty",
	"opening_val",
	"stock_in_qty",
	"stock_in_val",
	"in_qty",
	"in_val",
	"out_qty",
	"out_qty_sell",
	"out_val",
	"bal_qty",
	"bal_val",
	"reserved_stock",
)


def get_base_item_groups():
	base_groups = list(BASE_ITEM_GROUPS)
	try:
		all_groups = frappe.get_all("Item Group", pluck="name") or []
		all_groups_lower = {g.lower(): g for g in all_groups}

		resolved = []
		for bg in BASE_ITEM_GROUPS:
			bg_lower = bg.lower()
			if bg_lower in all_groups_lower:
				resolved.append(all_groups_lower[bg_lower])
			elif bg_lower + "s" in all_groups_lower:
				resolved.append(all_groups_lower[bg_lower + "s"])
			else:
				resolved.append(bg)
		return resolved
	except Exception:
		return base_groups


def get_all_allowed_item_groups():
	base_groups = get_base_item_groups()
	allowed = set()
	for bg in base_groups:
		allowed.add(bg)
		try:
			if frappe.db.exists("Item Group", bg):
				descendants = get_descendants_of("Item Group", bg, ignore_permissions=True) or []
				allowed.update(descendants)
		except Exception:
			pass
	return sorted(list(allowed))


class RMStockBalanceReport(StockBalanceReport):
	def is_warehouse_wise(self) -> bool:
		return bool(
			self.filters.get("warehouse")
			or self.filters.get("warehouse_type")
			or self.filters.get("show_warehouse_wise_stock")
		)

	def run(self):
		self.float_precision = cint(frappe.db.get_default("float_precision")) or 3

		self.item_warehouse_map = frappe._dict({})
		self.inventory_dimensions = self.get_inventory_dimension_fields()
		self.trading_item_groups = self.get_trading_item_groups()
		self.trading_dn_rates = self.get_trading_dn_valuation_rates()
		self.prepare_opening_stock()
		self.prepare_sle_query()
		self.prepare_item_warehouse_map_for_current_period()
		self.set_pool_rate_on_dimension_rows()
		self.prepare_new_data()

		for row in self.data:
			if self.is_trading_item(row):
				row["val_rate"] = self.get_valuation_rate(row, fallback_rate=row.get("val_rate"))

		if not self.is_warehouse_wise():
			self.aggregate_by_item()

		if not self.columns:
			self.columns = self.get_columns()

		self.add_additional_uom_columns()
		self.add_alt_uom_columns()

		return self.columns, self.data

	def is_trading_item(self, row) -> bool:
		return (row.get("item_group") or "").upper() in self.trading_item_groups

	def get_valuation_rate(self, row, fallback_rate=None) -> float:
		"""Balance value / qty; at zero qty, trading items fall back to the last Delivery Note rate."""
		bal_qty = flt(row.get("bal_qty"), self.float_precision)
		if bal_qty:
			return flt(flt(row.get("bal_val")) / bal_qty, self.float_precision)

		if not self.is_trading_item(row):
			return 0.0

		return self.trading_dn_rates.get(row.get("item_code")) or flt(fallback_rate)

	def get_trading_dn_valuation_rates(self):
		sle1 = frappe.qb.DocType("Stock Ledger Entry")
		sle2 = frappe.qb.DocType("Stock Ledger Entry")

		subquery = (
			frappe.qb.from_(sle1)
			.select(sle1.item_code, Max(sle1.posting_datetime).as_("max_dt"))
			.where((sle1.voucher_type == "Delivery Note") & (sle1.docstatus == 1) & (sle1.is_cancelled == 0))
		)

		if self.filters.get("company"):
			subquery = subquery.where(sle1.company == self.filters.get("company"))
		if self.filters.get("to_date"):
			subquery = subquery.where(sle1.posting_date <= self.filters.get("to_date"))

		subquery = subquery.groupby(sle1.item_code)

		query = (
			frappe.qb.from_(sle2)
			.inner_join(subquery)
			.on((sle2.item_code == subquery.item_code) & (sle2.posting_datetime == subquery.max_dt))
			.select(sle2.item_code, sle2.valuation_rate)
			.where((sle2.voucher_type == "Delivery Note") & (sle2.docstatus == 1) & (sle2.is_cancelled == 0))
		)

		if self.filters.get("company"):
			query = query.where(sle2.company == self.filters.get("company"))
		if self.filters.get("to_date"):
			query = query.where(sle2.posting_date <= self.filters.get("to_date"))

		query = query.groupby(sle2.item_code)

		rates = query.run(as_dict=True)
		return {r["item_code"]: flt(r["valuation_rate"]) for r in rates}

	def get_trading_item_groups(self):
		groups = {"TRADING"}
		try:
			if frappe.db.exists("Item Group", "TRADING"):
				descendants = get_descendants_of("Item Group", "TRADING", ignore_permissions=True) or []
				groups.update(descendants)
		except Exception:
			pass
		return {g.upper() for g in groups}

	def prepare_opening_stock(self) -> None:
		super().prepare_opening_stock()
		for row in self.item_warehouse_map.values():
			row["stock_in_qty"] = 0.0
			row["stock_in_val"] = 0.0
			row["out_qty_sell"] = 0.0

	def initialize_data(self, group_by_key, entry):
		super().initialize_data(group_by_key, entry)
		self.item_warehouse_map[group_by_key]["stock_in_qty"] = 0.0
		self.item_warehouse_map[group_by_key]["stock_in_val"] = 0.0
		self.item_warehouse_map[group_by_key]["out_qty_sell"] = 0.0

	def prepare_sle_query(self):
		super().prepare_sle_query()

		sle = frappe.qb.DocType("Stock Ledger Entry")
		se = frappe.qb.DocType("Stock Entry")

		self.sle_query = (
			self.sle_query.left_join(se)
			.on((sle.voucher_type == "Stock Entry") & (sle.voucher_no == se.name))
			.select(
				se.purpose.as_("stock_entry_purpose"),
			)
		)

	def prepare_item_warehouse_map(self, entry, group_by_key):
		qty_dict = self.item_warehouse_map[group_by_key]
		for field in self.inventory_dimensions:
			qty_dict[field] = entry.get(field)

		qty_diff = flt(entry.actual_qty)
		value_diff = flt(entry.stock_value_difference)

		if entry.posting_date < self.from_date or entry.voucher_no in self.opening_vouchers.get(
			entry.voucher_type, []
		):
			qty_dict.opening_qty += qty_diff
			qty_dict.opening_val += value_diff

		elif entry.posting_date >= self.from_date and entry.posting_date <= self.to_date:
			self.add_period_movement(qty_dict, entry, qty_diff, value_diff)

		if entry.voucher_type == "Delivery Note" and flt(entry.valuation_rate):
			self.trading_dn_rates[entry.item_code] = flt(entry.valuation_rate)

		qty_dict.bal_qty = (
			qty_dict.opening_qty
			+ qty_dict.stock_in_qty
			- qty_dict.out_qty
			- flt(qty_dict.get("out_qty_sell"))
		)
		qty_dict.bal_val = qty_dict.opening_val + qty_dict.stock_in_val - qty_dict.out_val
		qty_dict.val_rate = self.get_valuation_rate(qty_dict, fallback_rate=entry.valuation_rate)

	def add_period_movement(self, qty_dict, entry, qty_diff, value_diff):
		if flt(qty_diff, self.float_precision) >= 0:
			if self.is_valid_in(entry):
				# In Qty and the balance both include only Purchase Receipt inflows.
				qty_dict.stock_in_qty += qty_diff
				qty_dict.stock_in_val += value_diff
				if entry.voucher_type == "Purchase Receipt":
					qty_dict.in_qty += qty_diff
					qty_dict.in_val += value_diff
		elif self.is_valid_out(entry):
			qty_dict.out_qty += abs(qty_diff)
			qty_dict.out_val += abs(value_diff)
		elif self.is_valid_sell_out(entry, qty_diff):
			qty_dict.out_qty_sell = flt(qty_dict.get("out_qty_sell")) + abs(qty_diff)
			qty_dict.out_val += abs(value_diff)

	def is_valid_in(self, entry) -> bool:
		return entry.voucher_type == "Purchase Receipt"

	def is_valid_out(self, entry) -> bool:
		if entry.voucher_type != "Stock Entry":
			return False

		purpose = entry.get("stock_entry_purpose")
		# Out Qty is reserved for material consumed from a warehouse: manufacture
		# transfers at the source warehouse and Material Issue entries. A normal
		# Material Transfer is an internal movement, so it is not an outbound
		# consumption in this report.
		return purpose in ("Material Transfer for Manufacture", "Material Issue")

	def is_valid_sell_out(self, entry, qty_diff) -> bool:
		"""Return only actual Delivery Note stock issues, excluding returns."""
		return entry.voucher_type == "Delivery Note" and flt(qty_diff, self.float_precision) < 0

	def aggregate_by_item(self):
		aggregated = {}
		for row in self.data:
			key = [row.get("company"), row.get("item_code")]
			if self.filters.get("show_dimension_wise_stock"):
				key.extend(row.get(dimension) for dimension in self.inventory_dimensions)
			group_key = tuple(key)

			if group_key not in aggregated:
				entry = frappe._dict(row.copy())
				entry["warehouse"] = ""
				aggregated[group_key] = entry
				continue

			agg = aggregated[group_key]
			for field in AGGREGATED_FIELDS:
				agg[field] = flt(agg.get(field)) + flt(row.get(field))

		for agg in aggregated.values():
			agg["val_rate"] = self.get_valuation_rate(agg, fallback_rate=agg.get("val_rate"))

		data = list(aggregated.values())
		if not self.filters.get("include_zero_stock_items"):
			data = [d for d in data if not (d.bal_qty == 0 and d.bal_val == 0)]

		self.data = data

	def get_columns(self):
		columns = super().get_columns()

		out_qty_sell_column = {
			"label": _("Out Qty (Sell)"),
			"fieldname": "out_qty_sell",
			"fieldtype": "Float",
			"width": 110,
			"convertible": "qty",
		}

		out_qty_index = next(
			(index for index, column in enumerate(columns) if column.get("fieldname") == "out_qty"),
			None,
		)
		if out_qty_index is not None:
			columns.insert(out_qty_index + 1, out_qty_sell_column)
		else:
			columns.append(out_qty_sell_column)

		if not self.is_warehouse_wise():
			columns = [c for c in columns if c.get("fieldname") != "warehouse"]
		return columns

	def apply_warehouse_filters(self, query, sle):
		query = super().apply_warehouse_filters(query, sle)
		if not self.filters.get("warehouse"):
			query = query.where(~sle.warehouse.like("%Work In Progress%"))
		return query

	def apply_items_filters(self, query, item_table):
		if item_group := self.filters.get("item_group"):
			children = get_descendants_of("Item Group", item_group, ignore_permissions=True) or []
			query = query.where(item_table.item_group.isin([*children, item_group]))
		else:
			query = query.where(item_table.item_group.isin(get_all_allowed_item_groups()))

		if item_codes := self.filters.get("item_code"):
			if isinstance(item_codes, str):
				item_codes = [item_codes]
			query = query.where(item_table.name.isin(item_codes))

		if brand := self.filters.get("brand"):
			query = query.where(item_table.brand == brand)

		return query

	def get_itemwise_conversion_factor(self):
		items = [d.item_code for d in self.data]
		if not items:
			return frappe._dict({})

		table = frappe.qb.DocType("UOM Conversion Detail")
		query = (
			frappe.qb.from_(table)
			.select(table.conversion_factor, table.parent)
			.where((table.parenttype == "Item") & (table.uom == self.filters.include_uom))
			.where(table.parent.isin(items))
		)
		return frappe._dict(query.run(as_dict=False))

	def get_variant_values_for(self):
		attribute_map = {}
		items = [d.item_code for d in self.data]
		if not items:
			return attribute_map

		attribute_info = frappe.get_all(
			"Item Variant Attribute",
			fields=["parent", "attribute", "attribute_value"],
			filters={"parent": ("in", items)},
		)
		for attr in attribute_info:
			attribute_map.setdefault(attr["parent"], {})
			attribute_map[attr["parent"]].update({attr["attribute"]: attr["attribute_value"]})
		return attribute_map


def execute(filters=None):
	filters = frappe._dict(filters or {})
	validate_date_range(filters)

	selected_group = filters.get("item_group")
	if selected_group and selected_group not in set(get_all_allowed_item_groups()):
		frappe.throw(
			_("Item Group must be one of: {0} (or their sub-groups)").format(", ".join(BASE_ITEM_GROUPS))
		)

	return RMStockBalanceReport(filters).run()


@frappe.whitelist()
def get_item_group_query(doctype, txt, searchfield, start, page_len, filters, as_dict=False):
	allowed_groups = get_all_allowed_item_groups()

	matching_groups = [g for g in allowed_groups if not txt or txt.lower() in g.lower()]
	matching_groups.sort()

	start_idx = int(start or 0)
	page_length = int(page_len or 20)
	paged_groups = matching_groups[start_idx : start_idx + page_length]

	if as_dict:
		return [{"name": g} for g in paged_groups]
	return [(g,) for g in paged_groups]


@frappe.whitelist()
def get_rm_items(txt=None, item_group=None):
	if item_group:
		allowed_groups = [item_group]
		if frappe.db.exists("Item Group", item_group):
			descendants = get_descendants_of("Item Group", item_group, ignore_permissions=True) or []
			allowed_groups.extend(descendants)
	else:
		allowed_groups = get_all_allowed_item_groups()

	from erpnext.controllers.queries import item_query

	data = item_query(
		doctype="Item",
		txt=txt or "",
		searchfield="name",
		start=0,
		page_len=20,
		filters={"item_group": ["in", allowed_groups], "is_stock_item": 1},
		as_dict=True,
	)

	return [
		{"value": d.get("name"), "description": d.get("item_name") or d.get("description")}
		for d in (data or [])
	]

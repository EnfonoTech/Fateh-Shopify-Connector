# Copyright (c) 2026, siva@enfono.com and contributors
# For license information, please see license.txt

"""
Which Items a Shopify Store selects automatically for item sync.

One implementation, used by every path that asks "is this item eligible?": Sync All Items, the per-item
Sync to Shopify button, the Item / Item Price save hooks, the removal scope and the preview. Keeping them on
one function is what stops the paths from disagreeing.

An item is eligible for a store when either:

1. it has an ``Item Shopify Store`` row for the store with ``enabled = 1`` (manual override), or
2. it has no row for the store and it passes the store's automatic selection.

A row with ``enabled = 0`` always wins over the automatic selection (explicitly "do not sync").

Automatic selection combines these with AND. Disabled items are never selected:

* the store's Item Filters rows (Field Equals / In / Not In / Has Value)
* Brands: the item's brand is one of the listed brands (when any are listed)
* Item Groups: the item's group is one of the listed groups, or one of their sub-groups when
  "Include Sub-groups" is ticked (when any are listed)
* Only Items Defined for This Company: the item has an Item Default row for the store's company
* Only Stock Items: Maintain Stock is ticked

Brands, Item Groups, Item Filters and the company option are *selectors*. "Only Stock Items" only narrows:
with no selector the automatic selection is empty, so ticking it alone does not select every stock item.
"""

import json
from urllib.parse import quote

import frappe
from frappe.utils import cint, cstr

PREVIEW_ROWS = 25

# Keep `in` lists well under Frappe's query-size cap
_CHUNK = 1000


def _csv(value: str | None) -> list[str]:
	return [v.strip() for v in cstr(value).split(",") if v.strip()]


def has_selection_criteria(store) -> bool:
	"""True when the store has at least one selector (filters, brands, item groups or the company option)."""
	return bool(
		store.get("item_filters")
		or store.get("item_brands")
		or store.get("item_groups")
		or store.get("only_company_items")
	)


def expand_item_groups(groups: list[str], include_children: bool) -> list[str]:
	"""The listed Item Groups plus, when asked, every sub-group below them (Item Group is a tree)."""
	groups = [g for g in groups if g]
	if not groups or not include_children:
		return sorted(set(groups))

	expanded = set(groups)
	for node in frappe.get_all("Item Group", filters={"name": ["in", groups]}, fields=["lft", "rgt"]):
		expanded.update(
			frappe.get_all(
				"Item Group",
				filters={"lft": [">=", node.lft], "rgt": ["<=", node.rgt]},
				pluck="name",
			)
		)
	return sorted(expanded)


def _as_list(value) -> list[str]:
	"""A list of non-empty strings from a list, a JSON string, a comma-separated string or row dicts."""
	if value in (None, ""):
		return []
	if isinstance(value, str):
		try:
			value = json.loads(value)
		except ValueError:
			value = value.split(",")
	if isinstance(value, str):
		value = [value]

	result: list[str] = []
	for entry in value or []:
		if isinstance(entry, dict):
			entry = entry.get("brand") or entry.get("item_group") or entry.get("name")
		entry = cstr(entry).strip()
		if entry and entry not in result:
			result.append(entry)
	return result


def make_run_scope(brands=None, item_groups=None, include_children=1) -> dict:
	"""
	A one-off limit for a single run (Sync All Items, Remove Items from Shopify), chosen in the dialog
	instead of changing the store's saved selection. Accepts lists or JSON strings from the browser.
	"""
	return {
		"brands": _as_list(brands),
		"item_groups": _as_list(item_groups),
		"include_children": bool(cint(include_children)),
	}


def has_run_scope(run_scope: dict | None) -> bool:
	return bool(run_scope and (run_scope.get("brands") or run_scope.get("item_groups")))


def describe_run_scope(run_scope: dict | None) -> list[str]:
	if not has_run_scope(run_scope):
		return []
	lines = []
	if run_scope["brands"]:
		lines.append("This run only, Brand is one of: " + ", ".join(run_scope["brands"]))
	if run_scope["item_groups"]:
		suffix = " (and their sub-groups)" if run_scope.get("include_children") else ""
		lines.append("This run only, Item Group is one of: " + ", ".join(run_scope["item_groups"]) + suffix)
	return lines


def filter_items_by_scope(item_codes: list[str], run_scope: dict | None) -> list[str]:
	"""
	Keep only the item codes that also match the run scope (brand and item group, both when both are set).
	No scope returns the codes unchanged. Order is preserved.
	"""
	if not has_run_scope(run_scope) or not item_codes:
		return list(item_codes)

	extra: list = []
	if run_scope["brands"]:
		extra.append(["Item", "brand", "in", run_scope["brands"]])
	if run_scope["item_groups"]:
		groups = expand_item_groups(run_scope["item_groups"], run_scope.get("include_children"))
		extra.append(["Item", "item_group", "in", groups])

	keep: set[str] = set()
	for start in range(0, len(item_codes), _CHUNK):
		chunk = item_codes[start : start + _CHUNK]
		keep.update(frappe.get_all("Item", filters=[["Item", "name", "in", chunk], *extra], pluck="name"))
	return [code for code in item_codes if code in keep]


def describe_selection(store) -> list[str]:
	"""Human-readable list of the criteria in force, for the preview dialog."""
	if not has_selection_criteria(store):
		return []

	lines = ["Item is not disabled"]
	for row in store.get("item_filters") or []:
		field = cstr(row.erpnext_field).strip()
		if row.filter_type == "Field Equals":
			lines.append(f"{field} = {row.field_value}")
		elif row.filter_type == "Field In":
			lines.append(f"{field} in ({row.field_value})")
		elif row.filter_type == "Field Not In":
			lines.append(f"{field} not in ({row.field_value})")
		else:
			lines.append(f"{field} has a value")

	brands = [r.brand for r in store.get("item_brands") or [] if r.brand]
	if brands:
		lines.append("Brand is one of: " + ", ".join(brands))
	groups = [r.item_group for r in store.get("item_groups") or [] if r.item_group]
	if groups:
		suffix = " (and their sub-groups)" if store.get("include_item_group_children") else ""
		lines.append("Item Group is one of: " + ", ".join(groups) + suffix)
	if store.get("only_company_items"):
		lines.append(f"Has an Item Default for company {store.company}")
	if store.get("only_stock_items"):
		lines.append("Maintain Stock is ticked")
	return lines


def build_selection_filters(store, item_code: str | None = None) -> list | None:
	"""
	List-form Frappe filters for the store's automatic selection, or ``None`` when the store has no
	selector (then nothing is auto-selected). Pass ``item_code`` to test a single item.
	"""
	if not has_selection_criteria(store):
		return None

	filters: list = [["Item", "disabled", "=", 0]]
	if item_code:
		filters.append(["Item", "name", "=", item_code])

	for row in store.get("item_filters") or []:
		field = cstr(row.erpnext_field).strip()
		ftype = row.filter_type
		value = row.field_value or ""

		if ftype == "Field Equals":
			filters.append(["Item", field, "=", value])
		elif ftype == "Field In":
			values = _csv(value)
			if values:
				filters.append(["Item", field, "in", values])
		elif ftype == "Field Not In":
			values = _csv(value)
			if values:
				filters.append(["Item", field, "not in", values])
		elif ftype in ("Field Has Value", "Field Not Empty"):
			filters.append(["Item", field, "is", "set"])

	brands = [r.brand for r in store.get("item_brands") or [] if r.brand]
	if brands:
		filters.append(["Item", "brand", "in", brands])
	groups = [r.item_group for r in store.get("item_groups") or [] if r.item_group]
	if groups:
		filters.append(
			[
				"Item",
				"item_group",
				"in",
				expand_item_groups(groups, cint(store.get("include_item_group_children"))),
			]
		)
	if store.get("only_stock_items"):
		filters.append(["Item", "is_stock_item", "=", 1])
	if store.get("only_company_items"):
		filters.append(["Item Default", "company", "=", store.company])

	return filters


def get_selected_items(store) -> list[str]:
	"""Item codes the store's automatic selection picks."""
	filters = build_selection_filters(store)
	if filters is None:
		return []
	return sorted(set(frappe.get_all("Item", filters=filters, pluck="name")))


def is_item_selected(item_code: str, store) -> bool:
	"""Does the store's automatic selection pick this one item?"""
	filters = build_selection_filters(store, item_code=item_code)
	if filters is None:
		return False
	return bool(frappe.get_all("Item", filters=filters, pluck="name", limit=1))


def collect_eligible_items(store) -> list[str]:
	"""Every item code eligible for the store: enabled rows plus the automatic selection, minus disabled rows."""
	explicit_items = set(
		frappe.get_all(
			"Item Shopify Store",
			filters={"shopify_store": store.name, "enabled": 1},
			pluck="parent",
		)
	)

	if not has_selection_criteria(store):
		return list(explicit_items)

	# A row with enabled=0 is an explicit "do not sync" that wins over the automatic selection
	explicitly_disabled = set(
		frappe.get_all(
			"Item Shopify Store",
			filters={"shopify_store": store.name, "enabled": 0},
			pluck="parent",
		)
	)
	return list(explicit_items | (set(get_selected_items(store)) - explicitly_disabled))


def shopify_admin_product_url(shop_domain: str | None, product_id: str | None) -> str | None:
	"""Link to a product in the Shopify admin, or ``None`` when there is no product ID."""
	product_id = cstr(product_id).strip()
	domain = cstr(shop_domain).strip().lower()
	if not product_id or not domain:
		return None

	suffix = ".myshopify.com"
	if domain.endswith(suffix):
		handle = quote(domain[: -len(suffix)], safe="-")
		return f"https://admin.shopify.com/store/{handle}/products/{quote(product_id, safe='')}"
	return f"https://{quote(domain, safe='.-:')}/admin/products/{quote(product_id, safe='')}"


def _linked_products(store_name: str) -> dict[str, str]:
	"""``{item_code: shopify_product_id}`` for every item of the store that already points at a product."""
	rows = frappe.get_all(
		"Item Shopify Store",
		filters={"shopify_store": store_name, "shopify_product_id": ["!=", ""]},
		fields=["parent", "shopify_product_id"],
	)
	return {r.parent: r.shopify_product_id for r in rows}


@frappe.whitelist()
def preview_eligible_items(
	store_name: str,
	limit: int = PREVIEW_ROWS,
	brands=None,
	item_groups=None,
	include_item_group_children=1,
) -> dict:
	"""
	What Sync All Items would push for this store, without pushing anything: the counts, the selection
	criteria in force and a list of items. Each listed item has its ERPNext item code and name and, when it
	is already pushed, a link to its product in the Shopify admin. Items already in Shopify are listed first
	(they will be updated); the rest will be created.

	``brands`` / ``item_groups`` limit this one run further (the Sync All Items dialog); the counts and the
	list then show exactly what that run would push.
	"""
	frappe.has_permission("Shopify Store", "read", store_name, throw=True)
	store = frappe.get_doc("Shopify Store", store_name)
	limit = max(1, min(cint(limit) or PREVIEW_ROWS, 200))
	run_scope = make_run_scope(brands, item_groups, include_item_group_children)

	eligible = filter_items_by_scope(collect_eligible_items(store), run_scope)
	linked = _linked_products(store.name)
	linked_count = sum(1 for code in eligible if code in linked)
	explicit_count = frappe.db.count("Item Shopify Store", {"shopify_store": store.name, "enabled": 1})

	# already-in-Shopify items first, then by item code
	shown = sorted(eligible, key=lambda code: (code not in linked, code))[:limit]
	names = {}
	if shown:
		names = {
			r.name: r.item_name
			for r in frappe.get_all("Item", filters={"name": ["in", shown]}, fields=["name", "item_name"])
		}

	items = [
		{
			"item_code": code,
			"item_name": names.get(code) or "",
			"shopify_product_id": linked.get(code),
			"shopify_url": shopify_admin_product_url(store.shop_domain, linked.get(code)),
		}
		for code in shown
	]

	return {
		"count": len(eligible),
		"linked_count": linked_count,
		"new_count": len(eligible) - linked_count,
		"explicit_rows": explicit_count,
		"items": items,
		"shown": len(items),
		"criteria": describe_selection(store) + describe_run_scope(run_scope),
		"run_scope_active": has_run_scope(run_scope),
		"has_selector": has_selection_criteria(store),
		"only_stock_without_selector": bool(store.get("only_stock_items"))
		and not has_selection_criteria(store),
	}

# Copyright (c) 2026, siva@enfono.com and contributors
# For license information, please see license.txt

"""
Unit tests for the item selection rules (filters, brands, company, stock) and the code paths that share
them. They mock Frappe and the database, so they need no site and never write to the database.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe

from fateh_shopify_connector.fateh_shopify_connector import item_selection as sel
from fateh_shopify_connector.fateh_shopify_connector import product
from fateh_shopify_connector.fateh_shopify_connector import utils as shopify_utils

_MISSING = object()
_saved_flags = _MISSING


def setUpModule():
	# @frappe.whitelist() type-checks arguments and reads frappe.local.flags, which only exists once a
	# site is initialised. Provide it so whitelisted functions can be called without a site.
	global _saved_flags
	_saved_flags = getattr(frappe.local, "flags", _MISSING)
	frappe.local.flags = frappe._dict(in_test=True)


def tearDownModule():
	if _saved_flags is _MISSING:
		del frappe.local.flags
	else:
		frappe.local.flags = _saved_flags


def make_store(
	filters=(), brands=(), company_items=0, stock_items=0, company="Co", groups=(), include_children=1
):
	return frappe._dict(
		name="s.myshopify.com",
		shop_domain="s.myshopify.com",
		company=company,
		item_filters=[SimpleNamespace(**f) for f in filters],
		item_brands=[SimpleNamespace(brand=b) for b in brands],
		item_groups=[SimpleNamespace(item_group=g) for g in groups],
		include_item_group_children=include_children,
		only_company_items=company_items,
		only_stock_items=stock_items,
	)


def flt_row(ftype, field, value=""):
	return {"filter_type": ftype, "erpnext_field": field, "field_value": value}


class TestSelectionRules(unittest.TestCase):
	def test_no_criteria_selects_nothing(self):
		store = make_store()
		self.assertFalse(sel.has_selection_criteria(store))
		self.assertIsNone(sel.build_selection_filters(store))
		self.assertEqual(sel.describe_selection(store), [])

	def test_only_stock_items_alone_is_not_a_selector(self):
		store = make_store(stock_items=1)
		self.assertFalse(sel.has_selection_criteria(store))
		self.assertIsNone(sel.build_selection_filters(store))

	def test_each_selector_counts(self):
		self.assertTrue(sel.has_selection_criteria(make_store(filters=[flt_row("Field Has Value", "image")])))
		self.assertTrue(sel.has_selection_criteria(make_store(brands=["Acme"])))
		self.assertTrue(sel.has_selection_criteria(make_store(company_items=1)))

	def test_disabled_items_are_always_excluded(self):
		filters = sel.build_selection_filters(make_store(brands=["Acme"]))
		self.assertEqual(filters[0], ["Item", "disabled", "=", 0])

	def test_brands_become_an_in_filter(self):
		filters = sel.build_selection_filters(make_store(brands=["Acme", "Zed"]))
		self.assertIn(["Item", "brand", "in", ["Acme", "Zed"]], filters)

	def test_stock_and_company_narrow_the_selection(self):
		filters = sel.build_selection_filters(
			make_store(brands=["Acme"], stock_items=1, company_items=1, company="SFB")
		)
		self.assertIn(["Item", "is_stock_item", "=", 1], filters)
		self.assertIn(["Item Default", "company", "=", "SFB"], filters)

	def test_company_alone_selects_that_companys_items(self):
		filters = sel.build_selection_filters(make_store(company_items=1, company="SFB"))
		self.assertEqual(filters, [["Item", "disabled", "=", 0], ["Item Default", "company", "=", "SFB"]])

	def test_existing_filter_types_translate_as_before(self):
		store = make_store(
			filters=[
				flt_row("Field Equals", "item_group", "Pipes"),
				flt_row("Field In", "item_group", "A, B"),
				flt_row("Field Not In", "stock_uom", "Box , Kg"),
				flt_row("Field Has Value", "image"),
				flt_row("Field Not Empty", "description"),
			]
		)
		filters = sel.build_selection_filters(store)
		self.assertIn(["Item", "item_group", "=", "Pipes"], filters)
		self.assertIn(["Item", "item_group", "in", ["A", "B"]], filters)
		self.assertIn(["Item", "stock_uom", "not in", ["Box", "Kg"]], filters)
		self.assertIn(["Item", "image", "is", "set"], filters)
		self.assertIn(["Item", "description", "is", "set"], filters)

	def test_two_filters_on_the_same_field_both_apply(self):
		store = make_store(
			filters=[flt_row("Field In", "item_group", "A,B"), flt_row("Field Not In", "item_group", "B")]
		)
		filters = sel.build_selection_filters(store)
		self.assertIn(["Item", "item_group", "in", ["A", "B"]], filters)
		self.assertIn(["Item", "item_group", "not in", ["B"]], filters)

	def test_a_list_filter_with_no_values_is_ignored(self):
		filters = sel.build_selection_filters(make_store(filters=[flt_row("Field In", "item_group", " , ")]))
		self.assertEqual(filters, [["Item", "disabled", "=", 0]])

	def test_single_item_check_adds_the_name(self):
		filters = sel.build_selection_filters(make_store(brands=["Acme"]), item_code="ITEM-1")
		self.assertIn(["Item", "name", "=", "ITEM-1"], filters)

	def test_describe_lists_every_criterion(self):
		store = make_store(
			filters=[flt_row("Field Equals", "item_group", "Pipes")],
			brands=["Acme"],
			stock_items=1,
			company_items=1,
			company="SFB",
		)
		text = " | ".join(sel.describe_selection(store))
		for part in (
			"not disabled",
			"item_group = Pipes",
			"Brand is one of: Acme",
			"company SFB",
			"Maintain Stock",
		):
			self.assertIn(part, text)


class TestSelectionQueries(unittest.TestCase):
	def test_selected_items_are_unique_and_sorted(self):
		with patch.object(sel.frappe, "get_all", return_value=["B", "A", "B"]) as get_all:
			self.assertEqual(sel.get_selected_items(make_store(brands=["Acme"])), ["A", "B"])
		self.assertEqual(get_all.call_args.args[0], "Item")

	def test_no_selector_means_no_query(self):
		with patch.object(sel.frappe, "get_all") as get_all:
			self.assertEqual(sel.get_selected_items(make_store()), [])
			self.assertFalse(sel.is_item_selected("ITEM-1", make_store()))
		get_all.assert_not_called()

	def test_is_item_selected_checks_one_item(self):
		with patch.object(sel.frappe, "get_all", return_value=["ITEM-1"]) as get_all:
			self.assertTrue(sel.is_item_selected("ITEM-1", make_store(brands=["Acme"])))
		self.assertEqual(get_all.call_args.kwargs["limit"], 1)
		self.assertIn(["Item", "name", "=", "ITEM-1"], get_all.call_args.kwargs["filters"])
		with patch.object(sel.frappe, "get_all", return_value=[]):
			self.assertFalse(sel.is_item_selected("ITEM-2", make_store(brands=["Acme"])))


class TestCollectEligible(unittest.TestCase):
	def _collect(self, store, explicit_enabled, explicit_disabled, selected):
		def get_all(doctype, filters=None, pluck=None, **kwargs):
			if doctype == "Item Shopify Store":
				return list(explicit_enabled if filters["enabled"] == 1 else explicit_disabled)
			if doctype == "Item":
				return list(selected)
			raise AssertionError(f"unexpected get_all({doctype})")

		with patch.object(sel.frappe, "get_all", side_effect=get_all):
			return sorted(sel.collect_eligible_items(store))

	def test_a_disabled_row_beats_the_automatic_selection(self):
		store = make_store(brands=["Acme"])
		self.assertEqual(self._collect(store, ["A"], ["B"], ["B", "C"]), ["A", "C"])

	def test_enabled_rows_are_kept_even_when_the_selection_misses_them(self):
		self.assertEqual(self._collect(make_store(brands=["Acme"]), ["A"], [], []), ["A"])

	def test_without_a_selector_only_enabled_rows_count(self):
		self.assertEqual(self._collect(make_store(), ["A"], ["B"], ["B", "C"]), ["A"])
		self.assertEqual(self._collect(make_store(stock_items=1), ["A"], [], ["B", "C"]), ["A"])

	def test_product_wrapper_delegates(self):
		with patch.object(product, "collect_eligible_items", return_value=["X"]) as collect:
			store = make_store(brands=["Acme"])
			self.assertEqual(product._collect_eligible_items(store), ["X"])
		collect.assert_called_once_with(store)


class TestItemGroups(unittest.TestCase):
	def test_an_item_group_is_a_selector(self):
		self.assertTrue(sel.has_selection_criteria(make_store(groups=["Pipes"])))

	def test_groups_without_children_are_used_as_listed(self):
		with patch.object(sel.frappe, "get_all") as get_all:
			self.assertEqual(sel.expand_item_groups(["B", "A", "A"], include_children=False), ["A", "B"])
		get_all.assert_not_called()

	def test_children_are_added_from_the_tree(self):
		def get_all(doctype, filters=None, fields=None, pluck=None, **kwargs):
			self.assertEqual(doctype, "Item Group")
			if fields:  # the lft/rgt of the listed groups
				return [SimpleNamespace(lft=2, rgt=9)]
			self.assertEqual(filters, {"lft": [">=", 2], "rgt": ["<=", 9]})
			return ["Pipes", "Pipes - Round", "Pipes - Square"]

		with patch.object(sel.frappe, "get_all", side_effect=get_all):
			result = sel.expand_item_groups(["Pipes"], include_children=True)
		self.assertEqual(result, ["Pipes", "Pipes - Round", "Pipes - Square"])

	def test_the_filter_uses_the_expanded_groups(self):
		store = make_store(groups=["Pipes"], include_children=1)
		with patch.object(sel, "expand_item_groups", return_value=["Pipes", "Pipes - Round"]) as expand:
			filters = sel.build_selection_filters(store)
		expand.assert_called_once_with(["Pipes"], 1)
		self.assertIn(["Item", "item_group", "in", ["Pipes", "Pipes - Round"]], filters)

	def test_without_sub_groups_only_the_listed_groups_are_asked_for(self):
		store = make_store(groups=["Pipes"], include_children=0)
		with patch.object(sel.frappe, "get_all") as get_all:
			filters = sel.build_selection_filters(store)
		get_all.assert_not_called()
		self.assertIn(["Item", "item_group", "in", ["Pipes"]], filters)

	def test_groups_combine_with_brands_and_stock(self):
		store = make_store(groups=["Pipes"], include_children=0, brands=["Acme"], stock_items=1)
		with patch.object(sel.frappe, "get_all"):
			filters = sel.build_selection_filters(store)
		self.assertIn(["Item", "item_group", "in", ["Pipes"]], filters)
		self.assertIn(["Item", "brand", "in", ["Acme"]], filters)
		self.assertIn(["Item", "is_stock_item", "=", 1], filters)

	def test_describe_mentions_groups_and_sub_groups(self):
		text = " | ".join(sel.describe_selection(make_store(groups=["Pipes", "Sheets"], include_children=1)))
		self.assertIn("Item Group is one of: Pipes, Sheets (and their sub-groups)", text)
		text = " | ".join(sel.describe_selection(make_store(groups=["Pipes"], include_children=0)))
		self.assertIn("Item Group is one of: Pipes", text)
		self.assertNotIn("sub-groups", text)


class TestShopifyAdminUrl(unittest.TestCase):
	def test_myshopify_domain_gets_the_admin_store_url(self):
		self.assertEqual(
			sel.shopify_admin_product_url("h1d3nf-zu.myshopify.com", "9449110339806"),
			"https://admin.shopify.com/store/h1d3nf-zu/products/9449110339806",
		)

	def test_domain_is_case_and_space_insensitive(self):
		self.assertEqual(
			sel.shopify_admin_product_url("  H1D3NF-ZU.MyShopify.com ", "1"),
			"https://admin.shopify.com/store/h1d3nf-zu/products/1",
		)

	def test_a_custom_domain_falls_back_to_its_own_admin(self):
		self.assertEqual(
			sel.shopify_admin_product_url("shop.example.com", "42"),
			"https://shop.example.com/admin/products/42",
		)

	def test_no_product_id_means_no_link(self):
		self.assertIsNone(sel.shopify_admin_product_url("s.myshopify.com", None))
		self.assertIsNone(sel.shopify_admin_product_url("s.myshopify.com", ""))
		self.assertIsNone(sel.shopify_admin_product_url("", "1"))

	def test_odd_characters_are_not_passed_through(self):
		url = sel.shopify_admin_product_url("a b/c.myshopify.com", "1/../2")
		self.assertNotIn(" ", url)
		self.assertNotIn("/../", url)


class TestPreview(unittest.TestCase):
	def _preview(self, store, eligible, linked=None, names=None, explicit=0, **kwargs):
		linked = linked or {}
		names = names or {}

		def get_all(doctype, filters=None, fields=None, pluck=None, **kw):
			if doctype == "Item Shopify Store":
				return [SimpleNamespace(parent=c, shopify_product_id=p) for c, p in linked.items()]
			if doctype == "Item":
				wanted = filters["name"][1]
				return [SimpleNamespace(name=c, item_name=names.get(c, c + " name")) for c in wanted]
			raise AssertionError(f"unexpected get_all({doctype})")

		with (
			patch.object(sel.frappe, "has_permission", return_value=True),
			patch.object(sel.frappe, "get_doc", return_value=store),
			patch.object(sel, "collect_eligible_items", return_value=list(eligible)),
			patch.object(sel.frappe, "get_all", side_effect=get_all),
			patch.object(sel.frappe, "db", MagicMock(count=MagicMock(return_value=explicit))),
		):
			return sel.preview_eligible_items("s.myshopify.com", **kwargs)

	def test_preview_reports_counts_items_and_criteria(self):
		store = make_store(brands=["Acme"], stock_items=1)
		result = self._preview(store, [f"I{n:03d}" for n in range(40)], explicit=3)
		self.assertEqual(result["count"], 40)
		self.assertEqual(result["explicit_rows"], 3)
		self.assertEqual(result["shown"], sel.PREVIEW_ROWS)
		self.assertEqual(len(result["items"]), sel.PREVIEW_ROWS)
		self.assertTrue(result["has_selector"])
		self.assertFalse(result["only_stock_without_selector"])
		self.assertIn("Brand is one of: Acme", result["criteria"])

	def test_each_item_carries_its_name_and_a_shopify_link_when_pushed(self):
		store = make_store(brands=["Acme"])
		result = self._preview(
			store,
			["A", "B"],
			linked={"B": "9449110339806"},
			names={"A": "Alpha", "B": "Bravo"},
		)
		by_code = {i["item_code"]: i for i in result["items"]}
		self.assertEqual(by_code["A"]["item_name"], "Alpha")
		self.assertIsNone(by_code["A"]["shopify_url"])
		self.assertIsNone(by_code["A"]["shopify_product_id"])
		self.assertEqual(by_code["B"]["shopify_product_id"], "9449110339806")
		self.assertEqual(
			by_code["B"]["shopify_url"], "https://admin.shopify.com/store/s/products/9449110339806"
		)

	def test_items_already_in_shopify_are_listed_first(self):
		store = make_store(brands=["Acme"])
		result = self._preview(store, ["A", "B", "C", "D"], linked={"C": "3", "D": "4"})
		self.assertEqual([i["item_code"] for i in result["items"]], ["C", "D", "A", "B"])

	def test_linked_and_new_counts_cover_all_eligible_items_not_just_the_page(self):
		store = make_store(brands=["Acme"])
		eligible = [f"I{n:03d}" for n in range(60)]
		linked = {c: str(i) for i, c in enumerate(eligible[:30])}
		linked["NOT-ELIGIBLE"] = "999"  # linked but not selected: must not be counted
		result = self._preview(store, eligible, linked=linked, limit=10)
		self.assertEqual(result["count"], 60)
		self.assertEqual(result["linked_count"], 30)
		self.assertEqual(result["new_count"], 30)
		self.assertEqual(result["shown"], 10)

	def test_the_page_size_is_bounded(self):
		store = make_store(brands=["Acme"])
		eligible = [f"I{n:03d}" for n in range(300)]
		self.assertEqual(self._preview(store, eligible, limit=5000)["shown"], 200)
		self.assertEqual(self._preview(store, eligible, limit=0)["shown"], sel.PREVIEW_ROWS)
		self.assertEqual(self._preview(store, eligible, limit=-4)["shown"], 1)

	def test_nothing_eligible_lists_nothing_and_asks_for_no_names(self):
		store = make_store(brands=["Acme"])
		result = self._preview(store, [])
		self.assertEqual((result["count"], result["items"], result["shown"]), (0, [], 0))

	def test_preview_warns_when_only_stock_is_ticked_without_a_selector(self):
		store = make_store(stock_items=1)
		result = self._preview(store, [])
		self.assertTrue(result["only_stock_without_selector"])
		self.assertFalse(result["has_selector"])
		self.assertEqual(result["count"], 0)


class TestSharedEligibilityPaths(unittest.TestCase):
	STORE = make_store(brands=["Acme"])

	def test_per_item_sql_path_respects_rows_then_selection(self):
		with patch.object(product.frappe, "db", MagicMock()) as db:
			db.get_value.return_value = 1
			self.assertTrue(product._is_item_eligible_for_store_sql("ITEM-1", self.STORE))
			db.get_value.return_value = 0
			self.assertFalse(product._is_item_eligible_for_store_sql("ITEM-1", self.STORE))
			db.get_value.return_value = None
			with patch.object(product, "is_item_selected", return_value=True) as selected:
				self.assertTrue(product._is_item_eligible_for_store_sql("ITEM-1", self.STORE))
			selected.assert_called_once_with("ITEM-1", self.STORE)

	def test_hook_path_respects_rows_then_selection(self):
		item = SimpleNamespace(name="ITEM-1")
		with patch.object(
			shopify_utils, "get_item_shopify_store_row", return_value=SimpleNamespace(enabled=1)
		):
			self.assertTrue(shopify_utils.is_item_eligible_for_store(item, self.STORE))
		with patch.object(
			shopify_utils, "get_item_shopify_store_row", return_value=SimpleNamespace(enabled=0)
		):
			self.assertFalse(shopify_utils.is_item_eligible_for_store(item, self.STORE))
		with (
			patch.object(shopify_utils, "get_item_shopify_store_row", return_value=None),
			patch.object(shopify_utils, "is_item_selected", return_value=True) as selected,
		):
			self.assertTrue(shopify_utils.is_item_eligible_for_store(item, self.STORE))
		selected.assert_called_once_with("ITEM-1", self.STORE)

	def test_price_hook_follows_the_same_rule_as_item_sync(self):
		price = SimpleNamespace(selling=1, item_code="ITEM-1", price_list="PL")
		stores = {"a": make_store(brands=["Acme"]), "b": make_store(brands=["Acme"])}

		def eligible(item_code, store):
			return store is stores["a"]

		with (
			patch.object(product.frappe, "flags", frappe._dict(in_test=False, in_import=False)),
			patch.object(product.frappe, "get_all", return_value=["a", "b"]),
			patch.object(product.frappe, "get_doc", side_effect=lambda dt, name: stores[name]),
			patch.object(product, "_is_item_eligible_for_store_sql", side_effect=eligible),
			patch.object(product.frappe, "enqueue") as enqueue,
		):
			product.sync_item_price_to_shopify(price)
		enqueue.assert_called_once()
		self.assertEqual(enqueue.call_args.kwargs["store_name"], "a")
		self.assertEqual(enqueue.call_args.kwargs["item_code"], "ITEM-1")


if __name__ == "__main__":
	unittest.main()

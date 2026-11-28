# Copyright (c) 2026, siva@enfono.com and contributors
# For license information, please see license.txt

"""
Unit tests for the per-run Brand / Item Group scope of Sync All Items and Remove Items from Shopify.

The scope narrows what the store's saved selection picks for one run only. These tests mock Frappe and the
database, so they need no site and never write to the database.
"""

import contextlib
import json
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe

from fateh_shopify_connector.fateh_shopify_connector import item_selection as sel
from fateh_shopify_connector.fateh_shopify_connector import product, removal

_MISSING = object()
_saved_flags = _MISSING
_translate_patch = patch.object(removal, "_", lambda message, *args, **kwargs: message)


def setUpModule():
	global _saved_flags
	_saved_flags = getattr(frappe.local, "flags", _MISSING)
	frappe.local.flags = frappe._dict(in_test=True)
	_translate_patch.start()


def tearDownModule():
	_translate_patch.stop()
	if _saved_flags is _MISSING:
		del frappe.local.flags
	else:
		frappe.local.flags = _saved_flags


class TestMakeRunScope(unittest.TestCase):
	def test_lists_are_cleaned_and_deduplicated(self):
		scope = sel.make_run_scope([" Acme ", "Acme", "", "Zed"], ["Pipes", None, "Pipes"], 1)
		self.assertEqual(
			scope, {"brands": ["Acme", "Zed"], "item_groups": ["Pipes"], "include_children": True}
		)

	def test_json_strings_from_the_browser_are_accepted(self):
		scope = sel.make_run_scope(json.dumps(["Acme"]), json.dumps(["Pipes", "Sheets"]), "0")
		self.assertEqual(scope["brands"], ["Acme"])
		self.assertEqual(scope["item_groups"], ["Pipes", "Sheets"])
		self.assertFalse(scope["include_children"])

	def test_a_comma_separated_string_and_a_single_name_work(self):
		self.assertEqual(sel.make_run_scope("Acme, Zed")["brands"], ["Acme", "Zed"])
		self.assertEqual(sel.make_run_scope("Acme")["brands"], ["Acme"])

	def test_table_rows_as_dicts_are_read(self):
		scope = sel.make_run_scope([{"brand": "Acme"}, {"brand": ""}], [{"item_group": "Pipes"}])
		self.assertEqual((scope["brands"], scope["item_groups"]), (["Acme"], ["Pipes"]))

	def test_nothing_given_is_no_scope(self):
		for value in (None, "", [], "[]"):
			self.assertFalse(sel.has_run_scope(sel.make_run_scope(value, value)))
		self.assertFalse(sel.has_run_scope(None))

	def test_describe_names_the_limits(self):
		lines = sel.describe_run_scope(sel.make_run_scope(["Acme"], ["Pipes"], 1))
		self.assertEqual(
			lines,
			[
				"This run only, Brand is one of: Acme",
				"This run only, Item Group is one of: Pipes (and their sub-groups)",
			],
		)
		self.assertEqual(
			sel.describe_run_scope(sel.make_run_scope(None, ["Pipes"], 0)),
			["This run only, Item Group is one of: Pipes"],
		)
		self.assertEqual(sel.describe_run_scope(None), [])


class TestFilterItemsByScope(unittest.TestCase):
	def test_no_scope_returns_the_codes_untouched_without_a_query(self):
		with patch.object(sel.frappe, "get_all") as get_all:
			self.assertEqual(sel.filter_items_by_scope(["B", "A"], None), ["B", "A"])
			self.assertEqual(sel.filter_items_by_scope(["B", "A"], sel.make_run_scope()), ["B", "A"])
		get_all.assert_not_called()

	def test_a_brand_limit_keeps_matching_items_in_order(self):
		with patch.object(sel.frappe, "get_all", return_value=["A", "C"]) as get_all:
			result = sel.filter_items_by_scope(["C", "B", "A"], sel.make_run_scope(["Acme"]))
		self.assertEqual(result, ["C", "A"])
		filters = get_all.call_args.kwargs["filters"]
		self.assertIn(["Item", "brand", "in", ["Acme"]], filters)
		self.assertIn(["Item", "name", "in", ["C", "B", "A"]], filters)

	def test_an_item_group_limit_uses_the_expanded_groups(self):
		with (
			patch.object(sel, "expand_item_groups", return_value=["Pipes", "Pipes - Round"]) as expand,
			patch.object(sel.frappe, "get_all", return_value=["A"]) as get_all,
		):
			result = sel.filter_items_by_scope(["A", "B"], sel.make_run_scope(None, ["Pipes"], 1))
		expand.assert_called_once_with(["Pipes"], True)
		self.assertEqual(result, ["A"])
		self.assertIn(
			["Item", "item_group", "in", ["Pipes", "Pipes - Round"]], get_all.call_args.kwargs["filters"]
		)

	def test_brand_and_group_must_both_match(self):
		with (
			patch.object(sel, "expand_item_groups", return_value=["Pipes"]),
			patch.object(sel.frappe, "get_all", return_value=["A"]) as get_all,
		):
			sel.filter_items_by_scope(["A", "B"], sel.make_run_scope(["Acme"], ["Pipes"], 0))
		filters = get_all.call_args.kwargs["filters"]
		self.assertIn(["Item", "brand", "in", ["Acme"]], filters)
		self.assertIn(["Item", "item_group", "in", ["Pipes"]], filters)

	def test_large_lists_are_queried_in_chunks(self):
		codes = [f"I{n:04d}" for n in range(2500)]
		with patch.object(sel.frappe, "get_all", return_value=[]) as get_all:
			sel.filter_items_by_scope(codes, sel.make_run_scope(["Acme"]))
		self.assertEqual(get_all.call_count, 3)

	def test_an_empty_code_list_is_not_queried(self):
		with patch.object(sel.frappe, "get_all") as get_all:
			self.assertEqual(sel.filter_items_by_scope([], sel.make_run_scope(["Acme"])), [])
		get_all.assert_not_called()


class TestPreviewWithScope(unittest.TestCase):
	def test_counts_and_criteria_reflect_the_run_scope(self):
		store = frappe._dict(
			name="s",
			shop_domain="s.myshopify.com",
			company="Co",
			item_filters=[],
			item_brands=[SimpleNamespace(brand="Acme")],
			item_groups=[],
			include_item_group_children=1,
			only_company_items=0,
			only_stock_items=0,
		)

		def get_all(doctype, filters=None, fields=None, pluck=None, **kw):
			if doctype == "Item Shopify Store":
				return []
			if doctype == "Item":
				return [SimpleNamespace(name=c, item_name=c) for c in filters["name"][1]]
			raise AssertionError(doctype)

		with (
			patch.object(sel.frappe, "has_permission", return_value=True),
			patch.object(sel.frappe, "get_doc", return_value=store),
			patch.object(sel, "collect_eligible_items", return_value=["A", "B", "C"]),
			patch.object(sel, "filter_items_by_scope", return_value=["A"]) as scoped,
			patch.object(sel.frappe, "get_all", side_effect=get_all),
			patch.object(sel.frappe, "db", MagicMock(count=MagicMock(return_value=0))),
		):
			result = sel.preview_eligible_items(
				"s", brands=["Zed"], item_groups=["Pipes"], include_item_group_children=0
			)

		self.assertEqual(scoped.call_args.args[0], ["A", "B", "C"])
		self.assertEqual(scoped.call_args.args[1]["brands"], ["Zed"])
		self.assertEqual(result["count"], 1)
		self.assertTrue(result["run_scope_active"])
		self.assertIn("This run only, Brand is one of: Zed", result["criteria"])
		self.assertIn("Brand is one of: Acme", result["criteria"])  # the saved selection is still shown


class TestSyncAllItemsWithScope(unittest.TestCase):
	def _run(self, run_scope):
		store = SimpleNamespace(name="s.myshopify.com", enabled=1, enable_item_sync=1)
		with (
			patch.object(product.frappe, "get_doc", return_value=store),
			patch.object(product, "_collect_eligible_items", return_value=["A", "B", "C"]),
			patch.object(
				product,
				"filter_items_by_scope",
				side_effect=lambda codes, scope: [c for c in codes if c != "B"] if scope else codes,
			) as scoped,
			patch.object(product.frappe, "publish_realtime"),
			patch.object(product.frappe, "enqueue") as enqueue,
			patch.object(product.frappe, "session", SimpleNamespace(user="u")),
			patch.object(product.frappe, "generate_hash", return_value="abc123"),
			patch.object(product, "get_logger"),
		):
			count = product.sync_items_to_store("s.myshopify.com", "u", run_scope)
		return count, enqueue, scoped

	def test_the_run_scope_limits_the_queued_items(self):
		count, enqueue, scoped = self._run({"brands": ["Acme"], "item_groups": [], "include_children": True})
		self.assertEqual(count, 2)
		self.assertEqual(enqueue.call_args.kwargs["item_codes"], ["A", "C"])
		self.assertEqual(scoped.call_args.args[0], ["A", "B", "C"])

	def test_without_a_run_scope_everything_eligible_is_queued(self):
		count, enqueue, _ = self._run(None)
		self.assertEqual(count, 3)
		self.assertEqual(enqueue.call_args.kwargs["item_codes"], ["A", "B", "C"])

	def test_a_scope_that_matches_nothing_queues_nothing(self):
		store = SimpleNamespace(name="s", enabled=1, enable_item_sync=1)
		with (
			patch.object(product.frappe, "get_doc", return_value=store),
			patch.object(product, "_collect_eligible_items", return_value=["A"]),
			patch.object(product, "filter_items_by_scope", return_value=[]),
			patch.object(product.frappe, "msgprint"),
			patch.object(product.frappe, "enqueue") as enqueue,
			patch.object(product, "get_logger"),
			patch.object(product, "_", lambda m, *a, **k: m),
		):
			self.assertEqual(product.sync_items_to_store("s", "u", {"brands": ["Nope"]}), 0)
		enqueue.assert_not_called()


class TestRemovalWithScope(unittest.TestCase):
	ROWS = (
		{"name": "r1", "parent": "A", "shopify_store": "s", "shopify_product_id": "1", "enabled": 1},
		{"name": "r2", "parent": "B", "shopify_store": "s", "shopify_product_id": "2", "enabled": 1},
		{"name": "r3", "parent": "C", "shopify_store": "s", "shopify_product_id": "3", "enabled": 0},
	)

	def test_the_run_scope_keeps_only_matching_linked_items(self):
		scope = sel.make_run_scope(["Acme"])
		with (
			patch.object(removal, "_get_linked_rows", return_value=[dict(r) for r in self.ROWS]),
			patch.object(removal, "filter_items_by_scope", return_value=["A", "C"]) as scoped,
		):
			rows = removal.get_removable_items("s", removal.SCOPE_ALL, scope)
		self.assertEqual([r["parent"] for r in rows], ["A", "C"])
		self.assertEqual(scoped.call_args.args, (["A", "B", "C"], scope))

	def test_the_scope_also_narrows_the_no_longer_eligible_list(self):
		with (
			patch.object(removal, "_get_linked_rows", return_value=[dict(r) for r in self.ROWS]),
			patch.object(removal.frappe, "get_doc", return_value=SimpleNamespace(name="s")),
			patch.object(removal, "_collect_eligible_items", return_value=["A"]),
			patch.object(removal.frappe, "get_all", return_value=[]),
			patch.object(removal, "filter_items_by_scope", return_value=["B"]) as scoped,
		):
			rows = removal.get_removable_items("s", removal.SCOPE_NOT_ELIGIBLE, sel.make_run_scope(["Acme"]))
		self.assertEqual([r["parent"] for r in rows], ["B"])
		self.assertEqual(scoped.call_args.args[0], ["B", "C"])  # only the not-eligible ones were offered

	def test_no_scope_changes_nothing(self):
		with patch.object(removal, "_get_linked_rows", return_value=[dict(r) for r in self.ROWS]):
			rows = removal.get_removable_items("s", removal.SCOPE_ALL)
		self.assertEqual([r["parent"] for r in rows], ["A", "B", "C"])

	def test_the_preview_and_the_queued_job_use_the_same_scope(self):
		store = SimpleNamespace(name="s.myshopify.com")
		with (
			patch.object(removal, "_check_permission"),
			patch.object(removal, "_get_enabled_store", return_value=store),
			patch.object(
				removal,
				"get_removable_items",
				return_value=[{"name": "r1", "parent": "A", "shopify_product_id": "1"}],
			) as getter,
			patch.object(removal.frappe, "session", SimpleNamespace(user="u")),
			patch.object(removal.frappe, "enqueue") as enqueue,
			patch.object(removal, "get_logger"),
		):
			preview = removal.preview_store_removal("s", removal.SCOPE_ALL, ["Acme"], ["Pipes"], 0)
			queued = removal.remove_items_from_store(
				"s.myshopify.com", "Archive", removal.SCOPE_ALL, None, ["Acme"], ["Pipes"], 0
			)
		self.assertEqual(preview["count"], 1)
		self.assertIn("This run only, Brand is one of: Acme", preview["limits"])
		self.assertEqual(queued, 1)
		scopes = [c.args[2] for c in getter.call_args_list]
		self.assertEqual(scopes[0], scopes[1])
		self.assertEqual(scopes[0], {"brands": ["Acme"], "item_groups": ["Pipes"], "include_children": False})
		enqueue.assert_called_once()


if __name__ == "__main__":
	unittest.main()

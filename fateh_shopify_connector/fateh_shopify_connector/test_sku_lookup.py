# Copyright (c) 2026, siva@enfono.com and contributors
# For license information, please see license.txt

"""
Unit tests for finding an existing Shopify product by SKU before item sync creates one.

The old lookup used REST ``Variant.find(sku=...)``, which Shopify ignores: it returned the store's first
variant for ANY SKU, so item sync adopted an unrelated product and overwrote it with the wrong item's data.
These tests mock Frappe and the Shopify GraphQL helper, so they need neither a site nor network access.
"""

import contextlib
import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fateh_shopify_connector.fateh_shopify_connector import product


def node(variant_id, sku, product_id):
	return {
		"id": f"gid://shopify/ProductVariant/{variant_id}",
		"sku": sku,
		"product": {"id": f"gid://shopify/Product/{product_id}"},
	}


def response(*nodes):
	return {"data": {"productVariants": {"nodes": list(nodes)}}}


class TestFindShopifyProductBySku(unittest.TestCase):
	def _find(self, sku, graphql_response):
		with patch.object(product, "execute_graphql", return_value=graphql_response) as gql:
			return product._find_shopify_product_by_sku(sku), gql

	def test_an_exact_match_returns_numeric_product_and_variant_ids(self):
		result, gql = self._find("ABC-1", response(node(11, "ABC-1", 99)))
		self.assertEqual(result, ("99", "11"))
		self.assertEqual(gql.call_args.args[1], {"query": 'sku:"ABC-1"'})

	def test_a_hit_with_a_different_sku_is_never_adopted(self):
		# the failure this fix exists for: the search (or the old REST call) returned some other variant
		result, _ = self._find("110301120006", response(node(11, "110301060001", 99)))
		self.assertIsNone(result)

	def test_a_partial_or_prefix_hit_is_not_adopted(self):
		result, _ = self._find("ABC", response(node(11, "ABC-1", 99), node(12, "ABC-2", 98)))
		self.assertIsNone(result)

	def test_the_exact_variant_is_picked_out_of_several_hits(self):
		result, _ = self._find("ABC", response(node(11, "ABC-1", 99), node(12, "ABC", 98)))
		self.assertEqual(result, ("98", "12"))

	def test_no_hits_means_no_product(self):
		self.assertIsNone(self._find("ABC", response())[0])
		self.assertIsNone(self._find("ABC", {"data": {"productVariants": None}})[0])
		self.assertIsNone(self._find("ABC", {})[0])

	def test_two_variants_with_the_same_sku_raise(self):
		with patch.object(
			product, "execute_graphql", return_value=response(node(11, "ABC", 99), node(12, "ABC", 98))
		):
			with self.assertRaisesRegex(ValueError, "2 Shopify variants have the SKU"):
				product._find_shopify_product_by_sku("ABC")

	def test_a_failed_lookup_raises_instead_of_looking_like_no_product(self):
		with patch.object(product, "execute_graphql", side_effect=RuntimeError("shopify down")):
			with self.assertRaisesRegex(RuntimeError, "shopify down"):
				product._find_shopify_product_by_sku("ABC")

	def test_a_blank_sku_does_not_query(self):
		with patch.object(product, "execute_graphql") as gql:
			self.assertIsNone(product._find_shopify_product_by_sku("  "))
			self.assertIsNone(product._find_shopify_product_by_sku(None))
		gql.assert_not_called()

	def test_quotes_and_backslashes_are_escaped_in_the_search(self):
		_, gql = self._find('A"B\\C', response())
		self.assertEqual(gql.call_args.args[1], {"query": 'sku:"A\\"B\\\\C"'})

	def test_whitespace_around_the_sku_is_ignored(self):
		result, _ = self._find("  ABC  ", response(node(11, "ABC", 99)))
		self.assertEqual(result, ("99", "11"))


class TestAdoptionGuard(unittest.TestCase):
	def test_adopting_a_product_owned_by_another_item_is_refused(self):
		with patch.object(
			product.frappe, "db", MagicMock(get_value=MagicMock(return_value="OTHER-ITEM"))
		) as db:
			with self.assertRaisesRegex(ValueError, "already linked to item OTHER-ITEM"):
				product._assert_product_not_linked_elsewhere("ITEM-1", "s.myshopify.com", "999")
		filters = db.get_value.call_args.args[1]
		self.assertEqual(filters["shopify_product_id"], "999")
		self.assertEqual(filters["parent"], ["!=", "ITEM-1"])

	def test_an_unowned_product_may_be_adopted(self):
		with patch.object(product.frappe, "db", MagicMock(get_value=MagicMock(return_value=None))):
			product._assert_product_not_linked_elsewhere("ITEM-1", "s.myshopify.com", "999")


class TestSyncDoesNotOverwriteWhenAdoptionIsRefused(unittest.TestCase):
	"""The end-to-end promise: no stored product ID + a bad lookup result => nothing is updated."""

	def _run(self, lookup, guard=None):
		item = SimpleNamespace(name="ITEM-1", is_stock_item=0, item_name="Thing")
		store = SimpleNamespace(
			name="s.myshopify.com",
			enabled=1,
			enable_item_sync=1,
			enable_image_sync=0,
			enable_inventory_sync=0,
			api_version="2024-10",
			shop_domain="s.myshopify.com",
		)
		made = SimpleNamespace(id=555, variants=[SimpleNamespace(inventory_item_id="9")])

		session_mod = types.ModuleType("shopify.session")
		session_cls = MagicMock(name="Session")
		session_cls.temp.return_value = contextlib.nullcontext()
		session_mod.Session = session_cls
		shopify_pkg = types.ModuleType("shopify")
		shopify_pkg.session = session_mod

		with (
			patch.dict(sys.modules, {"shopify": shopify_pkg, "shopify.session": session_mod}),
			patch.object(
				product.frappe, "get_doc", side_effect=lambda dt, name: item if dt == "Item" else store
			),
			patch.object(product.frappe, "db", MagicMock(get_value=MagicMock(return_value="token"))),
			patch.object(product.frappe, "get_traceback", return_value="tb"),
			patch.object(product, "get_logger"),
			patch.object(product, "_init_shopify_api_versions"),
			patch.object(product, "get_item_shopify_store_row", return_value=None),
			patch.object(product, "compute_sync_hash", return_value="new"),
			patch.object(product, "build_product_payload", return_value=({}, {}, [], None, None)),
			patch.object(product, "_find_shopify_product_by_sku", **lookup),
			patch.object(product, "_assert_product_not_linked_elsewhere", **(guard or {})) as assert_free,
			patch.object(product, "_create_shopify_product", return_value=made) as create,
			patch.object(product, "_update_shopify_product", return_value=made) as update,
			patch.object(product, "_update_item_shopify_store_row"),
			patch.object(product, "_ensure_inventory_tracking"),
			patch.object(product, "create_shopify_log") as log,
		):
			error = None
			try:
				product.sync_item_to_store("ITEM-1", "s.myshopify.com", force=True)
			except Exception as exc:  # the sync logs and re-raises
				error = exc
		return error, create, update, assert_free, log

	def test_no_match_creates_a_new_product(self):
		error, create, update, _, _ = self._run({"return_value": None})
		self.assertIsNone(error)
		create.assert_called_once()
		update.assert_not_called()

	def test_an_exact_match_is_updated_after_the_guard(self):
		error, create, update, assert_free, _ = self._run({"return_value": ("777", "888")})
		self.assertIsNone(error)
		assert_free.assert_called_once_with("ITEM-1", "s.myshopify.com", "777")
		update.assert_called_once()
		create.assert_not_called()

	def test_a_product_owned_by_another_item_is_not_overwritten(self):
		error, create, update, _, log = self._run(
			{"return_value": ("777", "888")}, guard={"side_effect": ValueError("already linked")}
		)
		self.assertIsInstance(error, ValueError)
		update.assert_not_called()
		create.assert_not_called()
		self.assertEqual(log.call_args.kwargs["status"], "Error")

	def test_a_failed_lookup_neither_updates_nor_creates(self):
		error, create, update, _, log = self._run({"side_effect": RuntimeError("shopify down")})
		self.assertIsInstance(error, RuntimeError)
		update.assert_not_called()
		create.assert_not_called()
		self.assertEqual(log.call_args.kwargs["status"], "Error")


if __name__ == "__main__":
	unittest.main()

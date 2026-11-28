# Copyright (c) 2026, siva@enfono.com and contributors
# For license information, please see license.txt

"""
Unit tests for switching on Shopify stock tracking when item sync creates or updates a product.

Shopify ignored ``inventory_management`` on the variant, so products came out untracked, which Shopify sells
as always in stock. Tracking is a flag on the inventory item. These tests mock Frappe and the Shopify SDK, so
they need neither a site nor network access.
"""

import contextlib
import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fateh_shopify_connector.fateh_shopify_connector import product


def _passthrough(fn, *args, **kwargs):
	return fn(*args, **kwargs)


@contextlib.contextmanager
def fake_inventory_item(inventory_item):
	"""Install a fake `shopify.resources.InventoryItem` whose `find` returns ``inventory_item``."""
	cls = MagicMock(name="InventoryItem")
	cls.find.return_value = inventory_item
	resources = types.ModuleType("shopify.resources")
	resources.InventoryItem = cls
	shopify_pkg = types.ModuleType("shopify")
	shopify_pkg.resources = resources
	with (
		patch.dict(sys.modules, {"shopify": shopify_pkg, "shopify.resources": resources}),
		patch.object(product, "_shopify_call_with_retry", _passthrough),
	):
		yield cls


def make_product(inventory_item_id="111"):
	variant = SimpleNamespace(inventory_item_id=inventory_item_id)
	return SimpleNamespace(id=999, variants=[variant])


STORE_NO_INV = SimpleNamespace(name="s.myshopify.com", enable_inventory_sync=0)
STORE_INV = SimpleNamespace(name="s.myshopify.com", enable_inventory_sync=1)
SERVICE_ITEM = SimpleNamespace(name="SVC-1", is_stock_item=0)
STOCK = SimpleNamespace(is_stock_item=1)
SERVICE = SimpleNamespace(is_stock_item=0)


class TestEnsureInventoryTracking(unittest.TestCase):
	def test_a_new_stock_product_gets_tracking_switched_on(self):
		inv = MagicMock(tracked=False)
		inv.save.return_value = True
		with fake_inventory_item(inv) as cls:
			result = product._ensure_inventory_tracking(
				STOCK, STORE_NO_INV, make_product("111"), created=True
			)
		cls.find.assert_called_once_with("111")
		self.assertIs(inv.tracked, True)
		inv.save.assert_called_once()
		self.assertTrue(result)

	def test_already_tracked_is_left_alone(self):
		inv = MagicMock(tracked=True)
		with fake_inventory_item(inv):
			result = product._ensure_inventory_tracking(STOCK, STORE_NO_INV, make_product(), created=True)
		inv.save.assert_not_called()
		self.assertFalse(result)

	def test_non_stock_items_are_never_tracked(self):
		with fake_inventory_item(MagicMock()) as cls:
			result = product._ensure_inventory_tracking(SERVICE, STORE_INV, make_product(), created=True)
		cls.find.assert_not_called()
		self.assertFalse(result)

	def test_existing_product_is_untouched_unless_the_store_runs_inventory_sync(self):
		inv = MagicMock(tracked=False)
		inv.save.return_value = True
		with fake_inventory_item(inv) as cls:
			self.assertFalse(
				product._ensure_inventory_tracking(STOCK, STORE_NO_INV, make_product(), created=False)
			)
		cls.find.assert_not_called()
		inv.save.assert_not_called()

		with fake_inventory_item(inv):
			self.assertTrue(
				product._ensure_inventory_tracking(STOCK, STORE_INV, make_product(), created=False)
			)
		self.assertIs(inv.tracked, True)

	def test_a_product_without_an_inventory_item_raises_with_a_way_out(self):
		with fake_inventory_item(MagicMock()):
			with self.assertRaisesRegex(ValueError, "Remove from Shopify"):
				product._ensure_inventory_tracking(
					STOCK, STORE_NO_INV, SimpleNamespace(id=1, variants=[]), created=True
				)
			with self.assertRaisesRegex(ValueError, "no inventory item"):
				product._ensure_inventory_tracking(
					STOCK, STORE_NO_INV, make_product(inventory_item_id=None), created=True
				)

	def test_a_rejected_save_raises_with_shopifys_message(self):
		inv = MagicMock(tracked=False)
		inv.save.return_value = False
		inv.errors.full_messages.return_value = ["Inventory item cannot be tracked"]
		with fake_inventory_item(inv):
			with self.assertRaisesRegex(ValueError, "cannot be tracked"):
				product._ensure_inventory_tracking(STOCK, STORE_NO_INV, make_product(), created=True)


class TestPushItemInventory(unittest.TestCase):
	"""With Inventory Sync on, item sync also sends the item's stock instead of leaving the product at 0."""

	ITEM = SimpleNamespace(name="ITEM-1", is_stock_item=1)

	def _push(self, item, store, **kwargs):
		with (
			patch.object(product, "sync_items_inventory", **kwargs) as push,
			patch.object(product, "create_shopify_log") as log,
			patch.object(product.frappe, "get_traceback", return_value="tb"),
		):
			return product._push_item_inventory(item, store), push, log

	def test_stock_is_pushed_for_a_stock_item_when_inventory_sync_is_on(self):
		result, push, log = self._push(self.ITEM, STORE_INV, return_value={"synced": 4, "errors": 0})
		self.assertTrue(result)
		push.assert_called_once_with("s.myshopify.com", ["ITEM-1"], source="item_sync")
		log.assert_not_called()

	def test_nothing_is_pushed_when_inventory_sync_is_off(self):
		result, push, _ = self._push(self.ITEM, STORE_NO_INV, return_value={"synced": 1, "errors": 0})
		self.assertFalse(result)
		push.assert_not_called()

	def test_non_stock_items_never_push_stock(self):
		result, push, _ = self._push(SERVICE_ITEM, STORE_INV, return_value={"synced": 1, "errors": 0})
		self.assertFalse(result)
		push.assert_not_called()

	def test_a_stock_failure_is_logged_and_does_not_raise(self):
		result, _, log = self._push(self.ITEM, STORE_INV, side_effect=RuntimeError("shopify down"))
		self.assertFalse(result)
		self.assertEqual(log.call_args.kwargs["status"], "Error")
		self.assertEqual(log.call_args.kwargs["method"], "sync_item_inventory")
		self.assertIn("could not be pushed", log.call_args.kwargs["message"])

	def test_reported_errors_are_logged_as_an_error_entry(self):
		result, _, log = self._push(self.ITEM, STORE_INV, return_value={"synced": 0, "errors": 2})
		self.assertFalse(result)
		self.assertEqual(log.call_args.kwargs["status"], "Error")
		self.assertIn("2 error(s)", log.call_args.kwargs["message"])

	def test_zero_synced_without_errors_is_not_reported_as_pushed(self):
		result, _, log = self._push(
			self.ITEM, STORE_INV, return_value={"synced": 0, "skipped": 1, "errors": 0}
		)
		self.assertFalse(result)
		log.assert_not_called()


class TestSyncItemToStoreCallsIt(unittest.TestCase):
	"""sync_item_to_store must report whether it created the product."""

	def _run(self, existing_product_id):
		item = SimpleNamespace(name="ITEM-1", is_stock_item=1, item_name="Thing")
		store = SimpleNamespace(
			name="s.myshopify.com",
			enabled=1,
			enable_item_sync=1,
			enable_image_sync=0,
			enable_inventory_sync=0,
			api_version="2024-10",
			shop_domain="s.myshopify.com",
		)
		store_row = (
			SimpleNamespace(
				shopify_product_id=existing_product_id, shopify_variant_id="v1", last_sync_hash="old"
			)
			if existing_product_id
			else None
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
			patch.object(product, "get_logger"),
			patch.object(product, "_init_shopify_api_versions"),
			patch.object(product, "get_item_shopify_store_row", return_value=store_row),
			patch.object(product, "compute_sync_hash", return_value="new"),
			patch.object(product, "build_product_payload", return_value=({}, {}, [], None, None)),
			patch.object(product, "_find_shopify_product_by_sku", return_value=None),
			patch.object(product, "_create_shopify_product", return_value=made) as create,
			patch.object(product, "_update_shopify_product", return_value=made) as update,
			patch.object(product, "_update_item_shopify_store_row"),
			patch.object(product, "create_shopify_log"),
			patch.object(product, "_ensure_inventory_tracking") as ensure,
			patch.object(product, "_push_item_inventory") as push,
		):
			product.sync_item_to_store("ITEM-1", "s.myshopify.com", force=True)
		return create, update, ensure, push, item, store, made

	def test_a_new_product_is_reported_as_created(self):
		create, update, ensure, push, item, store, made = self._run(existing_product_id=None)
		create.assert_called_once()
		update.assert_not_called()
		ensure.assert_called_once_with(item, store, made, created=True)
		push.assert_called_once_with(item, store)

	def test_an_existing_product_is_reported_as_not_created(self):
		create, update, ensure, push, item, store, made = self._run(existing_product_id="777")
		update.assert_called_once()
		create.assert_not_called()
		ensure.assert_called_once_with(item, store, made, created=False)
		push.assert_called_once_with(item, store)


if __name__ == "__main__":
	unittest.main()

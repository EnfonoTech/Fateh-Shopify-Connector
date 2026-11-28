# Copyright (c) 2026, siva@enfono.com and contributors
# For license information, please see license.txt

"""
Permission tests.

Roles and fields (read from the DocType JSON): the Shopify Store holds the Shopify API credentials, so only
administrators may read it, other roles that link to it get ``select`` only, and the secret fields sit at
permlevel 1. Server side: every whitelisted method must check a permission, because Frappe only requires
READ on a document to call a whitelisted document method. These tests need no site.
"""

import ast
import json
import os
import unittest
from typing import ClassVar
from unittest.mock import MagicMock, patch

import frappe

from fateh_shopify_connector.fateh_shopify_connector import inventory, oauth, product
from fateh_shopify_connector.fateh_shopify_connector.doctype.shopify_store.shopify_store import ShopifyStore

HERE = os.path.dirname(__file__)
ADMINS = {"System Manager", "Sales Manager"}
LINKING_ROLES = {
	"Sales User",
	"Accounts Manager",
	"Accounts User",
	"Stock User",
	"Stock Manager",
	"Item Manager",
}

_MISSING = object()
_saved_flags = _MISSING


def setUpModule():
	# @frappe.whitelist() type-checks arguments and reads frappe.local.flags (set once a site is initialised)
	global _saved_flags
	_saved_flags = getattr(frappe.local, "flags", _MISSING)
	frappe.local.flags = frappe._dict(in_test=True)


def tearDownModule():
	if _saved_flags is _MISSING:
		del frappe.local.flags
	else:
		frappe.local.flags = _saved_flags


def load(*parts):
	with open(os.path.join(HERE, *parts), encoding="utf-8") as fh:
		return json.load(fh)


STORE = load("doctype", "shopify_store", "shopify_store.json")
LOG = load("doctype", "fateh_shopify_log", "fateh_shopify_log.json")
ITEM_ROW = load("doctype", "item_shopify_store", "item_shopify_store.json")
WORKSPACE = load("workspace", "fateh_shopify_connector", "fateh_shopify_connector.json")


def perms_at(doc, level):
	return [p for p in doc["permissions"] if p.get("permlevel", 0) == level]


class TestShopifyStoreRoles(unittest.TestCase):
	def test_only_administrators_can_read_the_store(self):
		readers = {p["role"] for p in perms_at(STORE, 0) if p.get("read")}
		self.assertEqual(readers, ADMINS)

	def test_only_administrators_can_change_the_store(self):
		for ptype in ("write", "create", "delete", "import"):
			holders = {p["role"] for p in perms_at(STORE, 0) if p.get(ptype)}
			self.assertTrue(holders <= ADMINS, f"{ptype}: {holders}")

	def test_roles_that_link_to_the_store_get_select_only(self):
		by_role = {p["role"]: p for p in perms_at(STORE, 0)}
		for role in LINKING_ROLES:
			self.assertIn(role, by_role, role)
			self.assertTrue(by_role[role].get("select"), role)
			for ptype in ("read", "write", "create", "delete", "export", "report", "print", "email", "share"):
				self.assertFalse(by_role[role].get(ptype), f"{role} must not have {ptype}")

	def test_the_item_roles_can_link_to_the_store(self):
		# Stock User / Stock Manager / Item Manager edit Items, whose Shopify Stores table links to the store
		by_role = {p["role"]: p for p in perms_at(STORE, 0)}
		for role in ("Stock User", "Stock Manager", "Item Manager"):
			self.assertTrue(by_role[role].get("select"))

	def test_secrets_are_at_permlevel_one_and_only_system_manager_has_that_level(self):
		fields = {f["fieldname"]: f for f in STORE["fields"]}
		for name in ("access_token", "client_secret", "shared_secret"):
			self.assertEqual(fields[name].get("permlevel"), 1, name)
		level_one = perms_at(STORE, 1)
		self.assertEqual(
			[(p["role"], p.get("read"), p.get("write")) for p in level_one], [("System Manager", 1, 1)]
		)

	def test_non_secret_fields_stay_at_level_zero(self):
		fields = {f["fieldname"]: f for f in STORE["fields"]}
		for name in (
			"shop_domain",
			"client_id",
			"company",
			"enable_item_sync",
			"item_brands",
			"warehouse_mapping",
		):
			self.assertFalse(fields[name].get("permlevel"), name)


class TestOtherDocuments(unittest.TestCase):
	def test_the_log_is_not_opened_to_more_roles(self):
		self.assertEqual(
			{p["role"] for p in LOG["permissions"]}, {"System Manager", "Sales Manager", "Sales User"}
		)
		writers = {p["role"] for p in LOG["permissions"] if p.get("write") or p.get("delete")}
		self.assertEqual(writers, {"System Manager"})

	def test_system_managed_hashes_are_read_only_on_the_item_row(self):
		fields = {f["fieldname"]: f for f in ITEM_ROW["fields"]}
		for name in ("last_sync_hash", "last_image_hash", "last_sync_at", "shopify_inventory_item_id"):
			self.assertEqual(fields[name].get("read_only"), 1, name)

	def test_the_workspace_is_limited_to_the_roles_that_can_open_the_store(self):
		self.assertEqual({r["role"] for r in WORKSPACE["roles"]}, ADMINS)


class TestServerChecks(unittest.TestCase):
	def _deny(self, module):
		return patch.object(module.frappe, "has_permission", side_effect=frappe.PermissionError("no"))

	def test_item_sync_button_needs_item_read_and_store_write(self):
		calls = []

		def allow(doctype, ptype="read", doc=None, **kwargs):
			calls.append((doctype, ptype))
			return True

		with (
			patch.object(product.frappe, "has_permission", side_effect=allow),
			patch.object(product.frappe, "get_all", return_value=[]),
			patch.object(product.frappe, "throw", side_effect=RuntimeError("stop")),
			patch.object(product, "_", lambda m, *a, **k: m),
		):
			with self.assertRaises(RuntimeError):
				product.manual_sync_item_to_shopify("ITEM-1")
		self.assertEqual(calls[:2], [("Item", "read"), ("Shopify Store", "write")])

	def test_item_sync_button_pushes_nothing_without_permission(self):
		with self._deny(product), patch.object(product.frappe, "enqueue") as enqueue:
			with self.assertRaises(frappe.PermissionError):
				product.manual_sync_item_to_shopify("ITEM-1")
		enqueue.assert_not_called()

	def test_item_stock_button_is_refused_without_permission(self):
		with self._deny(inventory), patch.object(inventory, "sync_items_inventory") as push:
			with self.assertRaises(frappe.PermissionError):
				inventory.manual_sync_item_inventory("ITEM-1")
		push.assert_not_called()

	def test_oauth_start_needs_write_on_that_store(self):
		with self._deny(oauth), patch.object(oauth.frappe, "get_doc") as get_doc:
			with self.assertRaises(frappe.PermissionError):
				oauth.authorize("s.myshopify.com")
		get_doc.assert_not_called()

	def test_every_store_action_method_checks_write_before_doing_anything(self):
		names = [
			"test_connection",
			"fetch_shopify_locations",
			"fetch_products_and_map_by_sku",
			"sync_all_items",
			"sync_inventory",
			"fetch_shopify_collections",
			"fetch_and_sync_orders",
			"register_webhooks",
			"fetch_webhooks",
		]
		for name in names:
			doc = MagicMock()
			doc.check_permission.side_effect = frappe.PermissionError("no")
			with self.assertRaises(frappe.PermissionError, msg=name):
				getattr(ShopifyStore, name)(doc)
			doc.check_permission.assert_called_once_with("write")
			# nothing else on the document was touched before the check
			self.assertEqual([c[0] for c in doc.mock_calls], ["check_permission"], name)


# ---------------------------------------------------------------------------
# Structure: a new whitelisted method cannot slip in without a permission check
# ---------------------------------------------------------------------------

PERMISSION_CALLS = ("has_permission", "check_permission", "_check_permission", "only_for")
# endpoints that are intentionally not behind a user permission:
#   connection.store_request_data  webhook from Shopify, authenticated by HMAC signature
#   oauth.callback                 redirect back from Shopify, authenticated by the signed state token
#   oauth.get_callback_url         returns this site's own public callback URL
ALLOWED_WITHOUT_CHECK = {"store_request_data", "callback", "get_callback_url"}


def whitelisted_functions(path):
	with open(os.path.join(HERE, path), encoding="utf-8") as fh:
		tree = ast.parse(fh.read())
	for node in ast.walk(tree):
		if not isinstance(node, ast.FunctionDef):
			continue
		for dec in node.decorator_list:
			target = dec.func if isinstance(dec, ast.Call) else dec
			if isinstance(target, ast.Attribute) and target.attr == "whitelist":
				yield node, ast.unparse(node)


class TestEveryWhitelistedMethodIsGuarded(unittest.TestCase):
	FILES: ClassVar[list[str]] = [
		"product.py",
		"inventory.py",
		"oauth.py",
		"removal.py",
		"item_selection.py",
		"connection.py",
		"doctype/shopify_store/shopify_store.py",
	]

	def test_each_whitelisted_function_checks_a_permission(self):
		unguarded = []
		for path in self.FILES:
			for node, source in whitelisted_functions(path):
				if node.name in ALLOWED_WITHOUT_CHECK:
					continue
				if not any(call in source for call in PERMISSION_CALLS):
					unguarded.append(f"{path}:{node.name}")
		self.assertEqual(unguarded, [])

	def test_store_methods_require_write_not_just_read(self):
		for node, source in whitelisted_functions("doctype/shopify_store/shopify_store.py"):
			self.assertIn(
				"self.check_permission('write')", source, node.name
			)  # ast.unparse uses single quotes

	def test_nothing_private_is_exposed_as_an_endpoint(self):
		exposed = [
			node.name
			for path in self.FILES
			for node, _ in whitelisted_functions(path)
			if node.name.startswith("_")
		]
		self.assertEqual(exposed, [])


if __name__ == "__main__":
	unittest.main()

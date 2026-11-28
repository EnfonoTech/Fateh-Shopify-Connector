# Copyright (c) 2026, siva@enfono.com and contributors
# For license information, please see license.txt

"""
Unit tests for removing products from Shopify (archive / delete).

These tests mock Frappe, the database and the Shopify SDK, so they need neither a site nor network
access and never write to the database.
"""

import contextlib
import sys
import types
import unittest
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import MagicMock, patch

import frappe

from fateh_shopify_connector.fateh_shopify_connector import product, removal

_MISSING = object()
_saved_flags = _MISSING
_translate_patch = patch.object(removal, "_", lambda message, *args, **kwargs: message)


def setUpModule():
	# @frappe.whitelist() type-checks arguments and reads frappe.local.flags, which only exists once a
	# site is initialised. Provide it so the whitelisted functions can be called without a site.
	# `_()` needs the translation cache (redis), so use an identity function instead.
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


class Thrown(Exception):
	"""Stand-in for frappe.throw so tests can assert that validation fired."""


def _throw(message, *args, **kwargs):
	raise Thrown(message)


def _passthrough(fn, *args, **kwargs):
	return fn(*args, **kwargs)


class ResourceNotFound(Exception):
	pass


@contextlib.contextmanager
def fake_shopify(product=None, find_raises=None):
	"""Install fake `shopify` / `pyactiveresource` modules exposing Product.find."""
	product_cls = MagicMock(name="Product")
	if find_raises:
		product_cls.find.side_effect = find_raises
	else:
		product_cls.find.return_value = product

	resources = types.ModuleType("shopify.resources")
	resources.Product = product_cls
	shopify_pkg = types.ModuleType("shopify")
	shopify_pkg.resources = resources
	connection = types.ModuleType("pyactiveresource.connection")
	connection.ResourceNotFound = ResourceNotFound
	pyar = types.ModuleType("pyactiveresource")
	pyar.connection = connection

	modules = {
		"shopify": shopify_pkg,
		"shopify.resources": resources,
		"pyactiveresource": pyar,
		"pyactiveresource.connection": connection,
	}
	with patch.dict(sys.modules, modules), patch.object(removal, "_shopify_call_with_retry", _passthrough):
		yield product_cls


@contextlib.contextmanager
def fake_session():
	"""Install a fake `shopify.session.Session.temp` context manager."""
	session_mod = types.ModuleType("shopify.session")
	session_cls = MagicMock(name="Session")
	session_cls.temp.return_value = contextlib.nullcontext()
	session_mod.Session = session_cls
	shopify_pkg = types.ModuleType("shopify")
	shopify_pkg.session = session_mod
	with patch.dict(sys.modules, {"shopify": shopify_pkg, "shopify.session": session_mod}):
		yield session_cls


class TestValidation(unittest.TestCase):
	def test_mode_and_scope_are_checked(self):
		with patch.object(removal.frappe, "throw", _throw):
			with self.assertRaises(Thrown):
				removal._check_mode("Purge")
			with self.assertRaises(Thrown):
				removal._check_scope("Everything")
			removal._check_mode(removal.MODE_ARCHIVE)
			removal._check_mode(removal.MODE_DELETE)
			removal._check_scope(removal.SCOPE_ALL)
			removal._check_scope(removal.SCOPE_NOT_ELIGIBLE)

	def test_delete_requires_system_manager(self):
		with (
			patch.object(removal.frappe, "has_permission", return_value=True),
			patch.object(removal.frappe, "only_for") as only_for,
		):
			removal._check_permission("s.myshopify.com", removal.MODE_ARCHIVE)
			only_for.assert_not_called()
			removal._check_permission("s.myshopify.com", removal.MODE_DELETE)
			only_for.assert_called_once_with("System Manager")

	def test_no_write_permission_is_refused(self):
		with (
			patch.object(removal.frappe, "has_permission", return_value=False),
			patch.object(removal.frappe, "throw", _throw),
		):
			with self.assertRaises(Thrown):
				removal._check_permission("s.myshopify.com", removal.MODE_ARCHIVE)


class TestRemoveProduct(unittest.TestCase):
	def test_delete_destroys_the_product(self):
		product = MagicMock(status="active")
		with fake_shopify(product) as product_cls:
			outcome = removal._remove_product("111", removal.MODE_DELETE)
		product_cls.find.assert_called_once_with("111")
		product.destroy.assert_called_once()
		self.assertEqual(outcome, removal.OUTCOME_REMOVED)

	def test_archive_sets_status_and_saves(self):
		product = MagicMock(status="active")
		product.save.return_value = True
		with fake_shopify(product):
			outcome = removal._remove_product("111", removal.MODE_ARCHIVE)
		self.assertEqual(product.status, "archived")
		product.save.assert_called_once()
		product.destroy.assert_not_called()
		self.assertEqual(outcome, removal.OUTCOME_REMOVED)

	def test_archive_skips_an_already_archived_product(self):
		product = MagicMock(status="archived")
		with fake_shopify(product):
			outcome = removal._remove_product("111", removal.MODE_ARCHIVE)
		product.save.assert_not_called()
		self.assertEqual(outcome, removal.OUTCOME_ALREADY_ARCHIVED)

	def test_missing_product_is_reported_not_raised(self):
		with fake_shopify(find_raises=ResourceNotFound("404")):
			self.assertEqual(removal._remove_product("111", removal.MODE_ARCHIVE), removal.OUTCOME_NOT_FOUND)
		with fake_shopify(find_raises=ResourceNotFound("404")):
			self.assertEqual(removal._remove_product("111", removal.MODE_DELETE), removal.OUTCOME_NOT_FOUND)

	def test_rejected_archive_raises_with_shopify_message(self):
		product = MagicMock(status="active")
		product.save.return_value = False
		product.errors.full_messages.return_value = ["Title can't be blank"]
		with fake_shopify(product):
			with self.assertRaisesRegex(ValueError, "Title can't be blank"):
				removal._remove_product("111", removal.MODE_ARCHIVE)


class TestMarkRowRemoved(unittest.TestCase):
	def _values(self, mode, outcome):
		db = MagicMock()
		with patch.object(removal.frappe, "db", db):
			removal._mark_row_removed("ROW-1", mode, outcome)
		args, kwargs = db.set_value.call_args
		self.assertEqual(args[:2], ("Item Shopify Store", "ROW-1"))
		self.assertIs(kwargs["update_modified"], False)
		return args[2]

	def test_archive_only_disables_the_row(self):
		self.assertEqual(self._values(removal.MODE_ARCHIVE, removal.OUTCOME_REMOVED), {"enabled": 0})
		self.assertEqual(self._values(removal.MODE_ARCHIVE, removal.OUTCOME_ALREADY_ARCHIVED), {"enabled": 0})

	def test_delete_clears_the_stored_link(self):
		values = self._values(removal.MODE_DELETE, removal.OUTCOME_REMOVED)
		self.assertEqual(values["enabled"], 0)
		self.assertEqual(values["shopify_product_id"], "")
		self.assertEqual(values["shopify_variant_id"], "")
		self.assertEqual(values["shopify_inventory_item_id"], "")
		self.assertEqual(values["last_sync_hash"], "")
		self.assertIsNone(values["last_sync_at"])

	def test_a_product_already_gone_clears_the_link_even_on_archive(self):
		values = self._values(removal.MODE_ARCHIVE, removal.OUTCOME_NOT_FOUND)
		self.assertEqual(values["shopify_product_id"], "")


class TestGetRemovableItems(unittest.TestCase):
	ROWS: ClassVar[list[dict]] = [
		{"name": "r1", "parent": "A", "shopify_store": "s", "shopify_product_id": "1", "enabled": 1},
		{"name": "r2", "parent": "B", "shopify_store": "s", "shopify_product_id": "2", "enabled": 1},
		{"name": "r3", "parent": "C", "shopify_store": "s", "shopify_product_id": "3", "enabled": 0},
	]

	def test_all_linked_items_returns_every_row(self):
		with patch.object(removal, "_get_linked_rows", return_value=list(self.ROWS)):
			rows = removal.get_removable_items("s", removal.SCOPE_ALL)
		self.assertEqual([r["parent"] for r in rows], ["A", "B", "C"])

	def test_not_eligible_keeps_items_outside_the_eligible_set(self):
		with (
			patch.object(removal, "_get_linked_rows", return_value=list(self.ROWS)),
			patch.object(removal.frappe, "get_doc", return_value=SimpleNamespace(name="s")),
			patch.object(removal, "_collect_eligible_items", return_value=["A", "B"]),
			patch.object(removal.frappe, "get_all", return_value=[]),
		):
			rows = removal.get_removable_items("s", removal.SCOPE_NOT_ELIGIBLE)
		self.assertEqual([r["parent"] for r in rows], ["C"])

	def test_not_eligible_also_includes_disabled_items_with_an_enabled_row(self):
		with (
			patch.object(removal, "_get_linked_rows", return_value=list(self.ROWS)),
			patch.object(removal.frappe, "get_doc", return_value=SimpleNamespace(name="s")),
			patch.object(removal, "_collect_eligible_items", return_value=["A", "B"]),
			patch.object(removal.frappe, "get_all", return_value=["A"]),
		):
			rows = removal.get_removable_items("s", removal.SCOPE_NOT_ELIGIBLE)
		self.assertEqual([r["parent"] for r in rows], ["A", "C"])

	def test_chunking(self):
		self.assertEqual(list(removal._chunked(list(range(5)), 2)), [[0, 1], [2, 3], [4]])
		self.assertEqual(list(removal._chunked([], 2)), [])


class TestCollectEligibleItems(unittest.TestCase):
	"""Sync All Items must honour a disabled Item Shopify Store row, like the per-item check does."""

	def _collect(self, filters, explicit_enabled, explicit_disabled, filter_matches):
		store = SimpleNamespace(name="s", item_filters=filters)

		def get_all(doctype, filters=None, pluck=None, **kwargs):
			if doctype == "Item Shopify Store":
				return list(explicit_enabled if filters["enabled"] == 1 else explicit_disabled)
			if doctype == "Item":
				return list(filter_matches)
			raise AssertionError(f"unexpected get_all({doctype})")

		with patch.object(product.frappe, "get_all", side_effect=get_all):
			return sorted(product._collect_eligible_items(store))

	FILTER = (SimpleNamespace(erpnext_field="item_group", filter_type="Field Equals", field_value="X"),)

	def test_a_disabled_row_beats_a_matching_filter(self):
		result = self._collect(self.FILTER, ["A"], ["B"], ["B", "C"])
		self.assertEqual(result, ["A", "C"])

	def test_enabled_rows_are_kept_even_when_no_filter_matches_them(self):
		self.assertEqual(self._collect(self.FILTER, ["A"], [], []), ["A"])

	def test_without_filters_only_enabled_rows_count(self):
		self.assertEqual(self._collect((), ["A"], ["B"], ["B", "C"]), ["A"])


class TestRemoveOne(unittest.TestCase):
	ROW: ClassVar[dict] = {"name": "ROW-1", "parent": "ITEM-1", "shopify_product_id": "111"}
	STORE = SimpleNamespace(name="s.myshopify.com")

	def test_success_marks_row_and_logs(self):
		with (
			patch.object(removal, "_remove_product", return_value=removal.OUTCOME_REMOVED),
			patch.object(removal, "_mark_row_removed") as mark,
			patch.object(removal, "create_shopify_log") as log,
			patch.object(removal, "get_logger"),
		):
			result = removal._remove_one(self.ROW, self.STORE, removal.MODE_ARCHIVE)
		mark.assert_called_once_with("ROW-1", removal.MODE_ARCHIVE, removal.OUTCOME_REMOVED)
		self.assertEqual(result["status"], "Success")
		self.assertEqual(log.call_args.kwargs["status"], "Success")
		self.assertEqual(log.call_args.kwargs["reference_name"], "ITEM-1")

	def test_failure_leaves_the_row_alone_and_returns_error(self):
		with (
			patch.object(removal, "_remove_product", side_effect=ValueError("boom")),
			patch.object(removal, "_mark_row_removed") as mark,
			patch.object(removal, "create_shopify_log") as log,
			patch.object(removal, "get_logger"),
			patch.object(removal.frappe, "get_traceback", return_value="tb"),
		):
			result = removal._remove_one(self.ROW, self.STORE, removal.MODE_DELETE)
		mark.assert_not_called()
		self.assertEqual(result["status"], "Error")
		self.assertIn("boom", result["message"])
		self.assertEqual(log.call_args.kwargs["status"], "Error")

	def test_commit_only_when_asked(self):
		db = MagicMock()
		with (
			patch.object(removal, "_remove_product", return_value=removal.OUTCOME_REMOVED),
			patch.object(removal, "_mark_row_removed"),
			patch.object(removal, "create_shopify_log"),
			patch.object(removal, "get_logger"),
			patch.object(removal.frappe, "db", db),
		):
			removal._remove_one(self.ROW, self.STORE, removal.MODE_ARCHIVE)
			db.commit.assert_not_called()
			removal._remove_one(self.ROW, self.STORE, removal.MODE_ARCHIVE, commit=True)
			db.commit.assert_called_once()


class TestRemoveItemsFromStore(unittest.TestCase):
	STORE = SimpleNamespace(name="s.myshopify.com")
	ROWS: ClassVar[list[dict]] = [{"name": "r1", "parent": "A", "shopify_product_id": "1"}]

	def _call(self, **kwargs):
		with (
			patch.object(removal, "_check_permission"),
			patch.object(removal, "_get_enabled_store", return_value=self.STORE),
			patch.object(removal, "get_removable_items", return_value=list(self.ROWS)),
			patch.object(removal.frappe, "throw", _throw),
			patch.object(removal.frappe, "session", SimpleNamespace(user="tester")),
			patch.object(removal.frappe, "enqueue") as enqueue,
			patch.object(removal, "get_logger"),
		):
			try:
				return removal.remove_items_from_store("s.myshopify.com", **kwargs), enqueue
			except Thrown as exc:
				return exc, enqueue

	def test_archive_queues_the_job(self):
		count, enqueue = self._call(mode="Archive", scope=removal.SCOPE_ALL)
		self.assertEqual(count, 1)
		kwargs = enqueue.call_args.kwargs
		self.assertEqual(kwargs["mode"], "Archive")
		self.assertEqual(kwargs["rows"], self.ROWS)
		self.assertEqual(kwargs["initiating_user"], "tester")
		self.assertEqual(kwargs["queue"], "long")

	def test_delete_needs_the_store_name_typed_back(self):
		result, enqueue = self._call(mode="Delete", scope=removal.SCOPE_ALL, confirm_text="nope")
		self.assertIsInstance(result, Thrown)
		enqueue.assert_not_called()

		result, enqueue = self._call(mode="Delete", scope=removal.SCOPE_ALL, confirm_text=None)
		self.assertIsInstance(result, Thrown)
		enqueue.assert_not_called()

		count, enqueue = self._call(mode="Delete", scope=removal.SCOPE_ALL, confirm_text=" s.myshopify.com ")
		self.assertEqual(count, 1)
		enqueue.assert_called_once()

	def test_nothing_to_remove_queues_nothing(self):
		with (
			patch.object(removal, "_check_permission"),
			patch.object(removal, "_get_enabled_store", return_value=self.STORE),
			patch.object(removal, "get_removable_items", return_value=[]),
			patch.object(removal.frappe, "msgprint"),
			patch.object(removal.frappe, "enqueue") as enqueue,
		):
			count = removal.remove_items_from_store("s.myshopify.com")
		self.assertEqual(count, 0)
		enqueue.assert_not_called()

	def test_invalid_mode_is_refused_before_anything_runs(self):
		with (
			patch.object(removal.frappe, "throw", _throw),
			patch.object(removal, "_check_permission") as perm,
		):
			with self.assertRaises(Thrown):
				removal.remove_items_from_store("s.myshopify.com", mode="Purge")
		perm.assert_not_called()


class TestManualRemoveItem(unittest.TestCase):
	def test_no_linked_rows_returns_empty(self):
		with (
			patch.object(removal.frappe, "has_permission", return_value=True),
			patch.object(removal, "_get_linked_rows", return_value=[]),
		):
			self.assertEqual(removal.manual_remove_item_from_shopify("ITEM-1"), [])

	def test_removes_in_every_linked_store(self):
		rows = [
			{"name": "r1", "parent": "ITEM-1", "shopify_store": "a", "shopify_product_id": "1"},
			{"name": "r2", "parent": "ITEM-1", "shopify_store": "b", "shopify_product_id": "2"},
		]
		stores = {"a": SimpleNamespace(name="a"), "b": SimpleNamespace(name="b")}
		with (
			patch.object(removal.frappe, "has_permission", return_value=True),
			patch.object(removal, "_get_linked_rows", return_value=rows),
			patch.object(removal, "_check_permission") as perm,
			patch.object(removal, "_get_enabled_store", side_effect=lambda n: stores[n]),
			patch.object(removal, "_session_args", return_value=("d", "v", "t")),
			patch.object(removal, "_init_shopify_api_versions"),
			patch.object(
				removal,
				"_remove_one",
				side_effect=lambda row, store, mode, commit=False: {
					"store": store.name,
					"item_code": row["parent"],
					"status": "Success",
					"message": "ok",
				},
			) as remove_one,
			fake_session(),
		):
			results = removal.manual_remove_item_from_shopify("ITEM-1", mode="Delete")
		self.assertEqual([r["store"] for r in results], ["a", "b"])
		self.assertEqual(remove_one.call_count, 2)
		self.assertEqual([c.args for c in perm.call_args_list], [("a", "Delete"), ("b", "Delete")])


class TestOrchestrator(unittest.TestCase):
	def test_reports_progress_and_a_warning_summary_when_some_fail(self):
		rows = [
			{"name": "r1", "parent": "A", "shopify_product_id": "1"},
			{"name": "r2", "parent": "B", "shopify_product_id": "2"},
		]
		outcomes = iter(
			[
				{"store": "s", "item_code": "A", "status": "Success", "message": "ok"},
				{"store": "s", "item_code": "B", "status": "Error", "message": "boom"},
			]
		)
		with (
			patch.object(removal.frappe, "get_doc", return_value=SimpleNamespace(name="s")),
			patch.object(removal.frappe, "publish_realtime") as publish,
			patch.object(removal.frappe, "db", MagicMock()),
			patch.object(removal, "_init_shopify_api_versions"),
			patch.object(removal, "_session_args", return_value=("d", "v", "t")),
			patch.object(removal, "_remove_one", side_effect=lambda *a, **k: next(outcomes)) as remove_one,
			patch.object(removal, "create_shopify_log") as log,
			patch.object(removal, "get_logger"),
			fake_session(),
		):
			removal._remove_items_orchestrator("s", "Archive", rows, initiating_user="tester")

		self.assertEqual(remove_one.call_count, 2)
		self.assertTrue(all(c.kwargs["commit"] for c in remove_one.call_args_list))

		events = [c.args[1] for c in publish.call_args_list]
		self.assertEqual(events[-1]["status"], "done")
		self.assertEqual((events[-1]["total"], events[-1]["done"], events[-1]["errors"]), (2, 2, 1))
		self.assertTrue(all(c.args[0] == removal.PROGRESS_EVENT for c in publish.call_args_list))
		self.assertTrue(all(c.kwargs["user"] == "tester" for c in publish.call_args_list))

		self.assertEqual(log.call_args.kwargs["status"], "Warning")
		self.assertIn("Removed: 1", log.call_args.kwargs["message"])


if __name__ == "__main__":
	unittest.main()

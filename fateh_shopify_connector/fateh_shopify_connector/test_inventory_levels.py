# Copyright (c) 2026, siva@enfono.com and contributors
# For license information, please see license.txt

"""
Unit tests for stocking an item at a Shopify location before sending it stock.

Shopify rejects a quantity for a location the inventory item is not stocked at
(``ITEM_NOT_STOCKED_AT_LOCATION``). A new product is stocked at one location only, so pushing stock to the
other mapped locations used to fail. Now: nothing to send (0) is skipped without an error, and stock to send
first stocks the item at that location and then sends it.

These tests mock the GraphQL transport, so they need neither a site nor network access.
"""

import unittest
from unittest.mock import MagicMock, patch

from fateh_shopify_connector.fateh_shopify_connector import inventory_graphql as g


def q(item_code, location_id, qty, inventory_item_id="111"):
	return {
		"item_code": item_code,
		"inventory_item_id": inventory_item_id,
		"location_id": location_id,
		"qty": qty,
	}


def set_response(*errors):
	"""An inventorySetQuantities response; each error is (quantity_index, code, message)."""
	return {
		"data": {
			"inventorySetQuantities": {
				"userErrors": [
					{"field": ["input", "quantities", str(idx), "quantity"], "code": code, "message": message}
					for idx, code, message in errors
				]
			}
		},
		"extensions": {},
	}


NOT_STOCKED = g.NOT_STOCKED_CODE
NOT_STOCKED_MSG = "The specified inventory item is not stocked at the location."


def activate_response(*messages):
	return {
		"data": {
			"inventoryActivate": {
				"inventoryLevel": {"id": "x"},
				"userErrors": [{"message": m} for m in messages],
			}
		}
	}


def run(quantities, responses, **kwargs):
	with patch.object(g, "execute_graphql", side_effect=responses) as gql:
		result = g.set_inventory_batch(
			quantities, "s.myshopify.com", "2026-11-28T00:00:00", {}, None, **kwargs
		)
	return result, gql


class TestActivateInventoryLevel(unittest.TestCase):
	def test_success_returns_none_and_sends_global_ids(self):
		with patch.object(g, "execute_graphql", return_value=activate_response()) as gql:
			self.assertIsNone(g.activate_inventory_level("111", "222"))
		self.assertEqual(
			gql.call_args.args[1],
			{
				"inventoryItemId": "gid://shopify/InventoryItem/111",
				"locationId": "gid://shopify/Location/222",
			},
		)

	def test_a_user_error_comes_back_as_its_message(self):
		with patch.object(g, "execute_graphql", return_value=activate_response("Location is inactive")):
			self.assertEqual(g.activate_inventory_level("111", "222"), "Location is inactive")

	def test_a_transport_error_comes_back_as_text(self):
		with patch.object(g, "execute_graphql", side_effect=g.ShopifyGraphQLError("boom", http_status=500)):
			self.assertEqual(g.activate_inventory_level("111", "222"), "boom")


class TestIdempotencyKey(unittest.TestCase):
	"""One sync sends a batch per location with the same items and timestamp. Shopify rejects a reused key
	with different parameters (IDEMPOTENCY_KEY_PARAMETER_MISMATCH), so the key must follow the request."""

	def _key(self, quantities, current=None, ts="2026-11-28T00:00:00", **kwargs):
		with patch.object(g, "execute_graphql", return_value=set_response()) as gql:
			g.set_inventory_batch(quantities, "s.myshopify.com", ts, current or {}, None, **kwargs)
		return gql.call_args.args[1]["idempotencyKey"]

	def test_different_locations_of_the_same_item_get_different_keys(self):
		self.assertNotEqual(self._key([q("A", "L1", 33)]), self._key([q("A", "L2", 12)]))

	def test_a_different_quantity_gets_a_different_key(self):
		self.assertNotEqual(self._key([q("A", "L1", 33)]), self._key([q("A", "L1", 34)]))

	def test_a_different_expected_current_quantity_gets_a_different_key(self):
		self.assertNotEqual(
			self._key([q("A", "L1", 33)], {("111", "L1"): 0}),
			self._key([q("A", "L1", 33)], {("111", "L1"): 5}),
		)

	def test_an_identical_retry_keeps_the_same_key(self):
		self.assertEqual(self._key([q("A", "L1", 33)]), self._key([q("A", "L1", 33)]))

	def test_the_order_of_quantities_does_not_change_the_key(self):
		a, b = q("A", "L1", 33), q("B", "L2", 12, inventory_item_id="222")
		self.assertEqual(self._key([a, b]), self._key([b, a]))

	def test_a_new_run_gets_a_new_key(self):
		self.assertNotEqual(
			self._key([q("A", "L1", 33)]), self._key([q("A", "L1", 33)], ts="2026-11-28T00:05:00")
		)

	def test_the_post_activation_retry_has_its_own_key(self):
		self.assertNotEqual(
			self._key([q("A", "L1", 33)]), self._key([q("A", "L1", 33)], _activate_missing_levels=False)
		)

	def test_every_location_batch_of_one_sync_gets_a_distinct_key(self):
		keys = {self._key([q("A", loc, qty)]) for loc, qty in (("L1", 33), ("L2", 12), ("L3", 0))}
		self.assertEqual(len(keys), 3)


class TestSetInventoryBatchStocksMissingLocations(unittest.TestCase):
	def test_all_ok_makes_a_single_call(self):
		result, gql = run([q("A", "L1", 5)], [set_response()])
		self.assertEqual((result.succeeded, result.failed), (["A"], []))
		self.assertEqual(gql.call_count, 1)

	def test_empty_unstocked_locations_are_skipped_without_an_error(self):
		result, gql = run(
			[q("A", "L1", 5), q("B", "L2", 0)], [set_response((1, NOT_STOCKED, NOT_STOCKED_MSG))]
		)
		self.assertEqual(result.failed, [])
		self.assertEqual(sorted(result.succeeded), ["A", "B"])
		self.assertEqual(gql.call_count, 1)  # nothing to activate, nothing to retry

	def test_stock_for_an_unstocked_location_stocks_it_then_sends_it(self):
		quantities = [q("A", "L1", 5), q("B", "L2", 0), q("C", "L3", 27, inventory_item_id="333")]
		result, gql = run(
			quantities,
			[
				set_response((1, NOT_STOCKED, NOT_STOCKED_MSG), (2, NOT_STOCKED, NOT_STOCKED_MSG)),
				activate_response(),
				set_response(),
			],
		)
		self.assertEqual(result.failed, [])
		self.assertEqual(sorted(result.succeeded), ["A", "B", "C"])
		self.assertEqual(gql.call_count, 3)

		first, activate, second = (c.args for c in gql.call_args_list)
		self.assertEqual(
			activate[1],
			{"inventoryItemId": "gid://shopify/InventoryItem/333", "locationId": "gid://shopify/Location/L3"},
		)
		retried = second[1]["input"]["quantities"]
		self.assertEqual(len(retried), 1)
		self.assertEqual(retried[0]["quantity"], 27)
		self.assertEqual(retried[0]["changeFromQuantity"], 0)
		self.assertNotEqual(first[1]["idempotencyKey"], second[1]["idempotencyKey"])

	def test_a_failed_activation_is_reported_and_nothing_is_retried(self):
		result, gql = run(
			[q("A", "L1", 27)],
			[set_response((0, NOT_STOCKED, NOT_STOCKED_MSG)), activate_response("Location is inactive")],
		)
		self.assertEqual(result.succeeded, [])
		self.assertEqual(len(result.failed), 1)
		self.assertEqual(result.failed[0][0], "A")
		self.assertIn("Location is inactive", result.failed[0][1])
		self.assertEqual(gql.call_count, 2)

	def test_the_retry_itself_failing_is_reported(self):
		result, _ = run(
			[q("A", "L1", 27)],
			[
				set_response((0, NOT_STOCKED, NOT_STOCKED_MSG)),
				activate_response(),
				set_response((0, "INVALID_QUANTITY", "bad")),
			],
		)
		self.assertEqual(result.succeeded, [])
		self.assertEqual(result.failed[0][0], "A")
		self.assertIn("INVALID_QUANTITY", result.failed[0][1])

	def test_other_errors_are_not_touched(self):
		result, gql = run([q("A", "L1", 27)], [set_response((0, "INVALID_QUANTITY", "bad"))])
		self.assertEqual(result.succeeded, [])
		self.assertEqual(result.failed[0][0], "A")
		self.assertEqual(gql.call_count, 1)

	def test_an_item_with_a_not_stocked_error_plus_another_error_is_a_failure(self):
		result, gql = run(
			[q("A", "L1", 27)],
			[set_response((0, NOT_STOCKED, NOT_STOCKED_MSG), (0, "INVALID_QUANTITY", "bad"))],
		)
		self.assertEqual(result.succeeded, [])
		self.assertEqual(len(result.failed), 1)
		self.assertEqual(gql.call_count, 1)

	def test_stocking_can_be_switched_off_for_the_retry_call(self):
		result, gql = run(
			[q("A", "L1", 27)],
			[set_response((0, NOT_STOCKED, NOT_STOCKED_MSG))],
			_activate_missing_levels=False,
		)
		self.assertEqual(result.succeeded, [])
		self.assertIn(NOT_STOCKED, result.failed[0][1])
		self.assertEqual(gql.call_count, 1)

	def test_a_whole_batch_error_still_fails_every_row(self):
		whole = {
			"data": {
				"inventorySetQuantities": {
					"userErrors": [{"field": ["input", "name"], "message": "bad name", "code": "X"}]
				}
			},
			"extensions": {},
		}
		result, gql = run([q("A", "L1", 5), q("B", "L2", 0)], [whole])
		self.assertEqual(result.succeeded, [])
		self.assertEqual(sorted(i for i, _ in result.failed), ["A", "B"])
		self.assertEqual(gql.call_count, 1)

	def test_the_retry_does_not_loop(self):
		with patch.object(
			g,
			"execute_graphql",
			MagicMock(
				side_effect=[
					set_response((0, NOT_STOCKED, NOT_STOCKED_MSG)),
					activate_response(),
					set_response((0, NOT_STOCKED, NOT_STOCKED_MSG)),  # still not stocked after activation
				]
			),
		) as gql:
			result = g.set_inventory_batch([q("A", "L1", 27)], "s", "t", {}, None)
		self.assertEqual(gql.call_count, 3)  # set, activate, one retry: no second activation
		self.assertEqual(result.succeeded, [])
		self.assertEqual(result.failed[0][0], "A")


if __name__ == "__main__":
	unittest.main()

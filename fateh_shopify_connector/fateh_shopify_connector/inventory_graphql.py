# Copyright (c) 2024, siva@enfono.com and contributors
# For license information, please see license.txt

"""
GraphQL helpers for Shopify inventory sync.

Thin wrappers around the shopify SDK's GraphQL client, returning parsed dicts
and exposing throttle state. Called from within an existing
Session.temp() context; no auth handling here.
"""

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

# Public constants
INVENTORY_BATCH_SIZE = 250
NODES_BATCH_SIZE = 250
THROTTLE_MIN_AVAILABLE = 200  # pause below this; typical bucket is 1000
DEFAULT_RESTORE_RATE = 50.0

INVENTORY_SET_MUTATION = """
mutation inventorySetQuantities($input: InventorySetQuantitiesInput!, $idempotencyKey: String!) {
  inventorySetQuantities(input: $input) @idempotent(key: $idempotencyKey) {
    inventoryAdjustmentGroup {
      createdAt
      reason
      referenceDocumentUri
      changes {
        name
        delta
        quantityAfterChange
        item { id }
        location { id }
      }
    }
    userErrors {
      field
      message
      code
    }
  }
}
"""

VARIANT_NODES_QUERY = """
query variantInventoryItems($ids: [ID!]!) {
  nodes(ids: $ids) {
    ... on ProductVariant {
      id
      inventoryItem {
        id
        tracked
      }
    }
  }
}
"""

# Fetches current available quantities per inventory item × location.
# Required by inventorySetQuantities as changeFromQuantity (optimistic lock).
INVENTORY_QUANTITIES_QUERY = """
query inventoryItemQuantities($ids: [ID!]!) {
  nodes(ids: $ids) {
    ... on InventoryItem {
      id
      inventoryLevels(first: 50) {
        nodes {
          location { id }
          quantities(names: ["available"]) {
            quantity
          }
        }
      }
    }
  }
}
"""


@dataclass
class ThrottleStatus:
	currently_available: int = 1000
	maximum_available: int = 1000
	restore_rate: float = DEFAULT_RESTORE_RATE

	@classmethod
	def from_extensions(cls, extensions: dict | None) -> "ThrottleStatus":
		"""Parse extensions.cost.throttleStatus defensively.

		Shopify returns something like::

		    {
		        "cost": {
		            "requestedQueryCost": 10,
		            "actualQueryCost": 10,
		            "throttleStatus": {
		                "maximumAvailable": 1000.0,
		                "currentlyAvailable": 990,
		                "restoreRate": 50.0,
		            },
		        }
		    }
		"""
		if not extensions or not isinstance(extensions, dict):
			return cls()
		cost = extensions.get("cost") or {}
		throttle = cost.get("throttleStatus") or {}
		try:
			currently_available = int(throttle.get("currentlyAvailable", 1000))
		except (ValueError, TypeError):
			currently_available = 1000
		try:
			maximum_available = int(throttle.get("maximumAvailable", 1000))
		except (ValueError, TypeError):
			maximum_available = 1000
		try:
			restore_rate = float(throttle.get("restoreRate", DEFAULT_RESTORE_RATE))
		except (ValueError, TypeError):
			restore_rate = DEFAULT_RESTORE_RATE
		return cls(
			currently_available=currently_available,
			maximum_available=maximum_available,
			restore_rate=restore_rate,
		)


@dataclass
class BatchResult:
	succeeded: list[str] = field(default_factory=list)  # item_codes
	failed: list[tuple[str, str]] = field(default_factory=list)  # (item_code, error)
	throttle: ThrottleStatus = field(default_factory=ThrottleStatus)
	raw_response: dict | None = None


class ShopifyGraphQLError(Exception):
	"""Transport or protocol-level GraphQL failure."""

	def __init__(
		self,
		message: str,
		http_status: int | None = None,
		retry_after: float | None = None,
		body: str | None = None,
	):
		super().__init__(message)
		self.http_status = http_status
		self.retry_after = retry_after
		self.body = body


def execute_graphql(query: str, variables: dict[str, Any]) -> dict:
	"""
	Run a GraphQL call via the Shopify SDK and return the decoded JSON dict.

	Must be called inside a Session.temp() context.

	Error translation:
	- HTTP/transport errors (urllib, pyactiveresource, OSError subclasses):
	  wrapped as ShopifyGraphQLError with the appropriate http_status. 5xx
	  and network errors are retryable; 4xx other than 429 are not.
	- json.JSONDecodeError (malformed response, e.g. HTML error page):
	  wrapped with http_status=-1 so the retry wrapper treats it as
	  non-retryable. If the response isn't parseable JSON, retrying is
	  unlikely to help and the root cause should surface immediately.
	- Top-level GraphQL errors array (schema/auth failures): wrapped with
	  http_status=-1 (see the `result.get("errors")` block below).
	- Any other exception (NameError, TypeError, AttributeError, etc.) is
	  a bug in this module; it propagates up to the caller's store-level
	  handler rather than being silently retried as "network error".
	"""
	try:
		import shopify

		client = shopify.GraphQL()
		result_str = client.execute(query=query, variables=variables)
		result = json.loads(result_str)
	except ShopifyGraphQLError:
		raise
	except json.JSONDecodeError as e:
		raise ShopifyGraphQLError(
			f"Failed to parse Shopify GraphQL response: {e}",
			http_status=-1,
		) from e
	except Exception as e:
		# Only translate errors that look like HTTP/transport failures.
		# Anything else (code bugs, unexpected exception types) propagates
		# up rather than being wrapped as a retryable transient.
		status = getattr(e, "code", None) or getattr(e, "status_code", None)
		is_transport_error = (
			status is not None
			or getattr(e, "response", None) is not None
			or isinstance(e, OSError)  # ConnectionError, TimeoutError, etc.
		)
		if not is_transport_error:
			raise
		retry_after = None
		if status == 429:
			# urllib.error.HTTPError exposes .headers; pyactiveresource errors expose .response.headers
			headers = getattr(e, "headers", None)
			if headers is None:
				headers = getattr(getattr(e, "response", None), "headers", None)
			headers = headers or {}
			try:
				header_items = headers.items() if hasattr(headers, "items") else list(headers)
			except Exception:
				header_items = []
			for key, val in header_items:
				if str(key).lower() == "retry-after":
					try:
						retry_after = max(float(val), 1.0)
					except (ValueError, TypeError):
						pass
					break
		raise ShopifyGraphQLError(str(e), http_status=status, retry_after=retry_after) from e

	# Check for top-level errors array (schema/auth failures).
	# These are deterministic failures (bad query, missing field, expired
	# token, etc.) that won't recover on retry. We use http_status=-1 as a
	# sentinel so the retry wrapper can distinguish them from network errors
	# (http_status=None) and 5xx responses.
	if isinstance(result, dict) and result.get("errors"):
		raise ShopifyGraphQLError(
			f"GraphQL errors: {result['errors']}",
			http_status=-1,
			body=json.dumps(result),
		)
	return result


INVENTORY_ACTIVATE_MUTATION = """
mutation inventoryActivate($inventoryItemId: ID!, $locationId: ID!) {
  inventoryActivate(inventoryItemId: $inventoryItemId, locationId: $locationId) {
    inventoryLevel { id }
    userErrors {
      field
      message
    }
  }
}
"""

# Shopify's code when a quantity is sent for a location the inventory item is not stocked at
NOT_STOCKED_CODE = "ITEM_NOT_STOCKED_AT_LOCATION"


def activate_inventory_level(inventory_item_id: str, location_id: str) -> str | None:
	"""
	Stock an inventory item at a Shopify location (it starts at 0 available). Must run inside
	``Session.temp()``. Returns ``None`` on success, otherwise Shopify's error message.
	"""
	try:
		response = execute_graphql(
			INVENTORY_ACTIVATE_MUTATION,
			{
				"inventoryItemId": f"gid://shopify/InventoryItem/{inventory_item_id}",
				"locationId": f"gid://shopify/Location/{location_id}",
			},
		)
	except ShopifyGraphQLError as e:
		return str(e)

	payload = ((response or {}).get("data") or {}).get("inventoryActivate") or {}
	errors = [e.get("message") for e in payload.get("userErrors") or [] if isinstance(e, dict)]
	return "; ".join(m for m in errors if m) or None


def _activate_levels(quantities: list[dict], logger=None) -> tuple[list[dict], list[tuple[str, str]]]:
	"""Stock each quantity's item at its location. Returns ``(activated, [(item_code, error)])``."""
	activated: list[dict] = []
	failed: list[tuple[str, str]] = []
	for q in quantities:
		error = activate_inventory_level(q["inventory_item_id"], q["location_id"])
		if error:
			if logger:
				logger.warning(
					"Could not stock item %s at location %s: %s", q["item_code"], q["location_id"], error
				)
			failed.append((q["item_code"], f"Could not stock the item at the location: {error}"))
		else:
			activated.append(q)
	return activated, failed


def set_inventory_batch(
	quantities: list[dict],
	store_name: str,
	timestamp_iso: str,
	current_quantities: dict | None = None,
	logger=None,
	_activate_missing_levels: bool = True,
) -> BatchResult:
	"""
	Execute one inventorySetQuantities mutation for up to 250 quantities.

	Args:
		quantities: List of dicts with keys: item_code, inventory_item_id,
			location_id, qty. item_code is used to map userErrors back to
			source rows; it is NOT sent to Shopify.
		store_name: For referenceDocumentUri.
		timestamp_iso: For referenceDocumentUri.
		current_quantities: Dict mapping (inventory_item_id, location_id) -> int.
			Required by Shopify API 2024-04+ as changeFromQuantity (optimistic lock).
			Obtained via fetch_quantities_for_items(). Defaults to 0 if not found.
		logger: Optional frappe logger.

	Returns:
		BatchResult with per-item success/failure and throttle state.
	"""
	if not quantities:
		return BatchResult()

	# Shopify's inventorySetQuantities mutation accepts at most INVENTORY_BATCH_SIZE
	# items per call. Callers are expected to chunk via _chunked() before
	# invoking this function; enforce the contract explicitly so a future
	# caller that forgets to chunk fails fast with a clear message instead of
	# round-tripping an oversize payload to Shopify.
	if len(quantities) > INVENTORY_BATCH_SIZE:
		raise ValueError(
			f"set_inventory_batch received {len(quantities)} quantities, "
			f"exceeds Shopify's {INVENTORY_BATCH_SIZE}-item limit "
			f"(store={store_name}, timestamp={timestamp_iso}). "
			f"Chunk the input via _chunked() before calling."
		)

	_current = current_quantities or {}
	graphql_quantities = [
		{
			"inventoryItemId": f"gid://shopify/InventoryItem/{q['inventory_item_id']}",
			"locationId": f"gid://shopify/Location/{q['location_id']}",
			"quantity": int(q["qty"]),
			# Shopify 2024-04+ requires changeFromQuantity (expected current qty).
			# Use fetched value; fall back to 0 if not found in Shopify (new item).
			"changeFromQuantity": _current.get((q["inventory_item_id"], q["location_id"]), 0),
		}
		for q in quantities
	]

	# Generate a stable idempotency key for this batch so retries don't double-apply.
	# Key is deterministic: the same request always gives the same key (a true retry is de-duplicated).
	# It must depend on the WHOLE request, not just the item IDs: a sync sends one batch per Shopify
	# location with the same items and the same timestamp, and Shopify rejects a reused key with different
	# parameters (IDEMPOTENCY_KEY_PARAMETER_MISMATCH), which made every location after the first fail.
	request_fingerprint = sorted(
		(q["inventoryItemId"], q["locationId"], q["quantity"], q["changeFromQuantity"])
		for q in graphql_quantities
	)
	key_parts = f"{store_name}:{timestamp_iso}:{request_fingerprint!r}"
	if not _activate_missing_levels:
		key_parts += ":levels-activated"
	idempotency_key = hashlib.md5(key_parts.encode()).hexdigest()

	variables = {
		"idempotencyKey": idempotency_key,
		"input": {
			"name": "available",
			"reason": "correction",
			"referenceDocumentUri": f"fateh://inventory-sync/{store_name}/{timestamp_iso}",
			"quantities": graphql_quantities,
		},
	}

	response = execute_graphql(INVENTORY_SET_MUTATION, variables)

	data = (response or {}).get("data") or {}
	payload = data.get("inventorySetQuantities") or {}
	user_errors = payload.get("userErrors") or []
	throttle = ThrottleStatus.from_extensions((response or {}).get("extensions"))

	# Map userErrors back to source rows. A userError path looks like
	# ["input", "quantities", <index>, <field>]. A global error (e.g.
	# a problem with "input.name") has no index and fails the whole batch.
	failed_indexes: dict[int, list[str]] = {}
	global_errors: list[str] = []
	for err in user_errors:
		if not isinstance(err, dict):
			continue
		field_path = err.get("field") or []
		message = err.get("message") or "Unknown error"
		code = err.get("code")
		full_msg = f"{code}: {message}" if code else message

		quantity_index = None
		if isinstance(field_path, list) and len(field_path) >= 3 and field_path[1] == "quantities":
			try:
				quantity_index = int(field_path[2])
			except (ValueError, TypeError):
				quantity_index = None

		# Validate the index points to a real row in this request. An
		# out-of-range or negative index can't be mapped back to a source
		# item, so treating it as a per-row error would silently mark
		# every real row as succeeded. Escalate to a whole-batch failure.
		if quantity_index is not None and not (0 <= quantity_index < len(quantities)):
			global_errors.append(f"{full_msg} (unresolvable quantity index {quantity_index})")
			continue

		if quantity_index is None:
			global_errors.append(full_msg)
		else:
			failed_indexes.setdefault(quantity_index, []).append(full_msg)

	succeeded: list[str] = []
	failed: list[tuple[str, str]] = []

	if global_errors:
		# Whole batch failed
		combined = "; ".join(global_errors)
		for q in quantities:
			failed.append((q["item_code"], combined))
	else:
		needs_stocking: list[dict] = []
		for idx, q in enumerate(quantities):
			messages = failed_indexes.get(idx)
			if not messages:
				succeeded.append(q["item_code"])
			elif _activate_missing_levels and all(NOT_STOCKED_CODE in m for m in messages):
				# Shopify only takes a quantity where the item is stocked. Nothing to send there (0):
				# that is not an error. Stock to send: stock the item at that location, then send it.
				if q["qty"] <= 0:
					succeeded.append(q["item_code"])
				else:
					needs_stocking.append(q)
			else:
				failed.append((q["item_code"], "; ".join(messages)))

		if needs_stocking:
			activated, activation_failed = _activate_levels(needs_stocking, logger)
			failed.extend(activation_failed)
			if activated:
				retry = set_inventory_batch(
					activated,
					store_name,
					timestamp_iso,
					None,
					logger,
					_activate_missing_levels=False,
				)
				succeeded.extend(retry.succeeded)
				failed.extend(retry.failed)

	if logger and failed:
		logger.info(
			"Batch had %s failures (of %s) for store %s",
			len(failed),
			len(quantities),
			store_name,
		)

	return BatchResult(
		succeeded=succeeded,
		failed=failed,
		throttle=throttle,
		raw_response=response,
	)


def fetch_inventory_item_ids(
	variant_ids: list[str],
	logger=None,
) -> dict[str, dict]:
	"""
	Fetch inventory_item_id and tracked flag for up to 250 variants.

	Args:
		variant_ids: Numeric variant IDs (strings).

	Returns:
		Dict mapping numeric variant_id -> {
			"inventory_item_id": str | None,
			"tracked": bool,
		}
		Variants missing from the response are absent from the dict.
	"""
	if not variant_ids:
		return {}

	# Shopify's `nodes` query accepts at most NODES_BATCH_SIZE ids per call.
	# Callers in _resolve_inventory_item_ids chunk via _chunked() before
	# invoking this function; enforce the contract explicitly for future
	# callers.
	if len(variant_ids) > NODES_BATCH_SIZE:
		raise ValueError(
			f"fetch_inventory_item_ids received {len(variant_ids)} variant ids, "
			f"exceeds Shopify's {NODES_BATCH_SIZE}-item limit. "
			f"Chunk the input via _chunked() before calling."
		)

	gids = [f"gid://shopify/ProductVariant/{vid}" for vid in variant_ids]
	response = execute_graphql(VARIANT_NODES_QUERY, {"ids": gids})

	data = (response or {}).get("data") or {}
	nodes = data.get("nodes") or []

	result: dict[str, dict] = {}
	for node in nodes:
		if not node or not isinstance(node, dict):
			# Variant was deleted or not a ProductVariant; skipped
			continue
		variant_gid = node.get("id") or ""
		if not variant_gid:
			continue
		# Extract numeric variant_id from gid://shopify/ProductVariant/<id>
		variant_id = variant_gid.rsplit("/", 1)[-1]

		inventory_item = node.get("inventoryItem") or {}
		inventory_item_gid = (inventory_item or {}).get("id") or ""
		# Defensive: only extract when the GID matches the expected prefix,
		# so a malformed response can't produce a bogus numeric id.
		if inventory_item_gid.startswith("gid://shopify/InventoryItem/"):
			inventory_item_id = inventory_item_gid.rsplit("/", 1)[-1] or None
		else:
			inventory_item_id = None

		result[variant_id] = {
			"inventory_item_id": inventory_item_id,
			"tracked": bool(inventory_item.get("tracked")) if inventory_item else False,
		}

	if logger:
		missing = [vid for vid in variant_ids if vid not in result]
		if missing:
			logger.info(
				"fetch_inventory_item_ids: %s of %s variant(s) missing from response",
				len(missing),
				len(variant_ids),
			)

	return result


def fetch_quantities_for_items(
	inventory_item_ids: list[str],
	logger=None,
) -> dict:
	"""
	Fetch current 'available' quantities for inventory items across all locations.

	Required by Shopify API 2024-04+ as changeFromQuantity in inventorySetQuantities.

	Args:
		inventory_item_ids: Numeric inventory item ID strings.

	Returns:
		Dict mapping (inventory_item_id, location_id) -> int quantity.
		Missing pairs default to 0 in callers.
	"""
	if not inventory_item_ids:
		return {}

	gids = [f"gid://shopify/InventoryItem/{iid}" for iid in inventory_item_ids]
	try:
		response = execute_graphql(INVENTORY_QUANTITIES_QUERY, {"ids": gids})
	except Exception as e:
		if logger:
			logger.warning("fetch_quantities_for_items failed: %s — will use 0 as changeFromQuantity", e)
		return {}

	data = (response or {}).get("data") or {}
	nodes = data.get("nodes") or []

	result: dict = {}
	for node in nodes:
		if not node or not isinstance(node, dict):
			continue
		item_gid = node.get("id") or ""
		if not item_gid.startswith("gid://shopify/InventoryItem/"):
			continue
		inventory_item_id = item_gid.rsplit("/", 1)[-1]

		levels = (node.get("inventoryLevels") or {}).get("nodes") or []
		for level in levels:
			loc_gid = (level.get("location") or {}).get("id") or ""
			if not loc_gid.startswith("gid://shopify/Location/"):
				continue
			location_id = loc_gid.rsplit("/", 1)[-1]

			for q in level.get("quantities") or []:
				qty = q.get("quantity")
				if qty is not None:
					result[(inventory_item_id, location_id)] = int(qty)

	return result

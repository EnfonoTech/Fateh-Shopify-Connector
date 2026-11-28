# Copyright (c) 2026, siva@enfono.com and contributors
# For license information, please see license.txt

"""
Remove products that were pushed from ERPNext out of Shopify.

Two modes:

* ``Archive`` (default): sets the Shopify product status to ``archived``. The product and its
  history stay in Shopify and can be restored from the Shopify admin.
* ``Delete``: permanently deletes the Shopify product. Cannot be undone.

After a removal the ``Item Shopify Store`` row is set to ``enabled = 0``. A disabled row makes the
item explicitly ineligible for that store (see ``utils.is_item_eligible_for_store``), so a later
"Sync All Items" does not push it again even when the store's item filters still match.
``Delete`` also clears the stored Shopify IDs and hashes; ``Archive`` keeps them.

Only items that have a Shopify product ID on their ``Item Shopify Store`` row are touched. That row is
written both by item sync and by "Fetch Products & Map by SKU", so a product that already existed in
Shopify and was only linked by SKU is included too. The store form shows a preview before anything runs.
"""

import frappe
from frappe import _
from frappe.utils import cstr

from fateh_shopify_connector.fateh_shopify_connector.connection import (
	DEFAULT_API_VERSION,
	get_access_token,
)
from fateh_shopify_connector.fateh_shopify_connector.item_selection import (
	describe_run_scope,
	filter_items_by_scope,
	make_run_scope,
)
from fateh_shopify_connector.fateh_shopify_connector.product import (
	_collect_eligible_items,
	_init_shopify_api_versions,
	_shopify_call_with_retry,
)
from fateh_shopify_connector.fateh_shopify_connector.utils import create_shopify_log
from fateh_shopify_connector.utils.logger import get_logger

MODE_ARCHIVE = "Archive"
MODE_DELETE = "Delete"
REMOVAL_MODES = (MODE_ARCHIVE, MODE_DELETE)

SCOPE_ALL = "All linked items"
SCOPE_NOT_ELIGIBLE = "Only items no longer eligible"
REMOVAL_SCOPES = (SCOPE_ALL, SCOPE_NOT_ELIGIBLE)

PROGRESS_EVENT = "shopify_item_remove_progress"

OUTCOME_REMOVED = "removed"
OUTCOME_ALREADY_ARCHIVED = "already_archived"
OUTCOME_NOT_FOUND = "not_found"

# Keep `in` lists well under Frappe's query-size cap
_CHUNK_SIZE = 1000

# Item Shopify Store fields cleared when the Shopify product no longer exists
_CLEARED_LINK_FIELDS = {
	"shopify_product_id": "",
	"shopify_variant_id": "",
	"shopify_inventory_item_id": "",
	"last_sync_at": None,
	"last_sync_hash": "",
	"last_image_hash": "",
}


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _check_mode(mode: str) -> None:
	if mode not in REMOVAL_MODES:
		frappe.throw(_("Mode must be one of: {0}").format(", ".join(REMOVAL_MODES)))


def _check_scope(scope: str) -> None:
	if scope not in REMOVAL_SCOPES:
		frappe.throw(_("Scope must be one of: {0}").format(", ".join(REMOVAL_SCOPES)))


def _check_permission(store_name: str, mode: str) -> None:
	"""Archive needs write access to the store; permanent delete also needs System Manager."""
	if not frappe.has_permission("Shopify Store", "write", store_name):
		frappe.throw(
			_("You do not have permission to change Shopify Store {0}").format(store_name),
			frappe.PermissionError,
		)
	if mode == MODE_DELETE:
		frappe.only_for("System Manager")


def _get_enabled_store(store_name: str):
	store = frappe.get_doc("Shopify Store", store_name)
	if not store.enabled:
		frappe.throw(_("Shopify Store {0} is not enabled").format(store_name))
	return store


def _session_args(store) -> tuple[str, str, str]:
	"""(shop_domain, api_version, access_token) for ``shopify.session.Session.temp``."""
	return (store.shop_domain, store.api_version or DEFAULT_API_VERSION, get_access_token(store))


# ---------------------------------------------------------------------------
# Selecting what to remove
# ---------------------------------------------------------------------------


def _chunked(seq: list, size: int = _CHUNK_SIZE):
	for i in range(0, len(seq), size):
		yield seq[i : i + size]


def _get_linked_rows(store_name: str | None = None, item_codes: list[str] | None = None) -> list[dict]:
	"""Item Shopify Store rows that currently point at a Shopify product."""
	filters = {"parenttype": "Item", "shopify_product_id": ["!=", ""]}
	if store_name:
		filters["shopify_store"] = store_name
	if item_codes:
		filters["parent"] = ["in", item_codes]

	rows = frappe.get_all(
		"Item Shopify Store",
		filters=filters,
		fields=["name", "parent", "shopify_store", "shopify_product_id", "enabled"],
		order_by="parent asc",
	)
	return [dict(r) for r in rows]


def get_removable_items(store_name: str, scope: str = SCOPE_ALL, run_scope: dict | None = None) -> list[dict]:
	"""
	Rows to remove for a store.

	``All linked items``: every item that has a Shopify product ID for this store.
	``Only items no longer eligible``: linked items that item sync would no longer push, i.e. the item
	is disabled, its row is disabled, or it no longer matches the store's eligibility filters.

	``run_scope`` (brands / item groups chosen in the dialog) then keeps only the items that also match it.
	"""
	rows = _get_linked_rows(store_name)

	if scope == SCOPE_NOT_ELIGIBLE and rows:
		store = frappe.get_doc("Shopify Store", store_name)
		eligible = set(_collect_eligible_items(store))

		disabled: set[str] = set()
		for chunk in _chunked(sorted({r["parent"] for r in rows})):
			disabled.update(
				frappe.get_all("Item", filters={"name": ["in", chunk], "disabled": 1}, pluck="name")
			)

		rows = [r for r in rows if r["parent"] not in eligible or r["parent"] in disabled]

	if rows:
		keep = set(filter_items_by_scope(sorted({r["parent"] for r in rows}), run_scope))
		rows = [r for r in rows if r["parent"] in keep]
	return rows


# ---------------------------------------------------------------------------
# Shopify calls
# ---------------------------------------------------------------------------


def _remove_product(product_id: str, mode: str) -> str:
	"""
	Archive or delete one Shopify product. Must run inside ``Session.temp``.

	Returns one of ``OUTCOME_REMOVED``, ``OUTCOME_ALREADY_ARCHIVED``, ``OUTCOME_NOT_FOUND``.
	"""
	from pyactiveresource.connection import ResourceNotFound
	from shopify.resources import Product

	try:
		product = _shopify_call_with_retry(Product.find, product_id)
	except ResourceNotFound:
		return OUTCOME_NOT_FOUND
	if product is None:
		return OUTCOME_NOT_FOUND

	if mode == MODE_DELETE:
		_shopify_call_with_retry(product.destroy)
		return OUTCOME_REMOVED

	if getattr(product, "status", None) == "archived":
		return OUTCOME_ALREADY_ARCHIVED

	product.status = "archived"
	if not _shopify_call_with_retry(product.save):
		errors = product.errors.full_messages() if getattr(product, "errors", None) else []
		detail = "; ".join(errors) or "unknown error"
		raise ValueError(f"Shopify rejected archiving product {product_id}: {detail}")
	return OUTCOME_REMOVED


def _mark_row_removed(row_name: str, mode: str, outcome: str) -> None:
	"""Stop syncing the item to the store; drop the stored link when the product is gone."""
	values: dict = {"enabled": 0}
	if mode == MODE_DELETE or outcome == OUTCOME_NOT_FOUND:
		values.update(_CLEARED_LINK_FIELDS)
	frappe.db.set_value("Item Shopify Store", row_name, values, update_modified=False)


def _outcome_message(mode: str, outcome: str, product_id: str) -> str:
	if outcome == OUTCOME_NOT_FOUND:
		return _("Product {0} no longer exists on Shopify. Link cleared and syncing stopped.").format(
			product_id
		)
	if outcome == OUTCOME_ALREADY_ARCHIVED:
		return _("Product {0} was already archived. Syncing stopped.").format(product_id)
	if mode == MODE_DELETE:
		return _("Deleted Shopify product {0}. Link cleared and syncing stopped.").format(product_id)
	return _("Archived Shopify product {0}. Syncing stopped.").format(product_id)


def _remove_one(row, store, mode: str, commit: bool = False) -> dict:
	"""
	Remove one linked product. Never raises: failures are logged and returned as ``Error``.
	Must run inside ``Session.temp``.
	"""
	logger = get_logger()
	item_code = row.get("parent")
	product_id = cstr(row.get("shopify_product_id"))

	try:
		outcome = _remove_product(product_id, mode)
		_mark_row_removed(row.get("name"), mode, outcome)
		message = _outcome_message(mode, outcome, product_id)
		create_shopify_log(
			status="Success",
			method="remove_item_from_store",
			shopify_store=store.name,
			message=f"[{mode}] {item_code}: {message}",
			reference_doctype="Item",
			reference_name=item_code,
		)
		result = {"store": store.name, "item_code": item_code, "status": "Success", "message": message}
	except Exception as exc:
		logger.error("Failed to %s item %s on store %s", mode.lower(), item_code, store.name, exc_info=True)
		create_shopify_log(
			status="Error",
			method="remove_item_from_store",
			shopify_store=store.name,
			exception=frappe.get_traceback(),
			message=f"[{mode}] Failed for item {item_code}",
			reference_doctype="Item",
			reference_name=item_code,
		)
		result = {"store": store.name, "item_code": item_code, "status": "Error", "message": cstr(exc)[:300]}

	if commit:
		frappe.db.commit()  # nosemgrep -- background job: persist each item so a later failure keeps earlier work
	return result


# ---------------------------------------------------------------------------
# Whitelisted entry points
# ---------------------------------------------------------------------------


@frappe.whitelist()
def preview_store_removal(
	store_name: str,
	scope: str = SCOPE_ALL,
	brands=None,
	item_groups=None,
	include_item_group_children=1,
) -> dict:
	"""
	How many items a removal would touch, plus a few item codes, for the confirmation dialog.
	``brands`` / ``item_groups`` limit the run further, exactly as they will when it is queued.
	"""
	_check_scope(scope)
	_check_permission(store_name, MODE_ARCHIVE)
	run_scope = make_run_scope(brands, item_groups, include_item_group_children)
	rows = get_removable_items(store_name, scope, run_scope)
	return {
		"count": len(rows),
		"sample": [r["parent"] for r in rows[:10]],
		"limits": describe_run_scope(run_scope),
	}


@frappe.whitelist(methods=["POST"])
def remove_items_from_store(
	store_name: str,
	mode: str = MODE_ARCHIVE,
	scope: str = SCOPE_ALL,
	confirm_text: str | None = None,
	brands=None,
	item_groups=None,
	include_item_group_children=1,
) -> int:
	"""
	Queue a background job that archives or deletes this store's linked products in Shopify.

	``Delete`` needs the System Manager role and ``confirm_text`` equal to the store name.
	``brands`` / ``item_groups`` limit the run to items with one of those brands / in one of those groups.
	Returns the number of items queued.
	"""
	_check_mode(mode)
	_check_scope(scope)
	_check_permission(store_name, mode)
	store = _get_enabled_store(store_name)

	if mode == MODE_DELETE and cstr(confirm_text).strip() != store.name:
		frappe.throw(_("Type the store name {0} to confirm permanent deletion").format(store.name))

	run_scope = make_run_scope(brands, item_groups, include_item_group_children)
	rows = get_removable_items(store.name, scope, run_scope)
	if not rows:
		frappe.msgprint(_("No linked items to remove for this store."))
		return 0

	frappe.enqueue(
		"fateh_shopify_connector.fateh_shopify_connector.removal._remove_items_orchestrator",
		queue="long",
		timeout=7200,
		job_id=f"remove_items_{store.name}_{frappe.generate_hash(length=6)}",
		store_name=store.name,
		mode=mode,
		rows=rows,
		initiating_user=frappe.session.user,
	)
	get_logger().info("Queued %s of %s items on store %s", mode, len(rows), store.name)
	return len(rows)


@frappe.whitelist(methods=["POST"])
def manual_remove_item_from_shopify(
	item_code: str, mode: str = MODE_ARCHIVE, store_name: str | None = None
) -> list[dict]:
	"""
	Archive or delete one item's Shopify product, in every store it is linked to (or just ``store_name``).

	Returns one result per store: ``{store, item_code, status, message}``.
	"""
	_check_mode(mode)
	frappe.has_permission("Item", "write", item_code, throw=True)

	rows = _get_linked_rows(store_name, [item_code])
	if not rows:
		return []

	by_store: dict[str, list[dict]] = {}
	for row in rows:
		by_store.setdefault(row["shopify_store"], []).append(row)

	_init_shopify_api_versions()
	from shopify.session import Session

	results: list[dict] = []
	for name, store_rows in by_store.items():
		_check_permission(name, mode)
		store = _get_enabled_store(name)
		with Session.temp(*_session_args(store)):
			for row in store_rows:
				results.append(_remove_one(row, store, mode))
	return results


# ---------------------------------------------------------------------------
# Background job
# ---------------------------------------------------------------------------


def _remove_items_orchestrator(
	store_name: str, mode: str, rows: list[dict], initiating_user: str | None = None
) -> None:
	"""Remove the queued items one by one and publish ``shopify_item_remove_progress`` events."""
	logger = get_logger()
	store = frappe.get_doc("Shopify Store", store_name)
	total = len(rows)
	done = 0
	errors = 0

	def _publish(current_item: str = "", status: str = "running") -> None:
		frappe.publish_realtime(
			PROGRESS_EVENT,
			{
				"store": store_name,
				"mode": mode,
				"total": total,
				"done": done,
				"errors": errors,
				"current_item": current_item,
				"status": status,
			},
			user=initiating_user,
		)

	_publish()
	_init_shopify_api_versions()
	from shopify.session import Session

	with Session.temp(*_session_args(store)):
		for row in rows:
			_publish(current_item=cstr(row.get("parent")))
			result = _remove_one(row, store, mode, commit=True)
			done += 1
			if result["status"] == "Error":
				errors += 1

	_publish(status="done")

	create_shopify_log(
		status="Success" if errors == 0 else "Warning",
		method="remove_items_from_store",
		shopify_store=store_name,
		message=f"{mode} complete for {store_name}. Total: {total} | Removed: {done - errors} | Errors: {errors}",
	)
	frappe.db.commit()  # nosemgrep -- background job: persist the summary log
	logger.info("Removal complete: store=%s mode=%s total=%d errors=%d", store_name, mode, total, errors)

# Developer Guide

Technical reference for developers working on or integrating with the Fateh Shopify Connector.

## DocTypes

| DocType | Description |
|---------|-------------|
| **Shopify Store** | Main configuration — auth, company, tax accounts, write-off account, sync settings |
| Shopify Store Warehouse Mapping | Maps Shopify locations to ERPNext warehouses |
| Shopify Store Item Field | Field mapping (standard fields and metafields) |
| Shopify Store Collection Mapping | ERPNext values to Shopify collections |
| Shopify Store Item Filter | Auto-eligibility rules |
| Shopify Store Tax Account | Tax mapping (Shopify tax → ERPNext account + item tax templates) |
| Shopify Store Payment Method Mapping | Maps Shopify payment gateways to ERPNext Mode of Payment |
| Item Shopify Store | Per-item, per-store mapping (child of Item) |

## Custom Fields Added

| DocType | Fields |
|---------|--------|
| **Item** | `shopify_stores` (table → Item Shopify Store) |
| **Customer** | `shopify_customer_id` |
| **Sales Order** | `shopify_store`, `shopify_order_id`, `shopify_order_number`, `shopify_financial_status`, `shopify_fulfillment_status` |
| **Sales Order Item** | `shopify_item_discount` |
| **Delivery Note** | `shopify_store`, `shopify_order_id`, `shopify_order_number` |
| **Sales Invoice** | `shopify_store`, `shopify_order_id`, `shopify_order_number` |

## Permissions

The **Shopify Store** holds the Shopify API credentials, so only administrators can open it.

| Role | Shopify Store |
|------|---------------|
| **System Manager** | Full access, including the credentials |
| **Sales Manager** | Read, write, create, delete, import/export, but **not** the credentials |
| **Sales User, Accounts Manager, Accounts User** | `select` only: they can pick the store in a link field (e.g. the Shopify Store on a Sales Order) but cannot open it |
| **Stock User, Stock Manager, Item Manager** | `select` only: they can use the Item's **Shopify Stores** table |

- **Credentials at permlevel 1.** `access_token`, `client_secret` and `shared_secret` have permlevel 1, and only System Manager has permlevel-1 access. A Sales Manager can configure the store but cannot see or enter the secrets; the OAuth connection is made by a System Manager.
- **Actions need write.** Frappe only requires *read* to call a whitelisted method of a document, so every action method of the Shopify Store (sync, stock, webhooks, orders, locations, collections, test connection) checks `write` itself. The Item buttons (**Sync to Shopify**, **Sync Inventory to Shopify**) need read on the Item and write on the Shopify Store; **Remove from Shopify** and **Connect to Shopify** need write on the store. The Item form shows the Shopify buttons only to users who have it, so users without access get no buttons and no permission errors.
- **Fateh Shopify Log**: System Manager (full), Sales Manager (read, export, print), Sales User (read).
- The **Fateh Shopify Connector** workspace is limited to System Manager and Sales Manager.
- The unit tests fail if a new whitelisted method has no permission check (webhook and OAuth callback aside, which are authenticated by signature and signed state).

## Architecture

```
fateh_shopify_connector/
├── fateh_shopify_connector/
│   ├── connection.py      # shopify_session decorator, webhook endpoint, get_access_token
│   ├── oauth.py           # OAuth authorize & callback endpoints
│   ├── order.py           # Order sync logic (webhooks & manual sync)
│   ├── fulfillment.py     # Fulfillment webhook -> Delivery Note creation
│   ├── product.py         # Product/item sync ERPNext → Shopify
│   ├── inventory.py       # Inventory sync to Shopify
│   ├── inventory_graphql.py  # GraphQL inventory mutations (inventorySetQuantities)
│   ├── utils/
│   │   ├── __init__.py    # Logging, eligibility helpers, create_shopify_log
│   │   └── logger.py      # get_logger()
│   ├── tax/               # Tax calculation module
│   │   ├── __init__.py
│   │   ├── builder.py     # TaxBuilder: orchestrates tax row creation
│   │   ├── detector.py    # TaxDetector: identifies zero-rated items
│   │   ├── shipping.py    # ShippingTaxHandler: shipping charges & GST
│   │   └── rounding.py    # Rounding adjustment for total matching
│   └── doctype/
│       ├── shopify_store/
│       ├── shopify_store_warehouse_mapping/
│       ├── shopify_store_item_field/
│       ├── shopify_store_collection_mapping/
│       ├── shopify_store_item_filter/
│       ├── shopify_store_tax_account/
│       ├── shopify_store_payment_method_mapping/
│       └── item_shopify_store/
└── fixtures/
    └── custom_field.json  # Custom fields for Item, Customer, SO, DN, SI
```

## Installation

```bash
cd $PATH_TO_YOUR_BENCH
bench get-app https://github.com/EnfonoTech/Fateh-Shopify-Connector.git --branch develop
bench --site [sitename] install-app fateh_shopify_connector
bench --site [sitename] migrate
bench build --app fateh_shopify_connector
bench restart
```

## Authentication

Two methods are supported:

### OAuth (recommended)

```
Shopify Store form → Connect to Shopify → Shopify auth page → Callback → token stored in access_token field
```

**Setup:**
1. Open the Shopify Dev Dashboard (`dev.shopify.com`) → Apps → Create app. Do not use the older "Develop apps" flow inside Shopify Admin.
2. In the "Create an app" form: set **App URL** to your ERPNext site, untick **Embed app in Shopify admin**, add the redirect URI under **Allowed redirection URL(s)**: `https://{your-site}/api/method/fateh_shopify_connector.fateh_shopify_connector.oauth.callback` (the Shopify Store form shows the same value in **Callback URL** after the first Save), and paste the scopes below (comma-separated) into **Scopes**
3. Note Client ID and Client Secret
4. Shopify Store form → set Auth Method = **OAuth**, enter Client ID + Client Secret, Save
5. Actions → **Connect to Shopify** → authorize on Shopify
6. Verify banner shows "Connected to Shopify via OAuth as {user}"

Scopes requested automatically: `read_orders`, `write_orders`, `read_customers`, `write_customers`, `read_products`, `write_products`, `read_inventory`, `write_inventory`, `read_locations`, `read_fulfillments`, `write_fulfillments`

### Legacy (Access Token)

For private apps or direct API tokens from Shopify Admin → Apps → Develop apps → API credentials.

1. Shopify Store form → Auth Method = **Legacy (Access Token)**
2. Paste the token in the **Access Token** field
3. Save → Test Connection

> **Note:** `access_token` is stored as a plain Data field (not an encrypted Password field). Avoid exposing DB dumps.

## Item Sync: ERPNext → Shopify

### How Eligibility Works

An item is eligible for a store if:
1. It has an `Item Shopify Store` row with `shopify_store = <store>` and `enabled = 1`, **OR**
2. It has **no** row for the store and it passes the store's **automatic selection** (below).

A row with `enabled = 0` always wins: the item is never selected automatically for that store. This is how an item stays out after you remove it from Shopify.

**Automatic selection** is set on the Shopify Store (sections *Item Eligibility Filters* and *Item Selection*). Everything you set must match (AND). Disabled items are never selected.

| Setting | Meaning | Selects items on its own? |
|---------|---------|---------------------------|
| **Item Filters** | Field Equals / In / Not In / Has Value on any Item field | Yes |
| **Brands** | The item's Brand is one of the listed brands (empty = any brand) | Yes |
| **Item Groups** (+ **Include Sub-groups**) | The item's Item Group is one of the listed groups, or one of their sub-groups when Include Sub-groups is ticked (it is by default; Item Group is a tree) | Yes |
| **Only Items Defined for This Company** | The item has a row in Item → Item Defaults for the store's Company | Yes |
| **Only Stock Items** | Maintain Stock is ticked | **No**, it only narrows. With no other setting it selects nothing, so it can never select every stock item by accident. |

Example: Item Group *Pipes* (with sub-groups) + Brand *Acme* + Only Stock Items + Only Items Defined for This Company = enabled Acme items in *Pipes* or its sub-groups that maintain stock and are defined for this store's company.

One implementation (`item_selection.py`) serves Sync All Items, **Sync to Shopify** on an Item, the Item and Item Price save hooks, the "no longer eligible" removal scope and the preview, so they always agree.

**Preview before you sync.** Shopify Store → Sync → **Preview Items to Sync** shows how many items *Sync All Items* would push, how many are already in Shopify (they will be updated) and how many will be created, the criteria in force, and a table of items. Each row links to the **Item in ERPNext** and, when the item is already pushed, to its **product in the Shopify admin**; items already in Shopify are listed first. It changes nothing in Shopify. Check it first: item sync creates products that go live in the store, at roughly 1.5 seconds per item.

### Sync Triggers

| Trigger | Condition |
|---------|-----------|
| Auto on item save | Store: `Enable Item Sync` + `Update Shopify on Item Update` both checked |
| Auto on price change | Same conditions, only if price list matches |
| Manual per item | Item form → Shopify → **Sync to Shopify** |
| Manual bulk | Shopify Store → Sync → **Sync All Items** |

### Sync All Items — limit one run by brand and item group

**Sync → Sync All Items** opens a dialog before it starts. By default it syncs everything the store's saved selection picks. To push only some of those items this time, add **brands** and/or **item groups** (and tick **Include sub-groups** if wanted). The run then covers only eligible items that also match them; when you set both, an item must match both. The store's saved selection is **not** changed, and the dialog counts the items live (already in Shopify = updated, new = created) before you start.

### Sync All Items — Real-Time Progress

**Sync All Items** enqueues a single orchestrator job (`_sync_all_items_orchestrator`) that:
- Processes items sequentially
- Publishes `shopify_item_sync_progress` realtime events after each item
- The browser dialog shows a live progress bar + item log

Progress event payload:
```json
{
  "store": "mystore.myshopify.com",
  "total": 859,
  "done": 42,
  "errors": 0,
  "current_item": "ITEM-0042",
  "status": "running"   // "running" | "done"
}
```

### What Gets Synced

| ERPNext field | Shopify field |
|---------------|---------------|
| `item_name` | Product title |
| `description` | Body HTML |
| `item_code` | Variant SKU |
| Selling price (store's Price List) | Variant price |
| Item image | Product image (if Enable Image Sync) |
| Stock qty (stock items) | Inventory level at the mapped Shopify locations, **in the same sync as the item** when Enable Inventory Sync is on (needs the warehouse mapping) |
| Item Field Map rows | product_type, vendor, tags, barcode, metafields, collections, etc. |
| Maintain Stock (stock items) | Inventory item **Track quantity** switched on |

**Price.** Set the store's **Price List**. With no Price List the price falls back to the Item's *Standard Rate*, which is 0 for many items, so the product would be created at 0.00.

**Stock tracking.** Stock items are created with Track quantity on, so a new product has 0 available and shows as sold out until Inventory Sync pushes stock. Without tracking Shopify treats a product as always in stock and sells it. (Shopify ignores `inventory_management` on the variant, so the connector sets `tracked` on the inventory item.) For an *existing* Shopify product, tracking is only switched on when the store has **Enable Inventory Sync** on; otherwise a product you manage by hand is left as it is. Non-stock items are never tracked.

**Create or update.** If the item's Shopify Stores row already has a product ID, that product is updated. Otherwise the connector looks the SKU (the item code) up in Shopify with an **exact** match (GraphQL `productVariants`, archived and draft products included):
- exactly one variant has that SKU: that product is updated, unless another item of the store is already linked to it (then the sync stops with an error instead of overwriting that item's product);
- none: a new product is created;
- more than one variant has the SKU, or the lookup itself fails: the sync stops with an error in **Fateh Shopify Log**. It never guesses and never creates a possible duplicate.

(Versions before this fix used the REST `Variant.find(sku=...)`, which Shopify ignores. It returned the store's first variant for any SKU, so an item with no stored product ID overwrote an unrelated product.)

**Stock is pushed with the item.** When **Enable Inventory Sync** is on, every item sync (the Item button, *Sync All Items* and the save hooks) sends the item's stock right after the product is saved: available = actual minus reserved, per mapped warehouse. If pushing the stock fails, the product sync still counts and a separate `sync_item_inventory` Error entry appears in **Fateh Shopify Log**. With Enable Inventory Sync off the product stays at 0 available. **A product with stock above 0 can be bought**, and a new product is Active, so check the preview first. Later stock changes need the periodic Inventory Sync (the scheduler) or the Sync Inventory button.

**New products go live.** Item sync creates products as **Active** and publishes them to every sales channel of the store. There is no draft option, so check **Preview Items to Sync** first and start with a few items.

### Mapping Item Group to Shopify

Add a row to **Item Field Mapping** on the Shopify Store:

| ERPNext Field | Shopify Field Type | Shopify Standard Field |
|---|---|---|
| `item_group` | Standard Field | `product_type` |

Or map to `collections` to create Shopify collections (enable **Auto-create Missing Collections**).

### Linking Items to Stores

**Option A — Item Filters (bulk):**
Shopify Store → Item Eligibility Filters → add rule (e.g. `item_group` = `All Item Groups`) → Sync All Items

**Option B — SKU mapping (existing Shopify products):**
Shopify Store → Actions → **Fetch Products & Map by SKU**
Matches Shopify variant SKU to ERPNext `item_code`. Requires SKUs to be set on Shopify variants.

**Option C — Manual per item:**
Item → Shopify Stores table → add row with store + Enabled

### Removing Items from Shopify

Item sync never removes anything from Shopify. Disabling an item, unticking **Enabled** on its Shopify Stores row, or dropping a store filter only stops future syncing; the product stays in Shopify. To take products down, use one of:

| Where | Action |
|-------|--------|
| Shopify Store → Sync → **Remove Items from Shopify** | Bulk, runs as a background job. A dialog shows how many items it will touch before you confirm. |
| Item → Shopify → **Remove from Shopify** | One item, in every store it is linked to. Runs immediately and shows a result per store. |

**Action**
- **Archive** (default): sets the Shopify product status to `archived`. The product, its history and the stored Shopify IDs stay, and you can restore it in Shopify admin.
- **Delete**: permanently deletes the Shopify product and clears the stored product, variant and inventory IDs and the sync hashes. Needs the **System Manager** role, and on the store form you must type the store name to confirm.

**Limit one run by brand and item group.** The **Remove Items from Shopify** dialog has the same *Only these brands* and *Only these item groups* tables (plus **Include sub-groups**). They narrow the removal for this run only, applied on top of **Which items**, and the preview count shows exactly what will be removed. Everything you set must match.

**Which items** (store form)
- **All linked items**: every item that has a Shopify product ID for this store.
- **Only items no longer eligible**: linked items that item sync would no longer push: the item is disabled, its Shopify Stores row is disabled, or it no longer matches the store's item filters.

**What happens to the item**
- Its Shopify Stores row is set to **Enabled = 0**. A disabled row makes the item explicitly ineligible for that store, so **Sync All Items** will not push it again even if the store's filters still match. To publish it again, tick **Enabled** on the row.
- A product that was archived stays archived in Shopify after you re-enable the row (item sync does not change a product's status). Restore it in Shopify admin.
- If the product no longer exists in Shopify, the stored link is cleared and syncing stops.
- Every item writes a **Fateh Shopify Log** entry (method `remove_item_from_store`), and a bulk run writes a summary entry. A failure on one item is logged and does not stop the rest. The browser shows a toast when the job finishes (`shopify_item_remove_progress` realtime event).

> **Check before running on a live store.** The product link is also written by **Fetch Products & Map by SKU**, so products that existed in Shopify before this connector and were only matched by SKU are included in "All linked items". Use the preview count and sample, prefer Archive, and use "Only items no longer eligible" when you only want to clean up what you stopped syncing.

Permissions: the user needs write access to the Shopify Store (and to the Item for the item-level action). Both whitelisted entry points are POST-only.

## Inventory Sync

- Uses Shopify GraphQL `inventorySetQuantities` mutation (batched, 250 items/call)
- Reads from ERPNext `Bin` (warehouse stock)
- Requires Warehouse Mapping: Shopify Store → Warehouse Mapping → map each Shopify location to an ERPNext warehouse
- **Stock at only some locations works without errors.** Shopify only accepts a quantity at a location where the inventory item is *stocked*, and a new product is stocked at one location only. When Shopify answers `ITEM_NOT_STOCKED_AT_LOCATION` the connector now handles it: a location with **no stock to send (0)** is skipped without an error; a location **with stock** is first stocked (`inventoryActivate`) and the quantity is then sent. An item that has stock in just one mapped warehouse therefore shows that stock at that location and nothing else fails.
- Each Shopify location's batch gets its own idempotency key built from the whole request (items, location, quantity and expected quantity). A key built only from the item IDs made every location after the first fail with `IDEMPOTENCY_KEY_PARAMETER_MISMATCH` when an item had stock at more than one location.
- Map each ERPNext warehouse to **one** Shopify location. If two locations map to the same warehouse, that warehouse's full stock is sent to both and Shopify's total is double.
- Trigger: Shopify Store → Sync → **Sync Inventory**, or automatic via scheduler if `Enable Inventory Sync` is on

## Order Sync: Shopify → ERPNext

Requires:
- `Sync Orders` enabled on the store
- Webhooks registered (Actions → Register Webhooks)
- OAuth Connected (webhooks deliver to your site)

Flow: Shopify webhook → `connection.store_request_data` → enqueued → `order.sync_new_orders`

Manual pull: Shopify Store → Sync → **Sync Orders**

## Webhook Events

| Setting | Topics registered |
|---------|-------------------|
| Process Order Create Webhooks | `orders/create` |
| Process Order Paid Webhooks | `orders/paid` |
| Process Order Cancelled Webhooks | `orders/cancelled` |
| Process Fulfillment Webhooks | `orders/fulfilled`, `orders/partially_fulfilled` |

Register: Actions → **Register Webhooks**
Verify: Actions → **Fetch Webhooks** (shows dialog with registered topics)

## Fateh Shopify Log

All sync operations write to **Fateh Shopify Log** (visible under Fateh Shopify Connector menu).

Status values: `Queued` | `Success` | `Warning` | `Error`

Filter by store + status to diagnose sync failures.

## Contributing

```bash
cd apps/fateh_shopify_connector
pre-commit install
```

Tools: ruff, eslint, prettier, pyupgrade

# Fateh Shopify Connector

Multi-store Shopify connector for ERPNext, designed to connect multiple Shopify stores to a single ERPNext instance with multi-company support. Built and maintained by [Enfono](https://enfono.com/).

> Works with any ERPNext v15+ instance. No additional dependencies beyond ERPNext.

## Key Features

### Multi-Store, Multi-Company
Connect multiple Shopify stores to one ERPNext instance, each mapped to a separate company for proper accounting separation.

### Real-Time Order Sync
Webhook-based order ingestion with HMAC validation. Orders are automatically routed to the correct company based on store configuration. Supports automatic submission, invoicing, and payment entry creation for paid orders.

### Fulfillment Sync
Listens to Shopify fulfillment webhooks and automatically creates Delivery Notes with tracking information. Handles partial fulfillments and prevents duplicates.

### Product and Inventory Push
Sync items from ERPNext to Shopify with configurable field mapping (standard fields and metafields). Push stock levels from ERPNext warehouses to Shopify locations with multi-location support.

### Remove Products from Shopify
Archive (reversible, default) or permanently delete the products you pushed, per item or in bulk from the Shopify Store form. Removed items stop syncing, so they are not pushed again. Delete needs the System Manager role and a typed confirmation.

### Configurable Tax Handling
- "On Net Total" approach for clean, efficient tax calculation
- Automatic zero-rated item detection with item tax template overrides
- Multi-region support (NZ 15% GST, AU 10% GST, and others)
- Shipping tax handling (as line item or separate tax row)
- Automatic rounding adjustments for Shopify/ERPNext total matching

### Collection Mapping
Map ERPNext field values (item group, brand, etc.) to Shopify Custom Collections for automatic product categorization during sync.

### Payment Method Mapping
Map Shopify payment gateways to ERPNext Mode of Payment for accurate payment tracking.

### OAuth 2.0
Full OAuth 2.0 flow — authorize directly from the Shopify Store form. Shopify deprecated legacy private apps from January 2026; all new integrations use OAuth.

### SKU-Based Migration Tool
Link existing Shopify products to ERPNext items by matching SKUs. Generates a report of matched, unmatched, and conflicting items.

### Item Eligibility Filters
Control which items sync to which stores using manual overrides or automatic selection: item filter rules (e.g., "if field X has value, sync to store Y"), brands, item groups (with sub-groups), "only items defined for this company" and "only stock items". Disabled items are never selected, and a **Preview Items to Sync** button lists the items, with links to each item in ERPNext and its product in Shopify, before anything is pushed. With Inventory Sync on, an item's stock is pushed together with the item, including items that have stock at only some locations. Sync All Items and Remove Items from Shopify can also be limited to chosen brands and item groups for a single run.

### Permissions
Only System Manager and Sales Manager can open the Shopify Store, and only System Manager can see its credentials. Other roles that link to it get select access only, and every action checks write permission. See the developer guide.

## Documentation

Full documentation: **[fateh-shopify-connector-docs.vercel.app](https://fateh-shopify-connector-docs.vercel.app)**

- [Developer Guide](docs/developer-guide.md)

## Installation

```bash
cd $PATH_TO_YOUR_BENCH
bench get-app https://github.com/EnfonoTech/Fateh-Shopify-Connector.git --branch develop
bench --site [sitename] install-app fateh_shopify_connector
bench --site [sitename] migrate
```

## License

MIT License — Copyright (c) 2026 siva@enfono.com

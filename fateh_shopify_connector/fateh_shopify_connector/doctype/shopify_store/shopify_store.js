// Copyright (c) 2024, siva@enfono.com and contributors
// For license information, please see license.txt

// Brand / Item Group limits for a single run (Sync All Items, Remove Items from Shopify).
// They narrow the store's saved selection for this run only and are never saved.
function shopify_scope_fields(on_change) {
	return [
		{
			fieldtype: "Table",
			fieldname: "scope_brands",
			label: __("Only these brands (optional)"),
			cannot_add_rows: false,
			in_place_edit: true,
			data: [],
			get_data: () => [],
			fields: [
				{ fieldtype: "Link", fieldname: "brand", options: "Brand", in_list_view: 1, label: __("Brand") },
			],
		},
		{
			fieldtype: "Table",
			fieldname: "scope_item_groups",
			label: __("Only these item groups (optional)"),
			cannot_add_rows: false,
			in_place_edit: true,
			data: [],
			get_data: () => [],
			fields: [
				{
					fieldtype: "Link",
					fieldname: "item_group",
					options: "Item Group",
					in_list_view: 1,
					label: __("Item Group"),
				},
			],
		},
		{ fieldtype: "Check", fieldname: "scope_include_children", label: __("Include sub-groups"), default: 1, change: on_change },
		{ fieldtype: "Button", fieldname: "scope_refresh", label: __("Count items"), click: on_change },
	];
}

function shopify_scope_from(values) {
	const pick = (rows, key) =>
		(rows || []).map((r) => (r[key] || "").trim()).filter((v, i, a) => v && a.indexOf(v) === i);
	return {
		brands: pick(values.scope_brands, "brand"),
		item_groups: pick(values.scope_item_groups, "item_group"),
		include_children: values.scope_include_children ? 1 : 0,
	};
}

frappe.ui.form.on("Shopify Store", {
	refresh(frm) {
		frm.trigger("show_oauth_status");

		// Add custom buttons
		if (!frm.is_new()) {
			if (frm.doc.auth_method === "OAuth") {
				frm.add_custom_button(
					__("Connect to Shopify"),
					() => {
						frm.trigger("initiate_oauth");
					},
					__("Actions")
				);
			}
			frm.add_custom_button(
				__("Test Connection"),
				function () {
					frm.call({
						method: "test_connection",
						doc: frm.doc,
						freeze: true,
						freeze_message: __("Testing connection..."),
					});
				},
				__("Actions")
			);

			frm.add_custom_button(
				__("Fetch Shopify Locations"),
				function () {
					frm.call({
						method: "fetch_shopify_locations",
						doc: frm.doc,
						freeze: true,
						freeze_message: __("Fetching locations..."),
						callback: function (r) {
							if (r.message) {
								// Clear existing rows
								frm.clear_table("warehouse_mapping");

								// Add fetched locations to the table
								r.message.forEach(function (location) {
									let row = frm.add_child("warehouse_mapping");
									row.shopify_location_id = location.shopify_location_id;
									row.shopify_location_name = location.shopify_location_name;
									row.erpnext_warehouse = location.erpnext_warehouse;
								});

								// Refresh the field to show updated data
								frm.refresh_field("warehouse_mapping");
							}
						},
					});
				},
				__("Actions")
			);

			frm.add_custom_button(
				__("Fetch Products & Map by SKU"),
				function () {
					frappe.confirm(
						__(
							"This will fetch all products from Shopify and create Item Shopify Store mappings for items with matching SKUs. You will be notified when the job completes. Continue?"
						),
						function () {
							frm.call({
								method: "fetch_products_and_map_by_sku",
								doc: frm.doc,
								freeze: true,
								freeze_message: __("Queuing SKU mapping job..."),
							});
						}
					);
				},
				__("Actions")
			);

			frm.add_custom_button(
				__("Fetch Shopify Collections"),
				function () {
					frm.call({
						method: "fetch_shopify_collections",
						doc: frm.doc,
						freeze: true,
						freeze_message: __("Fetching collections..."),
						callback: function (r) {
							if (r.message) {
								// Clear existing rows
								frm.clear_table("collection_mapping");

								// Add fetched collections to the table
								r.message.forEach(function (collection) {
									let row = frm.add_child("collection_mapping");
									row.shopify_collection_id = collection.shopify_collection_id;
									row.shopify_collection_title =
										collection.shopify_collection_title;
									row.field_value = collection.field_value;
								});

								// Refresh the field to show updated data
								frm.refresh_field("collection_mapping");
							}
						},
					});
				},
				__("Actions")
			);

			frm.add_custom_button(
				__("Register Webhooks"),
				function () {
					frappe.confirm(
						__(
							"This will re-register all webhooks with Shopify. Existing webhooks for this site will be cleared first. Continue?"
						),
						function () {
							frm.call({
								method: "register_webhooks",
								doc: frm.doc,
								freeze: true,
								freeze_message: __("Registering webhooks with Shopify..."),
							});
						}
					);
				},
				__("Actions")
			);

			frm.add_custom_button(
				__("Fetch Webhooks"),
				function () {
					frm.call({
						method: "fetch_webhooks",
						doc: frm.doc,
						freeze: true,
						freeze_message: __("Fetching webhooks from Shopify..."),
						callback: function (r) {
							let webhooks = r.message || [];

							if (!webhooks.length) {
								frappe.msgprint({
									title: __("Shopify Webhooks"),
									message: __("No webhooks registered for this site."),
									indicator: "yellow",
								});
								return;
							}

							let rows = webhooks
								.map(
									(w) =>
										`<tr>
								<td>${w.topic}</td>
								<td>${w.id}</td>
								<td style="word-break: break-all;">${w.address}</td>
							</tr>`
								)
								.join("");

							let html = `
							<table class="table table-bordered" style="width: 100%;">
								<thead>
									<tr>
										<th style="width: 180px;">${__("Topic")}</th>
										<th style="width: 140px;">${__("Webhook ID")}</th>
										<th>${__("URL")}</th>
									</tr>
								</thead>
								<tbody>${rows}</tbody>
							</table>
						`;

							let dialog = new frappe.ui.Dialog({
								title: __("Registered Webhooks ({0})", [webhooks.length]),
								size: "large",
								fields: [
									{
										fieldtype: "HTML",
										fieldname: "webhooks_html",
									},
								],
							});

							dialog.fields_dict.webhooks_html.$wrapper.html(html);
							dialog.show();
						},
					});
				},
				__("Actions")
			);

			// Sync buttons - only show when relevant settings are enabled
			if (frm.doc.enabled && frm.doc.enable_item_sync) {
				frm.add_custom_button(
					__("Sync All Items"),
					function () {
						frm.trigger("open_sync_items_dialog");
					},
					__("Sync")
				);
			}

			if (frm.doc.enabled && frm.doc.enable_inventory_sync) {
				frm.add_custom_button(
					__("Sync Inventory"),
					function () {
						frappe.confirm(
							__(
								"This will sync inventory levels to Shopify for all mapped items. Continue?"
							),
							function () {
								frm.call({
									method: "sync_inventory",
									doc: frm.doc,
									freeze: true,
									freeze_message: __("Queuing inventory sync..."),
								});
							}
						);
					},
					__("Sync")
				);
			}

			if (frm.doc.enabled && frm.doc.sync_orders) {
				frm.add_custom_button(
					__("Sync Orders"),
					function () {
						frappe.confirm(
							__(
								"This will fetch new orders from Shopify and create Sales Orders. Continue?"
							),
							function () {
								frm.call({
									method: "fetch_and_sync_orders",
									doc: frm.doc,
									freeze: true,
									freeze_message: __("Syncing orders from Shopify..."),
									callback: function (r) {
										frm.reload_doc();
									},
								});
							}
						);
					},
					__("Sync")
				);
			}
		}

		// Show which items Sync All Items would push, without pushing anything
		if (!frm.is_new() && frm.doc.enabled) {
			frm.add_custom_button(
				__("Preview Items to Sync"),
				function () {
					frm.trigger("preview_items_to_sync");
				},
				__("Sync")
			);
		}

		// Remove products from Shopify (archive or delete). Works on any enabled, connected store.
		if (!frm.is_new() && frm.doc.enabled) {
			frm.add_custom_button(
				__("Remove Items from Shopify"),
				function () {
					frm.trigger("open_remove_items_dialog");
				},
				__("Sync")
			);
		}

		// Populate naming series options for Select fields
		frm.trigger("set_naming_series_options");

		// Filter warehouse by company
		frm.set_query("warehouse", function () {
			return {
				filters: {
					company: frm.doc.company,
					is_group: 0,
				},
			};
		});

		// Filter warehouse mapping by company
		frm.set_query("erpnext_warehouse", "warehouse_mapping", function () {
			return {
				filters: {
					company: frm.doc.company,
					is_group: 0,
				},
			};
		});

		// Filter cost center by company
		frm.set_query("cost_center", function () {
			return {
				filters: {
					company: frm.doc.company,
					is_group: 0,
				},
			};
		});

		// Filter accounts by company
		frm.set_query("default_sales_tax_account", function () {
			return {
				filters: {
					company: frm.doc.company,
					account_type: "Tax",
				},
			};
		});

		frm.set_query("default_shipping_charges_account", function () {
			return {
				filters: {
					company: frm.doc.company,
				},
			};
		});

		// Filter account in payment method mapping by company and type
		frm.set_query("account", "payment_method_mapping", function () {
			return {
				filters: {
					company: frm.doc.company,
					account_type: ["in", ["Bank", "Cash"]],
				},
			};
		});

		// Filter tax account in child table by company
		frm.set_query("tax_account", "tax_accounts", function () {
			return {
				filters: {
					company: frm.doc.company,
					account_type: "Tax",
					is_group: 0,
					disabled: 0,
				},
			};
		});

		// Filter sales taxes and charges template on tax accounts child table by company
		frm.set_query("sales_taxes_and_charges_template", "tax_accounts", function () {
			return {
				filters: {
					company: frm.doc.company,
					disabled: 0,
				},
			};
		});

		// Filter zero-rated item tax template on tax accounts child table by company
		frm.set_query("zero_rated_item_tax_template", "tax_accounts", function () {
			return {
				filters: {
					company: frm.doc.company,
					disabled: 0,
				},
			};
		});

		// Filter write off account by company
		frm.set_query("write_off_account", function () {
			return {
				filters: {
					company: frm.doc.company,
					is_group: 0,
					disabled: 0,
				},
			};
		});
	},

	company(frm) {
		// Clear company-dependent fields when company changes
		frm.set_value("warehouse", "");
		frm.set_value("cost_center", "");
		frm.set_value("default_sales_tax_account", "");
		frm.set_value("default_shipping_charges_account", "");
		frm.set_value("write_off_account", "");
	},

	initiate_oauth(frm) {
		if (!frm.doc.client_id) {
			frappe.msgprint(__("Please enter the Client ID first."));
			return;
		}

		if (!frm.doc.client_secret) {
			frappe.msgprint(__("Please enter the Client Secret first."));
			return;
		}

		// Save the document first if there are unsaved changes
		if (frm.is_dirty()) {
			frappe.msgprint(__("Please save the document before connecting to Shopify."));
			return;
		}

		// Call our authorize endpoint
		frappe.call({
			method: "fateh_shopify_connector.fateh_shopify_connector.oauth.authorize",
			args: {
				shopify_store: frm.doc.name,
			},
			freeze: true,
			freeze_message: __("Redirecting to Shopify..."),
			callback: (r) => {
				if (r.message) {
					// Redirect to Shopify authorization page
					window.location.href = r.message;
				}
			},
			error: (r) => {
				frappe.msgprint(
					__(
						"Failed to initiate OAuth flow. Please check your Client ID and Client Secret."
					)
				);
			},
		});
	},

	auth_method(frm) {
		// Reload to apply depends_on visibility changes immediately
		frm.refresh_fields(["access_token", "client_id", "client_secret", "callback_url", "connected_user", "oauth_status"]);
		frm.trigger("show_oauth_status");
	},

	show_oauth_status(frm) {
		if (frm.doc.auth_method !== "OAuth") {
			return;
		}
		if (frm.doc.oauth_status === "Connected" && frm.doc.connected_user) {
			frm.dashboard.set_headline_alert(
				__("Connected to Shopify via OAuth as {0}", [frm.doc.connected_user]),
				"green"
			);
		} else {
			frm.dashboard.set_headline_alert(
				__(
					"OAuth configured but not connected. Click 'Connect to Shopify' under Actions to authorize."
				),
				"yellow"
			);
		}
	},

	open_sync_items_dialog(frm) {
		const API = "fateh_shopify_connector.fateh_shopify_connector.item_selection";

		const refresh_preview = () => {
			const scope = shopify_scope_from(dialog.get_values(true) || {});
			const wrapper = dialog.fields_dict.preview.$wrapper;
			wrapper.html(`<p class="text-muted">${__("Counting items...")}</p>`);
			frappe.call({
				method: `${API}.preview_eligible_items`,
				args: {
					store_name: frm.doc.name,
					limit: 1,
					brands: scope.brands,
					item_groups: scope.item_groups,
					include_item_group_children: scope.include_children,
				},
				callback(r) {
					if (r.exc || !r.message) return;
					const d = r.message;
					const limits = d.criteria.filter((c) => c.startsWith("This run only"));
					wrapper.html(`
						<div class="alert ${d.count > 500 ? "alert-danger" : "alert-info"}" style="margin-top:8px;">
							<b>${__("{0} item(s) will be synced", [d.count])}</b>:
							${__("{0} already in Shopify (updated), {1} new (created)", [d.linked_count, d.new_count])}
							${limits.length ? "<br>" + limits.map((c) => frappe.utils.escape_html(c)).join("<br>") : ""}
						</div>
					`);
				},
			});
		};

		const dialog = new frappe.ui.Dialog({
			title: __("Sync All Items"),
			size: "large",
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "intro",
					options: `<p class="text-muted">${__(
						"Syncs the items the store's saved selection picks. To push only some of them this time, limit the run by brand and/or item group. Everything you set must match. The saved selection is not changed."
					)}</p>`,
				},
				...shopify_scope_fields(refresh_preview),
				{ fieldtype: "HTML", fieldname: "preview" },
			],
			primary_action_label: __("Start sync"),
			primary_action(values) {
				dialog.hide();
				frm.events.start_item_sync(frm, shopify_scope_from(values));
			},
		});
		dialog.show();
		refresh_preview();
	},

	start_item_sync(frm, scope) {
		// Build the progress dialog
		let dialog = new frappe.ui.Dialog({
			title: __("Syncing Items to Shopify"),
			size: "large",
			fields: [
				{ fieldtype: "HTML", fieldname: "progress_html" },
				{ fieldtype: "HTML", fieldname: "log_html" },
			],
		});

		let logLines = [];
		const MAX_LOG = 120;

		function renderProgress(data) {
			let pct = data.total ? Math.round((data.done / data.total) * 100) : 0;
			let barColor = data.errors > 0 ? "var(--yellow-500)" : "var(--primary)";

			dialog.fields_dict.progress_html.$wrapper.html(`
				<div style="padding: 12px 0;">
					<div style="display:flex; justify-content:space-between; margin-bottom:6px;">
						<span>${__("Progress")}: <b>${data.done} / ${data.total}</b></span>
						<span style="color:var(--red-500);">${__("Errors")}: <b>${data.errors}</b></span>
						<span><b>${pct}%</b></span>
					</div>
					<div style="background:var(--gray-200); border-radius:4px; height:12px; overflow:hidden;">
						<div style="width:${pct}%; background:${barColor}; height:100%; transition:width 0.3s;"></div>
					</div>
					${data.current_item && data.status === "running"
						? `<div style="margin-top:6px; color:var(--text-muted); font-size:12px;">${__("Syncing")}: ${frappe.utils.escape_html(data.current_item)}</div>`
						: ""}
					${data.status === "done"
						? `<div style="margin-top:8px; color:var(--green-600); font-weight:600;">${__("✓ Sync complete")}</div>`
						: ""}
				</div>
			`);
		}

		function renderLog() {
			dialog.fields_dict.log_html.$wrapper.html(`
				<div style="font-family:monospace; font-size:11px; max-height:220px; overflow-y:auto;
					background:var(--gray-50); border:1px solid var(--gray-200); border-radius:4px; padding:8px;">
					${logLines.map(l => frappe.utils.escape_html(l)).join("<br>")}
				</div>
			`);
		}

		// Subscribe to real-time progress events
		frappe.realtime.on("shopify_item_sync_progress", function (data) {
			if (data.store !== frm.doc.name) return;

			renderProgress(data);

			if (data.current_item && data.status === "running") {
				logLines.push(`[${data.done}/${data.total}] ${data.current_item}`);
				if (logLines.length > MAX_LOG) logLines.shift();
				renderLog();
			} else if (data.status === "queued") {
				// Show total immediately — orchestrator not started yet
				logLines.push(__("Queued {0} items for sync…", [data.total]));
				renderLog();
			}

			if (data.status === "done") {
				frappe.realtime.off("shopify_item_sync_progress");
				dialog.set_secondary_action_label(__("Close"));
				frappe.show_alert({
					message: __("Sync complete: {0} items, {1} errors", [data.total, data.errors]),
					indicator: data.errors > 0 ? "orange" : "green",
				});
				frm.reload_doc();
			}
		});

		dialog.show();
		renderProgress({ total: 0, done: 0, errors: 0, current_item: "", status: "starting" });

		// Kick off the sync
		frm.call({
			method: "sync_all_items",
			doc: frm.doc,
			args: scope
				? {
						brands: scope.brands,
						item_groups: scope.item_groups,
						include_item_group_children: scope.include_children,
				  }
				: {},
			freeze: false,
			callback: function(r) {
				if (r.message === 0 || r.message === undefined) {
					// sync_all_items returned 0 items — nothing to sync
					frappe.realtime.off("shopify_item_sync_progress");
					dialog.hide();
				}
			},
		}).fail(function () {
			frappe.realtime.off("shopify_item_sync_progress");
			dialog.hide();
		});
	},

	preview_items_to_sync(frm) {
		if (frm.is_dirty()) {
			frappe.msgprint(__("Save the store first. The preview uses the saved item selection."));
			return;
		}

		frappe.call({
			method: "fateh_shopify_connector.fateh_shopify_connector.item_selection.preview_eligible_items",
			args: { store_name: frm.doc.name },
			freeze: true,
			freeze_message: __("Counting items..."),
			callback(r) {
				if (r.exc || !r.message) return;
				const d = r.message;
				const esc = (v) => frappe.utils.escape_html(v);

				let notes = "";
				if (d.only_stock_without_selector) {
					notes += `<div class="alert alert-warning">${__(
						"'Only Stock Items' is ticked but nothing selects items. Add a brand, an item group, an item filter or 'Only Items Defined for This Company'. 'Only Stock Items' alone selects nothing."
					)}</div>`;
				} else if (!d.has_selector) {
					notes += `<div class="alert alert-info">${__(
						"No automatic selection is set. Only items with an enabled Shopify Stores row are included."
					)}</div>`;
				}
				if (d.count > 500) {
					notes += `<div class="alert alert-danger">${__(
						"This is a lot of products. Sync All Items creates them live in Shopify at roughly 1.5 seconds each. Narrow the selection first if that is not what you want."
					)}</div>`;
				}

				const criteria = d.criteria.length
					? `<ul>${d.criteria.map((c) => `<li>${esc(c)}</li>`).join("")}</ul>`
					: `<p class="text-muted">${__("None")}</p>`;

				const rows = d.items
					.map((it) => {
						const itemLink = `<a href="/app/item/${encodeURIComponent(it.item_code)}" target="_blank" rel="noopener">${esc(it.item_code)}</a>`;
						const shopify = it.shopify_url
							? `<a href="${esc(it.shopify_url)}" target="_blank" rel="noopener">${__("Open in Shopify")} &#8599;</a> <span class="text-muted small">${esc(it.shopify_product_id)}</span>`
							: `<span class="text-muted">${__("Not in Shopify yet")}</span>`;
						const action = it.shopify_url ? __("Update") : __("Create");
						return `<tr><td>${itemLink}</td><td>${esc(it.item_name)}</td><td>${action}</td><td>${shopify}</td></tr>`;
					})
					.join("");

				const table = d.items.length
					? `<table class="table table-bordered table-sm" style="margin-top:8px;">
							<thead><tr>
								<th>${__("Item")}</th><th>${__("Name")}</th><th>${__("On sync")}</th><th>${__("Shopify product")}</th>
							</tr></thead>
							<tbody>${rows}</tbody>
						</table>
						<p class="text-muted small">${
							d.count > d.shown
								? __("Showing {0} of {1}. Items already in Shopify are listed first.", [d.shown, d.count])
								: __("Showing all {0}. Items already in Shopify are listed first.", [d.count])
						}</p>`
					: "";

				frappe.msgprint({
					title: __("Items to Sync"),
					indicator: d.count ? "blue" : "orange",
					wide: true,
					message: `
						${notes}
						<p><b>${__("{0} item(s) would be pushed", [d.count])}</b>:
						${__("{0} already in Shopify (will be updated), {1} will be created", [d.linked_count, d.new_count])}
						<span class="text-muted">(${__("{0} with an enabled Shopify Stores row", [d.explicit_rows])})</span></p>
						${table}
						<p class="text-muted" style="margin-bottom:4px;">${__("Automatic selection (all must match)")}</p>
						${criteria}
					`,
				});
			},
		});
	},

	open_remove_items_dialog(frm) {
		const API = "fateh_shopify_connector.fateh_shopify_connector.removal";
		const store = frm.doc.name;
		const canDelete = frappe.user.has_role("System Manager");

		const dialog = new frappe.ui.Dialog({
			title: __("Remove Items from Shopify"),
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "intro",
					options: `<p class="text-muted">${__(
						"Affects every item that has a Shopify product linked to this store. That includes products that were only linked by SKU (Fetch Products & Map by SKU), not just products created by item sync."
					)}</p>`,
				},
				{
					fieldtype: "Select",
					fieldname: "mode",
					label: __("Action"),
					options: canDelete ? ["Archive", "Delete"] : ["Archive"],
					default: "Archive",
					reqd: 1,
					description: __(
						"Archive keeps the product in Shopify so you can restore it there. Delete is permanent."
					),
					change() {
						refresh_preview();
					},
				},
				{
					fieldtype: "Select",
					fieldname: "scope",
					label: __("Which items"),
					options: ["All linked items", "Only items no longer eligible"],
					default: "All linked items",
					reqd: 1,
					description: __(
						"'No longer eligible' = item disabled, its Shopify Stores row disabled, or no longer matching the store's item filters."
					),
					change() {
						refresh_preview();
					},
				},
				...shopify_scope_fields(() => refresh_preview()),
				{ fieldtype: "HTML", fieldname: "preview" },
				{
					fieldtype: "Data",
					fieldname: "confirm_text",
					label: __("Type the store name to confirm permanent deletion"),
					depends_on: "eval:doc.mode == 'Delete'",
					mandatory_depends_on: "eval:doc.mode == 'Delete'",
				},
			],
			primary_action_label: __("Remove"),
			primary_action(values) {
				frappe.call({
					method: `${API}.remove_items_from_store`,
					args: {
						store_name: store,
						mode: values.mode,
						scope: values.scope,
						confirm_text: values.confirm_text || "",
						brands: shopify_scope_from(values).brands,
						item_groups: shopify_scope_from(values).item_groups,
						include_item_group_children: shopify_scope_from(values).include_children,
					},
					freeze: true,
					freeze_message: __("Queuing removal..."),
					callback(r) {
						if (r.exc) return;
						dialog.hide();
						if (!r.message) return;

						frappe.show_alert({
							message: __("{0} queued for {1} items. Progress is in the Fateh Shopify Log.", [
								values.mode,
								r.message,
							]),
							indicator: "blue",
						});
						frappe.realtime.off("shopify_item_remove_progress");
						frappe.realtime.on("shopify_item_remove_progress", function (data) {
							if (data.store !== store || data.status !== "done") return;
							frappe.realtime.off("shopify_item_remove_progress");
							frappe.show_alert({
								message: __("{0} finished: {1} items, {2} errors", [
									data.mode,
									data.total,
									data.errors,
								]),
								indicator: data.errors > 0 ? "orange" : "green",
							});
							frm.reload_doc();
						});
					},
				});
			},
		});

		let previewToken = 0;
		function refresh_preview() {
			const token = ++previewToken;
			const values = dialog.get_values(true) || {};
			const wrapper = dialog.fields_dict.preview.$wrapper;
			wrapper.html(`<p class="text-muted">${__("Counting items...")}</p>`);

			frappe.call({
				method: `${API}.preview_store_removal`,
				args: {
					store_name: store,
					scope: values.scope || "All linked items",
					brands: shopify_scope_from(values).brands,
					item_groups: shopify_scope_from(values).item_groups,
					include_item_group_children: shopify_scope_from(values).include_children,
				},
				callback(r) {
					if (token !== previewToken || r.exc || !r.message) return;
					const { count, sample, limits } = r.message;
					const limitsHtml = (limits || []).map((c) => `<div>${frappe.utils.escape_html(c)}</div>`).join("");
					const deleting = values.mode === "Delete";
					const sampleHtml = sample.length
						? `<div class="text-muted small">${sample
								.map((c) => frappe.utils.escape_html(c))
								.join(", ")}${count > sample.length ? ", ..." : ""}</div>`
						: "";
					wrapper.html(`
						<div class="alert ${deleting ? "alert-danger" : "alert-warning"}" style="margin-top:8px;">
							<b>${__("{0} item(s) will be {1}", [
								count,
								deleting ? __("permanently deleted from Shopify") : __("archived in Shopify"),
							])}</b>
							${limitsHtml}
							${sampleHtml}
						</div>
					`);
				},
			});
		}

		dialog.show();
		refresh_preview();
	},

	set_naming_series_options(frm) {
		// Fetch and set naming series options for each doctype
		const doctypes = [
			{ doctype: "Sales Order", field: "sales_order_series" },
			{ doctype: "Delivery Note", field: "delivery_note_series" },
			{ doctype: "Sales Invoice", field: "sales_invoice_series" },
		];

		doctypes.forEach(function (item) {
			frappe.model.with_doctype(item.doctype, function () {
				let options = frappe
					.get_meta(item.doctype)
					.fields.find((df) => df.fieldname === "naming_series");
				if (options && options.options) {
					// Add empty option at the beginning for optional selection
					let series_list = options.options.split("\n").filter((s) => s.trim());
					frm.set_df_property(item.field, "options", [""].concat(series_list));
				}
			});
		});
	},
});

# Copyright (c) 2021, Frappe and contributors
# For license information, please see LICENSE

import frappe
from erpnext import get_default_company
from frappe import _
from frappe.model.document import Document
from frappe.utils import cstr, get_datetime, now


class EcommerceItem(Document):
	erpnext_item_code: str  # item_code in ERPNext
	integration: str  # name of integration
	integration_item_code: str  # unique id of product on integration
	variant_id: str  # unique id of product variant on integration
	has_variants: int  # is the product a template, i.e. does it have varients
	variant_of: str  # template id of ERPNext item
	sku: str  # SKU

	def validate(self):
		self.set_defaults()

	def before_insert(self):
		self.check_unique_constraints()

	def check_unique_constraints(self) -> None:
		filters = []

		unique_integration_item_code = {
			"integration": self.integration,
			"erpnext_item_code": self.erpnext_item_code,
			"integration_item_code": self.integration_item_code,
		}

		if self.variant_id:
			unique_integration_item_code.update({"variant_id": self.variant_id})

		filters.append(unique_integration_item_code)

		if self.sku:
			unique_sku = {"integration": self.integration, "sku": self.sku}
			# a SKU is unique per store: two Shopify stores may sell the same SKU
			if self.get("shopify_account"):
				unique_sku["shopify_account"] = self.shopify_account
			filters.append(unique_sku)

		for filter in filters:
			if frappe.db.exists("Ecommerce Item", filter):
				frappe.throw(_("Ecommerce Item already exists"), exc=frappe.DuplicateEntryError)

	def set_defaults(self):
		if not self.inventory_synced_on:
			# set to start of epoch time i.e. not synced
			self.inventory_synced_on = get_datetime("1970-01-01")


def is_synced(
	integration: str,
	integration_item_code: str,
	variant_id: str | None = None,
	sku: str | None = None,
	filters: dict | None = None,
) -> bool:
	"""Check if item is synced from integration.

	sku is optional. Use SKU alone with integration to check if it's synced.
	filters narrows the lookup further, e.g. to one store of an integration.
	E.g.
	        integration: shopify,
	        integration_item_code: TSHIRT
	"""
	filter = {"integration": integration, "integration_item_code": integration_item_code, **(filters or {})}

	if variant_id:
		filter.update({"variant_id": variant_id})

	item_exists = bool(frappe.db.exists("Ecommerce Item", filter))

	if not item_exists and sku:
		return _is_sku_synced(integration, sku, filters)
	return item_exists


def _is_sku_synced(integration: str, sku: str, filters: dict | None = None) -> bool:
	filter = {"integration": integration, "sku": sku, **(filters or {})}
	return bool(frappe.db.exists("Ecommerce Item", filter))


def get_erpnext_item_code(
	integration: str,
	integration_item_code: str,
	variant_id: str | None = None,
	has_variants: int | None = 0,
	filters: dict | None = None,
) -> str | None:
	filters = {"integration": integration, "integration_item_code": integration_item_code, **(filters or {})}
	if variant_id:
		filters.update({"variant_id": variant_id})
	elif has_variants:
		filters.update({"has_variants": 1})

	return frappe.db.get_value("Ecommerce Item", filters, fieldname="erpnext_item_code")


def get_erpnext_item(
	integration: str,
	integration_item_code: str,
	variant_id: str | None = None,
	sku: str | None = None,
	has_variants: int | None = 0,
	filters: dict | None = None,
):
	"""Get ERPNext item for specified ecommerce_item.

	Note: If variant_id is not specified then item is assumed to be single OR template.
	"""

	item_code = None
	if sku:
		item_code = frappe.db.get_value(
			"Ecommerce Item",
			{"sku": sku, "integration": integration, **(filters or {})},
			fieldname="erpnext_item_code",
		)
	if not item_code:
		item_code = get_erpnext_item_code(
			integration,
			integration_item_code,
			variant_id=variant_id,
			has_variants=has_variants,
			filters=filters,
		)

	if item_code:
		return frappe.get_doc("Item", item_code)


def create_ecommerce_item(
	integration: str,
	integration_item_code: str,
	item_dict: dict,
	variant_id: str | None = None,
	sku: str | None = None,
	variant_of: str | None = None,
	has_variants=0,
	ecommerce_item_fields: dict | None = None,
) -> None:
	"""Create Item in erpnext and link it with Ecommerce item doctype.

	item_dict contains fields necessary to populate Item doctype.
	ecommerce_item_fields are set on the Ecommerce Item and also narrow the "already synced"
	check, e.g. to one store of an integration.
	"""

	# SKU not allowed for template items
	sku = cstr(sku) if not has_variants else None

	# crete default item
	item = {
		"doctype": "Item",
		"is_stock_item": 1,
		"is_sales_item": 1,
		"item_defaults": [{"company": get_default_company()}],
	}

	item.update(item_dict)

	new_item = _upsert_item(item)

	# CitrusLeaf: re-sync updates an existing Ecommerce Item instead of skipping it
	ecommerce_item_values = {
		"integration": integration,
		"has_variants": has_variants,
		"variant_id": cstr(variant_id),
		"variant_of": cstr(variant_of),
		"sku": sku,
		"item_synced_on": now(),
		**(ecommerce_item_fields or {}),
	}
	existing = frappe.db.get_value(
		"Ecommerce Item",
		{"erpnext_item_code": new_item.name, "integration": integration, **(ecommerce_item_fields or {})},
		"name",
	)
	if existing:
		ecommerce_item = frappe.get_doc("Ecommerce Item", existing)
		ecommerce_item.update(ecommerce_item_values)
		ecommerce_item.save(ignore_permissions=True)
		return

	ecommerce_item = frappe.get_doc(
		{
			"doctype": "Ecommerce Item",
			"erpnext_item_code": new_item.name,
			"integration_item_code": integration_item_code,
			**ecommerce_item_values,
		}
	)
	ecommerce_item.insert()


def _upsert_item(item: dict):
	"""CitrusLeaf: update the Item if it already exists, otherwise insert it."""
	item_code = item.get("item_code")
	if item_code and frappe.db.exists("Item", item_code):
		existing_item = frappe.get_doc("Item", item_code)
		existing_item.update({k: v for k, v in item.items() if k not in ("item_code", "doctype")})
		existing_item.flags.from_integration = True
		existing_item.save(ignore_permissions=True)
		return existing_item

	new_item = frappe.get_doc(item)
	new_item.flags.from_integration = True
	new_item.insert(ignore_permissions=True, ignore_mandatory=True)
	return new_item

# """United Chemie TDS adjustments.

# ERPNext creates ``PurchaseTaxWithholding`` directly from Purchase Invoice
# validation, so this controller is invoked from the Purchase Invoice validate
# doc event rather than through ``override_doctype_class``.
# """

# import frappe
# from frappe.query_builder.functions import IfNull, Sum
# from frappe.utils import flt

# from erpnext.accounts.doctype.tax_withholding_entry.tax_withholding_entry import (
# 	PurchaseTaxWithholding,
# )


# DOCTYPE = "Tax Withholding Entry"


# class UnitedChemiePurchaseTaxWithholding(PurchaseTaxWithholding):
# 	def _get_unused_threshold(self, category):
# 		"""Return the remaining cumulative threshold for tax-on-excess TDS."""
# 		if not category.tax_on_excess_amount:
# 			return 0

# 		entry = frappe.qb.DocType(DOCTYPE)

# 		result = (
# 			frappe.qb.from_(entry)
# 			.select(Sum(entry.taxable_amount).as_("taxable_amount"))
# 			.where(entry.party_type == self.party_type)
# 			.where(entry.tax_withholding_category == category.name)
# 			.where(entry.company == self.doc.company)
# 			.where(entry.docstatus == 1)
# 			.where(entry.taxable_date.between(category.from_date, category.to_date))
# 			.where(
# 				(IfNull(entry.under_withheld_reason, "") == "Threshold Exemption")
# 				| ((entry.created_by_migration == 1) & (entry.withholding_amount > 0))
# 			)
# 		)

# 		if category.tax_id:
# 			result = result.where(entry.tax_id == category.tax_id)
# 		else:
# 			result = result.where(entry.party == self.party)

# 		rows = result.run(as_dict=True)
# 		used_threshold = rows[0].taxable_amount if rows else 0

# 		return max(0, flt(category.cumulative_threshold) - flt(used_threshold))


# def validate_purchase_invoice_tds(doc, method=None):
# 	"""Recalculate TDS with the United Chemie threshold implementation."""
# 	if doc.get("apply_tds") and not doc.get("override_tax_withholding_entries"):
# 		UnitedChemiePurchaseTaxWithholding(doc).on_validate()

import json
from collections import defaultdict

import frappe
from frappe import _, bold, qb, throw
from frappe.model.workflow import get_workflow_name
from frappe.query_builder import Criterion, DocType
from frappe.query_builder.custom import ConstantColumn
from frappe.query_builder.functions import Abs, Sum
from frappe.utils import (
	add_days,
	add_months,
	cint,
	comma_and,
	cstr,
	flt,
	fmt_money,
	formatdate,
	get_last_day,
	get_link_to_form,
	getdate,
	nowdate,
	parse_json,
	today,
)

import erpnext
from erpnext.accounts.party import (
	PURCHASE_TRANSACTION_TYPES,
	SALES_TRANSACTION_TYPES,
	get_party_account,
	get_party_account_currency,
	get_party_gle_currency,
	validate_party_frozen_disabled,
)
from erpnext.controllers.accounts_controller import AccountsController


class CustomAccountsController(AccountsController):
    def validate_company_linked_addresses(self):
        address_fields = []
        sales_doctypes = ("Quotation", "Sales Order", "Delivery Note", "Sales Invoice")
        purchase_doctypes = ("Purchase Order", "Purchase Receipt", "Purchase Invoice", "Supplier Quotation")

        if self.doctype in sales_doctypes:
            address_fields = ["dispatch_address_name", "company_address"]
        elif self.doctype in purchase_doctypes:
            address_fields = []

        if not address_fields:
            return

        # Determine if drop ship applies
        is_drop_ship = self.doctype in {
            "Purchase Order",
            "Purchase Invoice",
            "Sales Order",
            "Sales Invoice",
        } and self.is_drop_ship(self.items)

        for field in address_fields:
            address = self.get(field)

            if field == "dispatch_address_name" and is_drop_ship:
                continue

            if address and not frappe.db.exists(
                "Dynamic Link",
                {
                    "parent": address,
                    "parenttype": "Address",
                    "link_doctype": "Company",
                    "linkname": self.company,
                },
            ):
                frappe.throw(
                    ("{0} does not belong to the Company {1}.").format(
                        _(self.meta.get_label(field)), bold(self.company)
                    )
                )
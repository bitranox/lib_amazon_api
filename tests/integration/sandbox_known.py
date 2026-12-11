"""Static sandbox entries the hosted sandbox answers differently from Amazon's own model.

Read from a run of test_live_sandbox_static against the hosted sandbox (the NA host, or the host
of the region an entry's marketplace belongs to); each case is a strict ``xfail`` there, so a
case the sandbox starts to answer as the model says fails until it is taken off this list. A
spec sync that changes the entries changes the case ids: run the tests and update the list.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["NOT_SENT", "SANDBOX_DIFFERS"]

#: Entries never sent, with the reason.
NOT_SENT: Mapping[str, str] = MappingProxyType(
    {
        "application_2023_11_30:rotateApplicationClientSecret:400:0": "rotates the application's client secret; never sent from a test",
    }
)

_DENIED = (
    "the sandbox answers 403 Unauthorized 'Access to requested resource is denied.' (a role the "
    "sandbox application lacks, or a request the sandbox routes nowhere; the answer does not "
    "say which)"
)
_GRANTLESS_SCOPE = "Login with Amazon refuses the sandbox application's grantless token request for the notifications scope (400 invalid_scope)"
_NO_MATCH = "the sandbox matches no entry and answers 400 InvalidInput 'Could not match input arguments'"
_GENERIC_INVALID = "the sandbox answers 400 InvalidInput 'Invalid Input' instead of the entry's answer"
_INTERNAL = "the sandbox answers 500 InternalFailure 'We encountered an internal error'"
_SUCCESS_NOT_ERROR = "the sandbox answers 2xx (the answer of another entry) where the entry expects an error"


def _each(reason: str, *case_ids: str) -> dict[str, str]:
    return dict.fromkeys(case_ids, reason)


#: Entries the sandbox answers differently from the model, by case id, with what it answers instead.
SANDBOX_DIFFERS: Mapping[str, str] = MappingProxyType(
    {
        **_each(
            _DENIED,
            "aplus_content_2020_11_01:createMedia:200:0",
            "aplus_content_2020_11_01:createMedia:201:0",
            "aplus_content_2020_11_01:createMedia:201:1",
            "aplus_content_2020_11_01:createMedia:400:0",
            "aplus_content_2020_11_01:getMedia:200:0",
            "aplus_content_2020_11_01:getMedia:200:1",
            "aplus_content_2020_11_01:getMedia:200:2",
            "aplus_content_2020_11_01:getMedia:200:3",
            "aplus_content_2020_11_01:getMedia:200:4",
            "aplus_content_2020_11_01:getMedia:400:0",
            "aplus_content_2020_11_01:updateMedia:200:0",
            "aplus_content_2020_11_01:updateMedia:200:1",
            "aplus_content_2020_11_01:updateMedia:200:2",
            "aplus_content_2020_11_01:updateMedia:200:3",
            "aplus_content_2020_11_01:updateMedia:400:0",
            "delivery_shipment_invoice_2022_07_01:getInvoiceStatus:200:0",
            "finances_2024_06_19:listBalances:200:0",
            "finances_2024_06_19:listBalances:200:1",
            "finances_2024_06_19:listBalances:400:0",
            "finances_2024_06_19:listSummary:200:0",
            "finances_2024_06_19:listSummary:400:0",
            "listings_items_2021_08_01:searchListingsItems:400:0",
            "messaging_2026_04_20:listAutomationConfigurations:400:0",
            "messaging_v1:createDigitalAccessKey:201:0",
            "notifications_v1:getSubscription:200:0",
            "product_pricing_2022_05_01:getFeaturedOfferExpectedPriceBatch:200:0",
            "product_pricing_2022_05_01:getFeaturedOfferExpectedPriceBatch:400:0",
            "promotions_2025_12_01:searchPromotions:400:0",
            "seller_wallet_2024_03_01:deleteScheduleTransaction:200:0",
            "seller_wallet_2024_03_01:deleteScheduleTransaction:400:0",
            "seller_wallet_2024_03_01:deleteScheduleTransaction:403:0",
            "seller_wallet_2024_03_01:deleteScheduleTransaction:404:0",
            "seller_wallet_2024_03_01:deleteScheduleTransaction:408:0",
            "seller_wallet_2024_03_01:deleteScheduleTransaction:429:0",
            "seller_wallet_2024_03_01:deleteScheduleTransaction:500:0",
            "seller_wallet_2024_03_01:deleteScheduleTransaction:503:0",
            "seller_wallet_2024_03_01:getAccount:400:0",
            "seller_wallet_2024_03_01:getAccount:403:0",
            "seller_wallet_2024_03_01:getAccount:404:0",
            "seller_wallet_2024_03_01:getAccount:408:0",
            "seller_wallet_2024_03_01:getAccount:429:0",
            "seller_wallet_2024_03_01:getAccount:500:0",
            "seller_wallet_2024_03_01:getAccount:503:0",
            "seller_wallet_2024_03_01:getTransaction:400:0",
            "seller_wallet_2024_03_01:getTransaction:403:0",
            "seller_wallet_2024_03_01:getTransaction:404:0",
            "seller_wallet_2024_03_01:getTransaction:408:0",
            "seller_wallet_2024_03_01:getTransaction:429:0",
            "seller_wallet_2024_03_01:getTransaction:500:0",
            "seller_wallet_2024_03_01:getTransaction:503:0",
            "seller_wallet_2024_03_01:getTransferSchedule:400:0",
            "seller_wallet_2024_03_01:getTransferSchedule:403:0",
            "seller_wallet_2024_03_01:getTransferSchedule:404:0",
            "seller_wallet_2024_03_01:getTransferSchedule:408:0",
            "seller_wallet_2024_03_01:getTransferSchedule:429:0",
            "seller_wallet_2024_03_01:getTransferSchedule:500:0",
            "seller_wallet_2024_03_01:getTransferSchedule:503:0",
            "seller_wallet_2024_03_01:listAccountBalances:400:0",
            "seller_wallet_2024_03_01:listAccountBalances:403:0",
            "seller_wallet_2024_03_01:listAccountBalances:404:0",
            "seller_wallet_2024_03_01:listAccountBalances:408:0",
            "seller_wallet_2024_03_01:listAccountBalances:429:0",
            "seller_wallet_2024_03_01:listAccountBalances:500:0",
            "seller_wallet_2024_03_01:listAccountBalances:503:0",
            "seller_wallet_2024_03_01:listAccountTransactions:400:0",
            "seller_wallet_2024_03_01:listAccountTransactions:403:0",
            "seller_wallet_2024_03_01:listAccountTransactions:404:0",
            "seller_wallet_2024_03_01:listAccountTransactions:408:0",
            "seller_wallet_2024_03_01:listAccountTransactions:429:0",
            "seller_wallet_2024_03_01:listAccountTransactions:500:0",
            "seller_wallet_2024_03_01:listAccountTransactions:503:0",
            "seller_wallet_2024_03_01:listAccounts:200:0",
            "seller_wallet_2024_03_01:listAccounts:400:0",
            "seller_wallet_2024_03_01:listAccounts:403:0",
            "seller_wallet_2024_03_01:listAccounts:404:0",
            "seller_wallet_2024_03_01:listAccounts:408:0",
            "seller_wallet_2024_03_01:listAccounts:429:0",
            "seller_wallet_2024_03_01:listAccounts:500:0",
            "seller_wallet_2024_03_01:listAccounts:503:0",
            "seller_wallet_2024_03_01:listTransferSchedules:400:0",
            "seller_wallet_2024_03_01:listTransferSchedules:403:0",
            "seller_wallet_2024_03_01:listTransferSchedules:404:0",
            "seller_wallet_2024_03_01:listTransferSchedules:408:0",
            "seller_wallet_2024_03_01:listTransferSchedules:429:0",
            "seller_wallet_2024_03_01:listTransferSchedules:500:0",
            "seller_wallet_2024_03_01:listTransferSchedules:503:0",
            "seller_wallet_2024_03_01:updateTransferSchedule:400:0",
            "seller_wallet_2024_03_01:updateTransferSchedule:403:0",
            "seller_wallet_2024_03_01:updateTransferSchedule:404:0",
            "seller_wallet_2024_03_01:updateTransferSchedule:408:0",
            "seller_wallet_2024_03_01:updateTransferSchedule:429:0",
            "seller_wallet_2024_03_01:updateTransferSchedule:500:0",
            "seller_wallet_2024_03_01:updateTransferSchedule:503:0",
            "services_v1:assignAppointmentResources:403:0",
            "services_v1:cancelServiceJobByServiceJobId:403:0",
            "services_v1:cancelServiceJobByServiceJobId:403:1",
            "services_v1:completeServiceJobByServiceJobId:403:0",
            "shipping_v1:cancelShipment:403:0",
            "shipping_v1:getShipment:403:0",
            "tracking_2026_01_30:getShipmentTracking:200:0",
            "tracking_2026_01_30:getShipmentTracking:200:1",
            "tracking_2026_01_30:getShipmentTracking:200:10",
            "tracking_2026_01_30:getShipmentTracking:200:2",
            "tracking_2026_01_30:getShipmentTracking:200:3",
            "tracking_2026_01_30:getShipmentTracking:200:4",
            "tracking_2026_01_30:getShipmentTracking:200:5",
            "tracking_2026_01_30:getShipmentTracking:200:6",
            "tracking_2026_01_30:getShipmentTracking:200:7",
            "tracking_2026_01_30:getShipmentTracking:200:8",
            "tracking_2026_01_30:getShipmentTracking:200:9",
            "tracking_2026_01_30:getShipmentTracking:400:0",
            "tracking_2026_01_30:getShipmentTracking:400:1",
            "transfers_2024_06_01:getPaymentMethods:200:0",
            "transfers_2024_06_01:getPaymentMethods:400:0",
            "transfers_2024_06_01:listExpectedPayouts:400:0",
            "transfers_2024_06_01:listPayouts:400:0",
        ),
        **_each(
            _GRANTLESS_SCOPE,
            "notifications_v1:deleteDestination:200:0",
            "notifications_v1:deleteSubscriptionById:200:0",
            "notifications_v1:getDestination:200:0",
            "notifications_v1:getDestinations:200:0",
            "notifications_v1:getSubscriptionById:200:0",
        ),
        **_each(
            _NO_MATCH,
            "action_items_2026_06_01:dismissActionItem:400:0",
            "action_items_2026_06_01:dismissActionItem:409:0",
            "awd_2024_05_09:cancelInbound:400:0",
            "awd_2024_05_09:confirmInbound:400:0",
            "awd_2024_05_09:confirmOutbound:400:0",
            "awd_2024_05_09:confirmReplenishmentOrder:400:0",
            "awd_2024_05_09:getInbound:400:0",
            "awd_2024_05_09:getInboundShipment:400:0",
            "awd_2024_05_09:getInboundShipmentLabels:400:0",
            "awd_2024_05_09:getLabelPageTypes:400:0",
            "awd_2024_05_09:getOutbound:400:0",
            "awd_2024_05_09:getReplenishmentOrder:400:0",
            "awd_2024_05_09:updateInbound:204:0",
            "finances_2024_06_19:listTransactions:200:0",
            "finances_2024_06_19:listTransactions:400:0",
            "finances_v0:listFinancialEventGroups:200:0",
            "fulfillment_inbound_2024_03_20:createMarketplaceItemLabels:200:1",
            "fulfillment_inbound_2024_03_20:createMarketplaceItemLabels:400:0",
            "fulfillment_inbound_2024_03_20:generateSelfShipAppointmentSlots:201:0",
            "fulfillment_inbound_2024_03_20:generateSelfShipAppointmentSlots:400:0",
            "fulfillment_inbound_2024_03_20:generateShipmentContentUpdatePreviews:202:0",
            "fulfillment_inbound_2024_03_20:generateShipmentContentUpdatePreviews:400:0",
            "fulfillment_inbound_2024_03_20:generateTransportationOptions:202:0",
            "fulfillment_inbound_2024_03_20:generateTransportationOptions:400:0",
            "fulfillment_inbound_2024_03_20:listInboundPlanItems:400:0",
            "fulfillment_inbound_2024_03_20:listItemComplianceDetails:200:0",
            "fulfillment_inbound_2024_03_20:listPrepDetails:200:0",
            "fulfillment_inbound_2024_03_20:listShipmentItems:400:0",
            "fulfillment_inbound_2024_03_20:setPackingInformation:202:0",
            "fulfillment_inbound_2024_03_20:setPackingInformation:400:0",
            "fulfillment_inbound_2024_03_20:updateItemComplianceDetails:202:0",
            "fulfillment_inbound_2024_03_20:updateItemComplianceDetails:400:0",
            "invoices_2024_06_19:getInvoices:200:0",
            "invoices_2024_06_19:getInvoices:200:2",
            "invoices_2024_06_19:getInvoicesExports:200:0",
            "invoices_2024_06_19:getInvoicesExports:200:1",
            "messaging_v1:CreateWarranty:201:0",
            "orders_2026_01_01:searchOrders:200:0",
            "orders_2026_01_01:searchOrders:200:1",
            "orders_2026_01_01:searchOrders:200:2",
            "orders_v0:confirmShipment:204:0",
            "product_fees_v0:getMyFeesEstimates:200:0",
            "product_fees_v0:getMyFeesEstimates:400:0",
            "reports_2021_06_30:createReport:202:0",
            "reports_2021_06_30:createReport:400:0",
            "reports_2021_06_30:createReportSchedule:201:0",
            "services_v1:addAppointmentForServiceJobByServiceJobId:200:0",
            "services_v1:addAppointmentForServiceJobByServiceJobId:200:1",
            "services_v1:addAppointmentForServiceJobByServiceJobId:400:0",
            "services_v1:addAppointmentForServiceJobByServiceJobId:403:0",
            "services_v1:addAppointmentForServiceJobByServiceJobId:422:0",
            "services_v1:addAppointmentForServiceJobByServiceJobId:422:2",
            "services_v1:addAppointmentForServiceJobByServiceJobId:422:3",
            "services_v1:addAppointmentForServiceJobByServiceJobId:422:4",
            "services_v1:addAppointmentForServiceJobByServiceJobId:422:5",
            "services_v1:addAppointmentForServiceJobByServiceJobId:422:6",
            "services_v1:addAppointmentForServiceJobByServiceJobId:422:7",
            "services_v1:rescheduleAppointmentForServiceJobByServiceJobId:200:0",
            "services_v1:rescheduleAppointmentForServiceJobByServiceJobId:200:1",
            "services_v1:rescheduleAppointmentForServiceJobByServiceJobId:200:2",
            "services_v1:rescheduleAppointmentForServiceJobByServiceJobId:400:0",
            "services_v1:rescheduleAppointmentForServiceJobByServiceJobId:400:1",
            "services_v1:rescheduleAppointmentForServiceJobByServiceJobId:403:0",
            "services_v1:rescheduleAppointmentForServiceJobByServiceJobId:422:0",
            "services_v1:rescheduleAppointmentForServiceJobByServiceJobId:422:2",
            "services_v1:rescheduleAppointmentForServiceJobByServiceJobId:422:3",
            "services_v1:rescheduleAppointmentForServiceJobByServiceJobId:422:4",
            "services_v1:rescheduleAppointmentForServiceJobByServiceJobId:422:5",
            "services_v1:rescheduleAppointmentForServiceJobByServiceJobId:422:6",
            "services_v1:rescheduleAppointmentForServiceJobByServiceJobId:422:7",
            "services_v1:setAppointmentFulfillmentData:204:1",
            "services_v1:setAppointmentFulfillmentData:204:2",
            "services_v1:setAppointmentFulfillmentData:400:0",
            "services_v1:setAppointmentFulfillmentData:400:2",
            "services_v1:setAppointmentFulfillmentData:403:0",
            "services_v1:setAppointmentFulfillmentData:422:0",
            "services_v1:setAppointmentFulfillmentData:422:1",
            "services_v1:setAppointmentFulfillmentData:422:10",
            "services_v1:setAppointmentFulfillmentData:422:2",
            "services_v1:setAppointmentFulfillmentData:422:24",
            "services_v1:setAppointmentFulfillmentData:422:25",
            "services_v1:setAppointmentFulfillmentData:422:26",
            "services_v1:setAppointmentFulfillmentData:422:27",
            "services_v1:setAppointmentFulfillmentData:422:28",
            "services_v1:setAppointmentFulfillmentData:422:3",
            "services_v1:setAppointmentFulfillmentData:422:4",
            "services_v1:setAppointmentFulfillmentData:422:5",
            "services_v1:setAppointmentFulfillmentData:422:6",
            "services_v1:setAppointmentFulfillmentData:422:8",
            "services_v1:setAppointmentFulfillmentData:422:9",
            "transfers_2024_06_01:listPayouts:200:0",
            "vendor_invoices_v1:submitInvoices:202:0",
        ),
        **_each(
            _GENERIC_INVALID,
            "listings_restrictions_2021_08_01:getListingsRestrictions:400:0",
            "orders_v0:updateVerificationStatus:400:4",
            "orders_v0:updateVerificationStatus:400:5",
            "sellers_v1:getAccount:200:0",
            "services_v1:getServiceJobByServiceJobId:400:0",
            "services_v1:setAppointmentFulfillmentData:400:1",
            "services_v1:setAppointmentFulfillmentData:422:13",
            "services_v1:setAppointmentFulfillmentData:422:14",
            "services_v1:setAppointmentFulfillmentData:422:15",
            "services_v1:setAppointmentFulfillmentData:422:16",
            "services_v1:setAppointmentFulfillmentData:422:17",
            "services_v1:setAppointmentFulfillmentData:422:18",
            "services_v1:setAppointmentFulfillmentData:422:19",
            "services_v1:setAppointmentFulfillmentData:422:20",
            "services_v1:setAppointmentFulfillmentData:422:21",
            "services_v1:setAppointmentFulfillmentData:422:22",
            "services_v1:setAppointmentFulfillmentData:422:23",
            "shipping_v1:getAccount:200:0",
        ),
        **_each(
            _INTERNAL,
            "feeds_2021_06_30:cancelFeed:200:0",
            "reports_2021_06_30:cancelReport:200:0",
            "reports_2021_06_30:cancelReportSchedule:200:0",
            "shipping_v1:cancelShipment:401:0",
            "shipping_v1:cancelShipment:503:0",
            "shipping_v1:getShipment:401:0",
            "shipping_v1:getShipment:503:0",
        ),
        **_each(
            _SUCCESS_NOT_ERROR,
            "easy_ship_2022_03_23:listHandoverSlots:400:0",
            "easy_ship_2022_03_23:listHandoverSlots:400:1",
            "finances_invoices_2026_06_25:getInvoiceHeaders:400:0",
            "supply_sources_2020_07_01:getSupplySources:400:0",
        ),
        "catalog_items_2022_04_01:searchCatalogItems:400:0": (
            "the sandbox answers HTTP 400: InvalidInput: Missing or invalid request parameters: [marketplaceIds]"
        ),
        "customer_feedback_2024_06_01:getBrowseNodeReviewTopics:200:0": (
            "the answer differs from the canned response at $.topics.negativeTopics[0].subtopics[0].reviewSnippets[1] (and 5 more)"
        ),
        "customer_feedback_2024_06_01:getItemReviewTopics:200:0": (
            "the answer differs from the canned response at $.topics.negativeTopics[0].subtopics[0].reviewSnippets[1] (and 5 more)"
        ),
        "customer_feedback_2024_06_01:getItemReviewTrends:200:0": (
            "the canned answer contradicts its own model (a date that does not exist), so the client refuses the sandbox's identical answer"
        ),
        "finance_remittance_2026_03_17:getRemittance:400:0": (
            "the sandbox answers HTTP 400: InvalidInput: Missing or invalid request parameters: [marketplaceId]"
        ),
        "finance_remittance_2026_03_17:getRemittanceHeaders:400:0": (
            "the sandbox answers HTTP 400: InvalidInput: Missing or invalid request parameters: [marketplaceId]"
        ),
        "messaging_v1:getMessagingActionsForOrder:200:0": "the answer differs from the canned response at $._links.actions",
        "orders_2026_01_01:getOrder:200:2": "the answer differs from the canned response at $.order.orderItems[0].paymentApplication (and 3 more)",
        "promotions_2025_12_01:searchPromotions:200:0": "the answer differs from the canned response at $.pagination.nextToken",
        "supply_sources_2020_07_01:getSupplySource:200:0": (
            "the answer differs from the canned response at $.capabilities.outbound.deliveryChannel.operationalConfiguration.slotConfigsByDay (and 4 more)"
        ),
        "vendor_direct_fulfillment_orders_v1:submitAcknowledgement:202:0": "the answer differs from the canned response at $.payload.transactionId",
        "vendor_direct_fulfillment_shipping_v1:submitShipmentConfirmations:202:0": "the answer differs from the canned response at $.payload.transactionId",
        "vendor_orders_v1:getPurchaseOrders:200:0": (
            "the answer differs from the canned response at $.payload.orders[0].orderDetails.items[0].listPrice.amount ('346.27' -> '34366.27') (and 26 more)"
        ),
        "vendor_orders_v1:getPurchaseOrders:200:1": "the answer differs from the canned response at $.payload.orders[0].orderDetails (and 6 more)",
        "vendor_orders_v1:getPurchaseOrders:200:2": "the answer differs from the canned response at $.payload.orders[0].orderDetails.items (and 19 more)",
        "vendor_orders_v1:getPurchaseOrders:200:3": "the answer differs from the canned response at $.payload.orders (and 1 more)",
        "vendor_orders_v1:getPurchaseOrders:200:4": "the answer differs from the canned response at $.payload.orders (and 1 more)",
        "vendor_orders_v1:getPurchaseOrders:200:5": "the answer differs from the canned response at $.payload.orders[0].orderDetails.items (and 27 more)",
        "vendor_orders_v1:getPurchaseOrdersStatus:200:0": "the answer differs from the canned response at $.payload.ordersStatus (and 1 more)",
        "vendor_orders_v1:getPurchaseOrdersStatus:200:2": (
            "the answer differs from the canned response at "
            "$.payload.ordersStatus[0].purchaseOrderNumber ('TestPO2' -> 'mock-purchaseOrderNumber1') "
            "(and 1 more)"
        ),
        "vendor_orders_v1:submitAcknowledgement:202:0": "the answer differs from the canned response at $.payload.transactionId",
        "vendor_shipments_v1:SubmitShipmentConfirmations:202:0": "the answer differs from the canned response at $.payload.transactionId",
    }
)

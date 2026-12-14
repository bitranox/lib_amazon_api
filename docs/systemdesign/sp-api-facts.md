# SP-API facts the design rests on

This file records the Selling Partner API (SP-API) facts that the generator and the hand-written
transport depend on, each with its source and how it was established. Every entry carries one of
these tags:

- READ ON THE PAGE: stated in Amazon's developer documentation, quoted or paraphrased closely.
- READ IN A MODEL FILE: read from (or counted by a script over) a file in
  github.com/amzn/selling-partner-api-models.
- MEASURED: observed by calling Amazon's hosted sandbox through this library's integration tests
  (`tests/integration/`), or production through read-only calls (section 6, "Measured against
  production"; since 2026-12-14 also `tests/integration/test_live_production_readonly.py`), with
  the date of the run.
- READ IN A DEVELOPER REPORT: stated by another developer in a public issue or forum thread, not by
  Amazon; the thread is named.
- INFERRED: concluded from the sources named, not stated by Amazon.
- UNVERIFIED: no primary source found; what was tried is named.

## Sources

- Models repo: github.com/amzn/selling-partner-api-models, branch main, commit
  `d2f82d9afd02b18f3ba8ac9c4773b06a3475eb01` (committed 2026-12-02). Every model count below is
  from this commit.
- Developer docs, read 2026-12-10. `https://developer-docs.amazon.com/sp-api/...` answers HTTP 301
  to `https://developer-docs.amazon/sp-api/...` (the `.amazon` top-level domain, not a host without
  a TLD). Every docs page is also served as Markdown by appending `.md` to its path, and the site
  publishes an index at `https://developer-docs.amazon/sp-api/llms.txt` (490 `docs/` pages). The
  URLs below are the `.md` forms that were read; each page's `updatedAt` stamp is given.

## 1. Login with Amazon (LWA) tokens

Source: https://developer-docs.amazon/sp-api/docs/connecting-to-the-selling-partner-api.md
(updatedAt 2026-09-09), section "Step 1. Request a Login with Amazon access token". READ ON THE
PAGE unless marked.

- Token endpoint: `POST https://api.amazon.com/auth/o2/token`, body
  `application/x-www-form-urlencoded;charset=UTF-8`. One endpoint for every region (the page names
  no other).
- Parameters: `grant_type` (required), `refresh_token`, `scope`, `client_id` (required),
  `client_secret` (required).
- `grant_type=refresh_token` with `refresh_token`: for every operation that needs a selling
  partner's authorization (all operations that are not grantless). "If you include
  `refresh_token`, do not include scope."
- `grant_type=client_credentials` with `scope`: for grantless operations. Scopes listed on the page:
  - `sellingpartnerapi::notifications` (Notifications API)
  - `sellingpartnerapi::client_credential:rotation` (Application Management API)
  - `sellingpartnerapi::shipments:track` (Tracking API)
- Response fields: `access_token` (max 2048 bytes), `token_type` (`bearer`), `expires_in` (seconds),
  `refresh_token` (echoed). "An LWA access token expires one hour after it is issued"; the example
  response has `"expires_in":3600`.
- Grantless operations table, https://developer-docs.amazon/sp-api/docs/grantless-operations.md
  (updatedAt 2026-09-09): `createDestination`, `deleteDestination`, `deleteSubscriptionById`,
  `getDestination`, `getDestinations`, `getSubscriptionById`, `getShipmentTracking`,
  `getAuthorizationCode`, `rotateApplicationClientSecret`. "Grantless operations apply only to
  seller applications." The table is not consistent with the models (INFERRED, by comparing the
  table with the model files): `getAuthorizationCode` belongs to the Authorization API, whose
  model directory holds only a "This API has been removed" stub, and `deleteSubscriptionById` is
  listed under `/notifications/v2/...` while `notifications.json` only has `/notifications/v1/...`
  paths. Neither the models nor any other source states which operations are grantless: no model
  file has `securityDefinitions` or `security` (READ IN A MODEL FILE, 0 of 73 files), so the
  grantless list must be kept by hand.

### Request headers

Same page, "Step 3. Add headers to the URI". READ ON THE PAGE.

- `x-amz-access-token`: the LWA access token, or the Restricted Data Token for a restricted
  operation.
- `host`: the regional endpoint.
- `x-amz-date`: "The date and time of your request." Example value `20190430T123600Z`.
- `user-agent`: required on every request, at most 500 characters, at least app name, version and
  language, in the form `AppName/AppVersion (Language=LanguageName/Version; Platform=...)`, with
  backslash escapes for `\`, `/` in the name, `(` in the version, `=` in attribute names, `)` and
  `;` in attribute values.

## 2. AWS Signature Version 4 and IAM

- READ ON THE PAGE: the connect page's request example is introduced as "how to call the SP-API with
  a URI and headers but no signing information", and its header list (above) has no
  `Authorization` header and no AWS credentials.
- READ ON THE PAGE (searched): none of the 490 `docs/` pages listed in `llms.txt` contains
  "Signature Version 4", "SigV4" or "AWS signature"; IAM appears only for SQS, EventBridge, S3 media
  buckets and general credential hygiene, never for calling the SP-API.
- READ IN A MODEL FILE: commit `fcf32fdff627a28f6eaf431ffdbba339bbe01eea` (2023-09-29, "Java Auth
  and auth lib changes") in selling-partner-api-models deletes `AWSSigV4Signer.java`,
  `AWSAuthenticationCredentials*.java` and the README section "AWSSigV4Signer" from Amazon's own
  Java auth library. The Python auth client in `clients/sellingpartner-api-aa-python` at the
  pinned commit has no SigV4 or AWS code (grep for `sigv4|aws|iam`: no hit).
- INFERRED: SigV4 signing and IAM roles are not required for SP-API calls; requests carry only the
  LWA token (or RDT). The date it stopped being required is not stated on any page read; Amazon's
  own client dropped it on 2023-09-29. The exact effective date is UNVERIFIED (no announcement found
  in the release notes page or the deprecation schedule).

## 3. Restricted Data Tokens (RDT)

Sources: https://developer-docs.amazon/sp-api/docs/tokens-api.md (updatedAt 2026-09-09),
https://developer-docs.amazon/sp-api/docs/authorization-with-the-restricted-data-token.md
(updatedAt 2026-09-09), `models/tokens-api-model/tokens_2021-03-01.json`.

- READ IN A MODEL FILE: operation `createRestrictedDataToken`,
  `POST /tokens/2021-03-01/restrictedDataToken`, rate 1/s burst 10. Request body
  `restrictedResources` (required, "Maximum: 50") of `{method, path, dataElements}` plus optional
  `targetApplication` (delegation). `method` is one of GET, PUT, POST, DELETE. `path` may be
  concrete (`/orders/v0/orders/123-1234567-1234567`) or generic with a placeholder
  (`/mfn/v0/shipments/{shipmentId}`, an RDT for any shipment). `dataElements` (`buyerInfo`,
  `shippingAddress`, `buyerTaxInformation`) is required only for the Orders API `getOrder`,
  `getOrders`, `getOrderItems`. Response `restrictedDataToken` and `expiresIn` (seconds; the static
  sandbox examples return 3600).
- READ ON THE PAGE: an RDT "remains valid for one hour"
  (https://developer-docs.amazon/sp-api/docs/terminology.md and
  get-authorization-to-access-shipment-information-for-multiple-shipments.md).
- READ ON THE PAGE: the RDT goes in the `x-amz-access-token` header in place of the LWA access token;
  RDTs "cannot be used for standard SP-API calls".
- READ ON THE PAGE: full list of restricted operations (tokens-api.md, "List of restricted
  operations"). Mapped to model files by a script (READ IN A MODEL FILE):

| API (as the page names it) | Operation | Model file, method and path |
|---|---|---|
| Direct Fulfillment Orders API | getOrders, getOrder | vendorDirectFulfillmentOrdersV1.json, GET `/vendor/directFulfillment/orders/v1/purchaseOrders[/{purchaseOrderNumber}]` |
| Direct Fulfillment Orders API v2021-12-28 | getOrders, getOrder | vendorDirectFulfillmentOrders_2021-12-28.json, GET `/vendor/directFulfillment/orders/2021-12-28/purchaseOrders[/{purchaseOrderNumber}]` |
| Direct Fulfillment Shipping API | getShippingLabel, getShippingLabels, getPackingSlip, getPackingSlips, getCustomerInvoice, getCustomerInvoices | vendorDirectFulfillmentShippingV1.json, GET `/vendor/directFulfillment/shipping/v1/{shippingLabels,packingSlips,customerInvoices}[/{purchaseOrderNumber}]` |
| Direct Fulfillment Shipping API | createShippingLabels | not in any model file |
| Direct Fulfillment Shipping API v2021-12-28 | getShippingLabel, getCustomerInvoices, getCustomerInvoice, getPackingSlips, getPackingSlip | vendorDirectFulfillmentShipping_2021-12-28.json, GET `/vendor/directFulfillment/shipping/2021-12-28/...` |
| Easy Ship API v2022-03-23 | createScheduledPackageBulk | easyShip_2022-03-23.json, POST `/easyShip/2022-03-23/packages/bulk` |
| Merchant Fulfillment API | getShipment, cancelShipment, createShipment | merchantFulfillmentV0.json, GET/DELETE `/mfn/v0/shipments/{shipmentId}`, POST `/mfn/v0/shipments` |
| Merchant Fulfillment API | cancelShipmentOld | not in any model file (removed 2024-03-27 per the deprecation schedule) |
| Orders API | getOrders, getOrder, getOrderItems, getOrderRegulatedInfo, getOrderAddress, getOrderBuyerInfo, getOrderItemsBuyerInfo | ordersV0.json, GET `/orders/v0/orders`, `/orders/v0/orders/{orderId}` and its `orderItems`, `regulatedInfo`, `address`, `buyerInfo`, `orderItems/buyerInfo` |
| Reports API | getReportDocument | reports_2021-06-30.json, GET `/reports/2021-06-30/documents/{reportDocumentId}` (restricted report types only, per get-authorization-to-access-restricted-report-types.md) |
| Shipment Invoicing | getShipmentDetails | shipmentInvoicingV0.json, GET `/fba/outbound/brazil/v0/shipments/{shipmentId}` |
| Shipping API | getShipment | shipping.json, GET `/shipping/v1/shipments/{shipmentId}` |

- READ ON THE PAGE: "When calling the createRestrictedDataToken operation to get an RDT for the
  getReportDocument operation, the specified restricted resource can contain only a specific path,
  not a generic path."
  (https://developer-docs.amazon/sp-api/docs/get-authorization-to-access-restricted-report-types.md,
  updatedAt 2026-09-09). So the library requests the getReportDocument RDT for the concrete
  document path of each call, never for the `{reportDocumentId}` template, unlike every other
  restricted operation.
- READ IN A MODEL FILE: no model file marks an operation as restricted (only the Tokens model
  mentions RDTs), so the list above must be kept by hand.
- READ ON THE PAGE: Orders API v2026-01-01 returns PII without an RDT: "Accessing PII with the
  Orders API v2026-01-01 does not require a Restricted Data Token (RDT)."
  (https://developer-docs.amazon/sp-api/docs/access-orders-pii.md, updatedAt 2026-11-30). The
  restricted Orders operations above are all Orders v0, deprecated 2026-01-28 with removal on
  2027-03-27 (https://developer-docs.amazon/sp-api/docs/sp-api-deprecations.md).
- READ ON THE PAGE: a hosted sandbox call to a restricted operation needs an RDT obtained from the
  production environment (sp-api-sandbox.md).
- READ ON THE PAGE: restricted roles are requested in the developer profile and approved or denied
  by Amazon, with extra information on data use and security controls; the approved role is then
  selected on the application's registration page, and a new authorization (refresh token) is needed
  for it (roles-in-the-selling-partner-api.md, updatedAt 2026-11-17). Shipping address access needs
  Direct-to-Consumer Shipping (Restricted); buyer tax information needs Tax Invoicing or Tax
  Remittance (Restricted) (access-orders-pii.md, updatedAt 2026-11-30).
- READ IN A DEVELOPER REPORT (not Amazon's docs): the RDT refusal "Application does not have access
  to one or more requested data elements" appears when the developer profile lacks the restricted
  role, ticking the role on the application alone does not lift it, and one developer whose
  approved role still did not work fixed it with a new application registration
  (github.com/amzn/selling-partner-api-models issue 1945, 2022; github.com/jlevers/selling-partner-api
  issues 141 and 626).

## 4. Rate limits

### Model and header

Source: https://developer-docs.amazon/sp-api/docs/usage-plans-and-rate-limits.md (updatedAt
2026-09-09). READ ON THE PAGE.

- Token bucket per operation: tokens are added at the rate per second up to the burst; each request
  takes one; an empty bucket means throttling.
- Separate buckets per selling partner and application pair, and per regional account ("using the
  credentials from a different regional account" gets its own bucket). Grantless operations are not
  per selling partner. "Multiple usage plans can apply to an individual operation. Requests are rate
  limited by whichever threshold you reach first."
- Standard usage plans (static values) and dynamic usage plans (adjusted per selling partner from
  business metrics, not from request history).
- `x-amzn-RateLimit-Limit`: "specifies the operation's rate limits per account-application pair",
  is best effort, is sent only for HTTP 20x, 400 and 404, is absent for unauthorized or
  unauthenticated requests, and "doesn't include other usage plan rate limits". "You must not depend
  on this header being present."
- Header value: a number of requests per second as a string; the docs example is
  `x-amzn-RateLimit-Limit: 2.0` (https://developer-docs.amazon/sp-api/docs/response-format.md).
  READ IN A MODEL FILE: every model declares the header as `type: string`, "Your rate limit
  (requests per second) for this operation." (1302 declarations); on status 401, 410, 413, 415, 429,
  500 and 503 the declaration adds "the rate limit header is deprecated and no longer returned"
  (153 declarations). INFERRED: a 429 response carries no rate header, so the limiter cannot learn
  the rate from the throttled response itself.
- 429 handling: "A 429 is a retry-able status code. You can try again, but repeated throttled
  requests require a back-off strategy." Guidance on
  https://developer-docs.amazon/sp-api/docs/strategies-to-optimize-rate-limits-for-your-application-workloads.md:
  retry, exponential back-off with a maximum delay and a maximum number of retries, jitter. No page
  read mentions a `Retry-After` header.
- Sandbox: every hosted sandbox operation is limited to rate 5 per second, burst 15
  (sp-api-sandbox.md).

### Where rate and burst are stated

READ IN A MODEL FILE (script over all 394 operations; the rate table sits in the operation's
`description`, never in an `x-` extension):

| Form in the operation description                                                                                                                                                                                               | Operations |
|---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|------------|
| Two-column table: header `\| Rate (requests per second) \| Burst \|`, a separator row, then one row `\| <rate> \| <burst> \|`                                                                                                   | 307        |
| Same table with the placeholder row `\| n \| n \|` (fulfillmentInbound_2024-03-20.json: cancelSelfShipAppointment, getSelfShipAppointmentSlots, generateSelfShipAppointmentSlots, scheduleSelfShipAppointment, listPrepDetails) | 5          |
| Three-column table `\| Plan type \| Rate (requests per second) \| Burst \|` with rows `Default` 5 / 10 and `Selling partner specific` Variable / Variable (definitionsProductTypes_2020-09-01.json, both operations)            | 2          |
| No rate statement at all                                                                                                                                                                                                        | 80         |

- A regex that parses all 307 numeric rows:
  `\|\s*Rate \(requests per second\)\s*\|\s*Burst\s*\|\s*\n\|[-\s|:]+\|\s*\n\|\s*([0-9]*\.?[0-9]+)\s*\|\s*([0-9]+)\s*\|`.
  Pitfalls seen: the rate may lack a leading zero (`.5` in transfers_2024-06-01.json getPaymentMethods
  and sales.json getOrderMetrics), rates go down to `0.0056`, the heading before the table varies
  (`**Usage Plan:**` 304 times, `**Usage plan:**`, `Usage Plan:` without bold).
- Checked in every one of the 73 JSON files; examples: catalogItems_2022-04-01.json
  searchCatalogItems 2 / 2, listingsItems_2021-08-01.json getListingsItem 5 / 10, ordersV0.json
  getOrders 0.0167 / 20, tokens_2021-03-01.json createRestrictedDataToken 1 / 10,
  feeds_2021-06-30.json createFeed 0.0083 / 15.
- READ ON THE PAGE: 14 per-API rate-limit pages exist (`docs/<api>-rate-limits.md`, for A+ Content,
  Catalog Items, Customer Feedback, External Fulfillment, Feeds, Fulfillment Inbound, Fulfillment
  Outbound, Listings Items, Listings Restrictions, Orders, Product Type Definitions, Seller Wallet,
  Supply Sources, Vehicles). Their tables have either the columns `Operation | Rate limit per
  account-application pair | Burst (requests)` or `Operation | Rate limit per account-application
  pair | Rate limit per application | Burst (requests) | Additional details`. The second form names a
  second, application-wide limit (catalog-items-api-rate-limits.md: getCatalogItem 250 per
  application, searchCatalogItems 500 per application and "Keyword-based searches: 50 requests per
  application per second").
- Cross-check of models against those pages (script, matched by operationId and API version). The
  13, 44 and 41 below are recounted by a script over `scripts/generate/rates.py` (its override
  table) and the models; the 80 and 216 are the page comparison of milestone 1 (the pages are not
  kept in the repository) and add up with the rest to 394:
  - 80 operations: model and page agree.
  - 13 operations disagree; the page gives a higher rate or a different burst:
    catalogItemsV0 listCatalogCategories (model 1/2, page 1/1); fulfillmentInboundV0 getLabels
    (2/30 vs 5/30); fulfillmentInbound_2024-03-20 getShipment, listShipmentBoxes,
    listDeliveryWindowOptions, listTransportationOptions, getInboundOperationStatus (model rate 2,
    page 5) and updateItemComplianceDetails (2/6 vs 2/2); fulfillmentOutbound_2020-07-01
    deliveryOffers (5/30 vs 10/30); listingsItems_2021-08-01 getListingsItem and putListingsItem
    (model 5/10, page 5/5 plus 100 per application); both Product Type Definitions operations
    (the model's `Default` row 5/10, page 5/5 plus 100 per application).
  - 44 operations have no numeric rate in the model but one on a page: all 7 Customer Feedback,
    13 External Fulfillment (Inventory 1, Returns 2, Shipments 10, generateShipLabels at 1/5
    among them), the 5 `n | n` Fulfillment Inbound ones, 12 Seller Wallet, 6 Supply Sources and
    Vehicles getVehicles (20/5).
  - 41 operations have no rate anywhere that was read: actionItems (3), actionPlans (3), AWD
    replenishment orders (4), the 3 externalFulfillment sandbox-only operations
    (createSandboxLocation, createSandboxShipment, updateSandboxShipment), fbaInventory
    sandbox-only (3), financeRemittance (2), financesInvoices (2), fulfillmentOutbound_2020-07-01
    submitFulfillmentOrderStatusUpdate (the page lists it with `-`), fulfillmentOutbound_2026-07-04
    updateOrderStatus and updatePackage, InvoicesApiModel (10), messaging sendInvoice,
    messaging_2026-04-20 (4), tracking getShipmentTracking, vendorDirectFulfillmentSandboxData (2).
  - The other 216 operations have a model rate and no page entry.
- INFERRED: the model table is the documented default for the account-application bucket only;
  the pages can be newer than the models and add application-wide limits. A generator that reads
  rates only from the models gets a wrong or missing default for 98 of 394 operations (13 + 44 +
  41).

## 5. Endpoints and marketplace ids

### Production endpoints

Source: https://developer-docs.amazon/sp-api/docs/sp-api-endpoints.md (updatedAt 2026-09-09).
READ ON THE PAGE.

| Selling region                                                                                                                                                    | Endpoint                                  | AWS Region |
|-------------------------------------------------------------------------------------------------------------------------------------------------------------------|-------------------------------------------|------------|
| North America (Canada, US, Mexico, Brazil)                                                                                                                        | `https://sellingpartnerapi-na.amazon.com` | us-east-1  |
| Europe (Ireland, Spain, UK, France, Belgium, Netherlands, Germany, Italy, Sweden, South Africa, Poland, Saudi Arabia, Egypt, Turkey, United Arab Emirates, India) | `https://sellingpartnerapi-eu.amazon.com` | eu-west-1  |
| Far East (Singapore, Australia, Japan)                                                                                                                            | `https://sellingpartnerapi-fe.amazon.com` | us-west-2  |

### Sandbox endpoints

Source: https://developer-docs.amazon/sp-api/docs/sp-api-sandbox.md (updatedAt 2026-10-28),
"SP-API sandbox endpoints". READ ON THE PAGE.

| Selling region | Endpoint                                          | AWS Region |
|----------------|---------------------------------------------------|------------|
| North America  | `https://sandbox.sellingpartnerapi-na.amazon.com` | us-east-1  |
| Europe         | `https://sandbox.sellingpartnerapi-eu.amazon.com` | eu-west-1  |
| Far East       | `https://sandbox.sellingpartnerapi-fe.amazon.com` | us-west-2  |

The sandbox page's Europe row lists fewer countries than the production page: Ireland, Belgium, South
Africa and Saudi Arabia are missing. Whether those stores lack a sandbox is UNVERIFIED.

READ IN A MODEL FILE: the model `host` field is not a reliable region: 71 files say
`sellingpartnerapi-na.amazon.com`, shippingV2.json says `sellingpartnerapi-eu.amazon.com`,
vendorDirectFulfillmentSandboxData_2021-10-28.json says `sandbox.sellingpartnerapi-na.amazon.com`.
No file sets `basePath` other than `/` (data kiosk, reports) or not at all; every path is absolute.

### Marketplace ids

Source: https://developer-docs.amazon/sp-api/docs/store-identifiers.md (updatedAt 2026-10-23).
READ ON THE PAGE. Region column INFERRED from the endpoint table above.

| Country                  | Code | marketplaceId  | Region |
|--------------------------|------|----------------|--------|
| Canada                   | CA   | A2EUQ1WTGCTBG2 | NA     |
| United States of America | US   | ATVPDKIKX0DER  | NA     |
| Mexico                   | MX   | A1AM78C64UM0Y8 | NA     |
| Brazil                   | BR   | A2Q3Y263D00KWC | NA     |
| Ireland                  | IE   | A28R8C7NBKEWEA | EU     |
| Spain                    | ES   | A1RKKUPIHCS9HS | EU     |
| United Kingdom           | UK   | A1F83G8C2ARO7P | EU     |
| France                   | FR   | A13V1IB3VIYZZH | EU     |
| Belgium                  | BE   | AMEN7PMS3EDWL  | EU     |
| Netherlands              | NL   | A1805IZSGTT6HS | EU     |
| Germany                  | DE   | A1PA6795UKMFR9 | EU     |
| Italy                    | IT   | APJ6JRA9NG5V4  | EU     |
| Sweden                   | SE   | A2NODRKZP88ZB9 | EU     |
| South Africa             | ZA   | AE08WJ6YKNBMC  | EU     |
| Poland                   | PL   | A1C3SOZRARQ6R3 | EU     |
| Egypt                    | EG   | ARBP9OOSHTCHU  | EU     |
| Turkey                   | TR   | A33AVAJ2PDY3EV | EU     |
| Saudi Arabia             | SA   | A17E79C6D8DWNP | EU     |
| United Arab Emirates     | AE   | A2VIGQ35RCS4UG | EU     |
| India                    | IN   | A21TJRUUN4KGV  | EU     |
| Singapore                | SG   | A19VAU5U5O7RUS | FE     |
| Australia                | AU   | A39IBJ37TRP1C6 | FE     |
| Japan                    | JP   | A1VC38T7YXB528 | FE     |

The page uses `UK`, not the ISO code `GB`, for the United Kingdom.

## 6. Sandbox

Source: sp-api-sandbox.md (updatedAt 2026-10-28). READ ON THE PAGE unless marked.

- Two hosted sandboxes and one local one:
  - Static sandbox: pattern matching against `x-amzn-api-sandbox` `static` entries in the model
    (each entry `{"request": {"parameters": {...}}, "response": {...}}`); a request matching an
    entry's parameters gets that canned response. The call must still carry all required
    parameters.
  - Dynamic sandbox: requests go to a sandbox backend that answers from the request; an operation
    supports it when `"x-amzn-api-sandbox": {"dynamic": {}}` sits on the operation or on its path
    item (path level covers every operation of the path).
  - Sample AI sandbox: a local Node.js 22 server (github.com/amzn/selling-partner-api-samples,
    `local-ai-sandbox`) on `http://localhost:9001`, backed by Amazon Bedrock and needing AWS
    credentials. Not an Amazon-hosted endpoint.
- Sandbox-only operations carry `"x-amzn-api-sandbox-only": true` on the operation or path item and
  succeed only against a sandbox endpoint.
- Per-API support table on the page: Static for most APIs; Dynamic for External Fulfillment
  Inventory, Returns and Shipping, FBA Inventory, Fulfillment Outbound, Uploads, Vendor Direct
  Fulfillment Sandbox Test Data, Vendor Transaction Status, and the v2021-12-28 versions of Vendor
  Direct Fulfillment Orders, Shipping and Transaction Status; "AI" additionally for Catalog Items,
  External Fulfillment, FBA Inventory, Listings Items, Listings Restrictions, Orders, Product
  Pricing, Product Type Definitions, Reports.
- READ IN A MODEL FILE: 717 `static` entries and 67 `dynamic` markers across the models; 12
  `x-amzn-api-sandbox-only` markers (7 on path items, 5 on operations) in
  externalFulfillmentLocation, externalFulfillmentShipments, fbaInventory, fulfillmentOutbound
  2020-07-01 and 2026-07-04, notifications and vendorDirectFulfillmentSandboxData. Together they
  make 12 operations sandbox-only: createSandboxLocation, createSandboxShipment,
  updateSandboxShipment, createInventoryItem, deleteInventoryItem, addInventory,
  submitFulfillmentOrderStatusUpdate, updateOrderStatus, updatePackage (fulfillmentOutbound
  2026-07-04), sendTestNotification, generateOrderScenarios, getOrderScenarios.
- Credentials: https://developer-docs.amazon/sp-api/docs/onboarding-step-4-register-your-first-sandbox-application.md
  and onboarding-step-5-make-your-first-call-to-the-sp-api-sandbox.md (updatedAt 2026-09-09): a
  sandbox app is registered in the Solution Provider Portal with "Application type: Sandbox"; its
  "View sandbox credentials" gives client id and secret, and "Create Token" on the "Sandbox Testing"
  page gives a sandbox refresh token. The LWA exchange is the normal `refresh_token` grant against
  `https://api.amazon.com/auth/o2/token`; the sandbox call then uses the sandbox endpoint with
  `x-amz-access-token` and a `User-Agent`.
- UNVERIFIED: whether credentials of a production private (self-authorized) app are accepted by
  the sandbox endpoints. No page read says so either way.

### Measured against the hosted sandbox

MEASURED 2026-12-11 and 2026-12-12 with one sandbox application, through `tests/integration/`.
The application has no role settings: registering a sandbox application asks for its name, API
type and application type only. READ IN A MODEL FILE where marked.

- READ IN A MODEL FILE: the 717 `static` lists hold 953 entries over 298 operations.
- Region: most operations are served on all three sandbox hosts, and there an entry must go to the
  host of the region its marketplace id belongs to: the EU host answers an entry naming a US
  marketplace with 403 "Access to requested resource is denied." and the details "The marketplaces
  you provided are not valid for region." Entries that name no marketplace match on the NA host.
  Some operations are served on one host only (2026-12-12: every entry the NA host refused with
  403 was sent to all three hosts; the other two hosts answer every entry of these operations 403
  "Access to requested resource is denied." with empty details):
  - EU only: Seller Wallet 2024-03-01 getAccount, getTransaction, getTransferSchedule,
    listAccountBalances, listAccountTransactions, listAccounts, listTransferSchedules and
    updateTransferSchedule; Product Pricing 2022-05-01 getFeaturedOfferExpectedPriceBatch (its
    getCompetitiveSummary is answered on the NA host); Transfers 2024-06-01 getPaymentMethods, whose
    entry names the US store and which the EU host answers all the same (listPayouts and
    listExpectedPayouts are answered on the NA host).
  - NA only: the AWD 2024-05-09 and Invoices 2024-06-19 operations that were sent to all three.
  The tests keep the EU-only operations as `SANDBOX_HOSTS` in `tests/integration/sandbox_cases.py`;
  the NA-only ones need no entry there, as an entry that names no marketplace, or a US one, goes to
  the NA host anyway.
- 403 "Unauthorized / Access to requested resource is denied." with empty details has these
  measured causes, which the answer does not tell apart: the API is not served on that host (above);
  the entry names a marketplace id no store has (`INVALID_MARKETPLACE`, `invalid`, `INVALID`: all
  three hosts answer 403 where the entry expects 400, while another entry of the same operation is
  answered; Transfers 2024-06-01 2, Listings Items, Messaging 2026-04-20 and Promotions one each);
  and a grantless operation called with a seller's token (Tracking 2026-01-30 getShipmentTracking,
  13 entries; requested for its `sellingpartnerapi::shipments:track` scope, Login with Amazon
  refuses the token with 400 `invalid_scope`, as it does for the notifications scope; MEASURED
  2026-12-14: the production application gets the grantless token for the notifications,
  shipments:track and client_credential:rotation scopes, the sandbox hosts accept it, and with it
  all 13 entries are answered as the model says). For 32
  entries all three hosts answer 403 and the cause is unknown: A+ Content 2020-11-01 (all 15
  entries, createMedia, getMedia, updateMedia), Seller Wallet deleteScheduleTransaction 8, Finances
  2024-06-19 listBalances and listSummary 5, and one each in Delivery Shipment Invoice
  getInvoiceStatus, Messaging createDigitalAccessKey, Notifications getSubscription and Services
  cancelServiceJobByServiceJobId.
- Entries that expect a 401 or 403 are answered with the entry's errors where the operation is
  served (Services 3, Shipping v1 2, Seller Wallet on the EU host 8); the library raises
  `AuthenticationError` for them, carrying the status and Amazon's errors. Shipping v1's canned 403
  is the same text as the 403 above, so a match there shows only that the status and words agree.
- An entry names its body parameter `body`, not the parameter's own name. Many entries leave out
  required parameters; the request must still carry them (the page says so), and the sandbox
  matches on the parameters the entry names, so a filler value for the others is accepted.
- Error answers carry `"details": ""` where the canned errors leave `details` out.
- Of the 953 entries (each sent to the host the region rule above names), 524 are answered exactly
  as the model says, 221 differently, and 208 cannot be sent as written (181 leave out a required
  body or give one that does not fit the model, 26 break their own model's request rules, such as
  an enum value, a required field or a declared limit - two easyShip 400 examples send an empty
  marketplaceId against minLength 1 - and one is never sent). 234 of the 298 operations have at
  least one entry answered as the model says. The 221 differences:
  - 92 answer 400 InvalidInput "Could not match input arguments". Sent to all three hosts, each
    gets that answer on the host the rule picks and no host answers it as the entry says (72 get it
    on all three hosts, the other 20 a 403 elsewhere). 17 answer "Invalid Input", 23 answer 500
    InternalFailure (16 of them Seller Wallet entries that expect a 500 or 503), 8 Seller Wallet
    entries that expect 429 RequestThrottled get 429 QuotaExceeded, and 3 entries that expect an
    error get a 2xx answer.
  - 32 answer 403 on all three hosts for an unknown cause and 5 because they name an invalid
    marketplace id (above).
  - 18 entries of grantless operations fail before the call with the sandbox application's
    credentials (MEASURED 2026-12-14 with the production application's token instead: the 13
    Tracking entries are answered as the model says; of the 5 Notifications entries getDestinations
    answers an empty list, getDestination and deleteDestination 404 NotFound, getSubscriptionById
    and deleteSubscriptionById 403): Login with Amazon answers the
    `client_credentials` grant for the sandbox application with 400 `invalid_scope` (5
    Notifications operations, and Tracking getShipmentTracking's 13 entries).
  - 22 answer with other data than the canned response (vendor transaction ids gain a `mock-`
    prefix, review snippets and purchase orders differ) or another error message, and one with
    400 "Invalid input." where the entry expects an answer.
  - getItemReviewTrends (Customer Feedback 2024-06-01): the canned answer holds the date 2024-02-30,
    which its own model's `date` type refuses; the sandbox returns it as written.
- Dynamic sandbox (FBA Inventory, EU host): createInventoryItem, addInventory and
  getInventorySummaries work; deleteInventoryItem answers 400 InvalidInput "The availableQuantity
  and reservedQuantity should be 0 to allow deleting an inventory item", so an item given stock
  stays in the account.
- Documents: the sandbox's report document URLs are plain CloudFront URLs (server AmazonS3), not
  presigned S3 URLs. The answer has `Content-Type: text/plain` or `text/tab-separated-values` with
  no charset, `Accept-Ranges: bytes`, and a Range request answers 206 with `Content-Range`. A PUT to
  the URL that createFeedDocument returns answers 403. Production's presigned URLs: see below.

### Measured against production

MEASURED 2026-12-12 with read-only calls (the maintainer's go), one seller account on the EU
host, through the generated clients:

- An RDT for the path template `GET /orders/v0/orders/{orderId}/address` is issued (`expiresIn`
  3600, the token starts `Atz.sprdt|`), and the library's getOrderAddress with that template's RDT
  succeeds for a concrete order id. The application has no role for personal data, and the answer
  then holds the same fields with the RDT as without it (name, city, postal code, country code; no
  street).
- An RDT request that names `dataElements` the application has no role for answers HTTP 400
  `InvalidInput` "Application does not have access to one or more requested data elements:
  [buyerInfo, shippingAddress]" (getOrders with the default `data_elements`). A missing role
  arrives here as a 400, not as a 401 or 403. The bracketed list is not a reliable list of the
  refused elements: a later request for the same two elements answered `[shippingAddress]`, and a
  request for `buyerInfo` alone then answered `[buyerInfo]`.
- An issued RDT is no proof of access to the data. Later the same day an RDT with `buyerInfo` was
  issued for `/orders/v0/orders/{orderId}` but refused for `/orders/v0/orders`, three interleaved
  rounds alike, while `shippingAddress` stayed refused on both paths. getOrder, getOrderBuyerInfo
  and getOrderAddress of one merchant-fulfilled order then answered the same fields with the RDT as
  without it: `BuyerInfo` empty, the address without a street.
- Orders API v2026-01-01 searchOrders with `includedData` BUYER and RECIPIENT, for an application
  without a restricted role: no `buyer` fields at all, and `recipient.deliveryAddress` holds only
  city, postal code, country code, state or region and address type (no name, no street).
- An RDT for `GET /reports/2021-06-30/documents/{reportDocumentId}` answers 400 `InvalidInput`
  "Invalid or unsupported document ID found", for the template AND for the concrete path of a
  settlement report document (`GET_V2_SETTLEMENT_REPORT_DATA_FLAT_FILE`, a type that is not
  restricted). The template answer agrees with Amazon's page (section 3): getReportDocument takes
  only a specific path. The library therefore asks for the concrete path and, on exactly this 400,
  sends getReportDocument with the access token and logs a WARNING. What the Tokens API answers for
  the concrete path of a RESTRICTED report type, with and without the role, is UNVERIFIED: that
  needs a restricted report and the role for it.
- Report document URLs (settlement reports, flat file and XML) are presigned S3 URLs
  (`X-Amz-Signature`, server AmazonS3, no `compressionAlgorithm`). They answer `Content-Type:
  text/plain; charset=UTF-8`, `Accept-Ranges: bytes`, and a Range request answers 206 with a
  matching `Content-Range`. Other report types' charsets are UNVERIFIED.

MEASURED 2026-12-14, through `tests/integration/test_live_production_readonly.py`, one seller
account on the EU host:

- getMarketplaceParticipations lists, beside the Amazon stores (domain `www.amazon.<tld>`),
  marketplaces named "Non-Amazon DE", "Non-Amazon FR", "Non-Amazon IT", "Non-Amazon ES" and
  "Non-Amazon UK", each participating, with the country and currency of its store but an id of its
  own (`A38D8NSA03LJTC` for DE, `A1ZFFQZ3HTUKT9` FR, `A62U237T8HV6N` IT, `AFQLKURYRPEL8` ES,
  `AZMDEXL2RVFNN` UK) and a domain under `stores.amazon.<tld>`. None of these ids is on Amazon's
  marketplace id page (section 5). getOrders accepts them in `MarketplaceIds`. The library's
  table holds them under the codes `DE-NONAMAZON`, `FR-NONAMAZON`, `IT-NONAMAZON`, `ES-NONAMAZON`
  and `UK-NONAMAZON`; whether every seller has the same ids is UNVERIFIED (one account seen, and
  no Amazon page or other source found names them).
- On the same account Amazon reports `hasSuspendedListings` true for every Amazon store but
  amazon.de, and false for the Non-Amazon marketplaces.
- Listings Items 2021-08-01 needs the seller id (merchant token), and no operation answers it for
  the seller: Sellers getAccount has no such field. An "account identifier" copied from Seller
  Central's account details page (same shape: 14 characters, beginning with `A`) was refused by
  searchListingsItems with HTTP 400 `InvalidInput` "Invalid 'sellerId' provided". The `SellerId`
  that Product Pricing v0 getItemOffers shows on an offer of the seller was accepted; on that
  account `MyOffer` was absent (not `true`) on the seller's own offers, so it identified nothing.
- patchListingsItem with `mode=VALIDATION_PREVIEW`, replacing `fulfillment_availability` of an own
  listing with quantity 0, answered status `VALID` with no issues, and getListingsItem afterwards
  showed the quantity unchanged. putListingsItem with `mode=VALIDATION_PREVIEW`, an offer-only
  submission (`LISTING_OFFER_ONLY`) under a new SKU with quantity 0, answered `VALID` with no
  issues, and getListingsItem for that SKU answered 404 afterwards: a preview saves nothing.

## 7. The models repository

All counts READ IN A MODEL FILE, produced by scripts over the clone at
`d2f82d9afd02b18f3ba8ac9c4773b06a3475eb01`; operations are path x HTTP method pairs.

### Totals

- 57 directories under `models/`, 77 files: 73 JSON models and 4 Markdown stubs whose text begins
  "This API has been removed." (authorization.md, fbaSmallandLight.md, feeds_2020-09-04.md,
  reports_2020-09-04.md). Two directories (authorization-api-model,
  fba-small-and-light-api-model) hold only a stub, so 55 directories carry at least one model.
- All 73 JSON files are Swagger 2.0 (`"swagger": "2.0"`); none is OpenAPI 3.
- 331 paths, 394 operations, 2704 definitions.
- A directory is not one API: external-fulfillment holds four APIs (Inventory, Location, Returns,
  Shipments), finances-api-model four (Finances v0, Finances 2024-06-19, Transfers, Invoices
  2026-06-25), messaging-api-model two (Messaging v1, Messaging Automations 2026-04-20), and the two
  fulfillment-outbound versions use different path roots (`/fba/outbound/2020-07-01` and
  `/fulfillment/outbound/2026-07-04`). File names do not follow one pattern
  (`appIntegrations-2024-04-01.json`, `InvoicesApiModel_2024-06-19.json`,
  `deliveryShipmentInvoiceV2022-07-01.json`, `fbaInbound.json`); `info.version` gives the version.
- Several versions of one API side by side: catalog-items (v0, 2020-12-01, 2022-04-01),
  finances (v0, 2024-06-19), fulfillment-inbound (v0, 2024-03-20), fulfillment-outbound
  (2020-07-01, 2026-07-04), listings-items (2020-09-01, 2021-08-01), orders (v0, 2026-01-01),
  product-pricing (v0, 2022-05-01), shipping (v1, v2), vendor-direct-fulfillment orders, shipping
  and transactions (v1, 2021-12-28).

### Per file

| Directory                                             | File                                                | info.title                                                                     | info.version | swagger | paths | operations | definitions |
|-------------------------------------------------------|-----------------------------------------------------|--------------------------------------------------------------------------------|--------------|---------|-------|------------|-------------|
| action-items-api-model                                | actionItems_2026-06-01.json                         | The Selling Partner API for Action Items                                       | 2026-06-01   | 2.0     | 3     | 3          | 32          |
| action-plans-api-model                                | actionPlans_2026-06-01.json                         | The Selling Partner API for Action Plans                                       | 2026-06-01   | 2.0     | 2     | 3          | 36          |
| amazon-warehousing-and-distribution-model             | awd_2024-05-09.json                                 | The Selling Partner API for Amazon Warehousing and Distribution                | 2024-05-09   | 2.0     | 17    | 21         | 78          |
| aplus-content-api-model                               | aplusContent_2020-11-01.json                        | Selling Partner API for A+ Content Management                                  | 2020-11-01   | 2.0     | 9     | 13         | 153         |
| application-integrations-api-model                    | appIntegrations-2024-04-01.json                     | The Selling Partner API for third party application integrations.              | 2024-04-01   | 2.0     | 3     | 3          | 7           |
| application-management-api-model                      | application_2023-11-30.json                         | Selling Partner API for Application Management                                 | 2023-11-30   | 2.0     | 1     | 1          | 2           |
| authorization-api-model                               | authorization.md                                    | (stub: "This API has been removed.")                                           | -            | -       | 0     | 0          | 0           |
| catalog-items-api-model                               | catalogItemsV0.json                                 | Selling Partner API for Catalog Items                                          | v0           | 2.0     | 1     | 1          | 5           |
| catalog-items-api-model                               | catalogItems_2020-12-01.json                        | Selling Partner API for Catalog Items                                          | 2020-12-01   | 2.0     | 2     | 2          | 27          |
| catalog-items-api-model                               | catalogItems_2022-04-01.json                        | Selling Partner API for Catalog Items                                          | 2022-04-01   | 2.0     | 2     | 2          | 40          |
| customer-feedback-api-model                           | customerFeedback_2024-06-01.json                    | The Selling Partner API for CustomerFeedback                                   | 2024-06-01   | 2.0     | 7     | 7          | 39          |
| data-kiosk-api-model                                  | dataKiosk_2023-11-15.json                           | Selling Partner API for Data Kiosk                                             | 2023-11-15   | 2.0     | 3     | 5          | 8           |
| delivery-by-amazon                                    | deliveryShipmentInvoiceV2022-07-01.json             | Selling Partner API for Delivery Shipment Invoicing                            | 2022-07-01   | 2.0     | 2     | 2          | 10          |
| easy-ship-model                                       | easyShip_2022-03-23.json                            | Selling Partner API for Easy Ship                                              | 2022-03-23   | 2.0     | 3     | 5          | 41          |
| external-fulfillment                                  | externalFulfillmentInventory_2024-09-11.json        | The Selling Partner API for External Fulfillment Inventory Management          | 2024-09-11   | 2.0     | 1     | 1          | 15          |
| external-fulfillment                                  | externalFulfillmentLocation_2026-07-30.json         | The Selling Partner API for Amazon External Fulfillment Location Management    | 2026-07-30   | 2.0     | 1     | 1          | 6           |
| external-fulfillment                                  | externalFulfillmentReturns_2024-09-11.json          | The Selling Partner API for Amazon External Fulfillment Return Item Processing | 2024-09-11   | 2.0     | 2     | 2          | 13          |
| external-fulfillment                                  | externalFulfillmentShipments_2024-09-11.json        | The Selling Partner API for Amazon External Fulfillment Shipments Processing   | 2024-09-11   | 2.0     | 7     | 12         | 80          |
| fba-inbound-eligibility-api-model                     | fbaInbound.json                                     | Selling Partner API for FBA Inbound Eligibilty                                 | v1           | 2.0     | 1     | 1          | 4           |
| fba-inventory-api-model                               | fbaInventory.json                                   | Selling Partner API for FBA Inventory                                          | v1           | 2.0     | 4     | 4          | 20          |
| fba-small-and-light-api-model                         | fbaSmallandLight.md                                 | (stub: "This API has been removed.")                                           | -            | -       | 0     | 0          | 0           |
| feeds-api-model                                       | feeds_2020-09-04.md                                 | (stub: "This API has been removed.")                                           | -            | -       | 0     | 0          | 0           |
| feeds-api-model                                       | feeds_2021-06-30.json                               | Selling Partner API for Feeds                                                  | 2021-06-30   | 2.0     | 4     | 6          | 11          |
| finance-remittance-api-model                          | financeRemittance-2026-03-17.json                   | The Selling Partner API for Finance Remittance                                 | 2026-03-17   | 2.0     | 2     | 2          | 12          |
| finances-api-model                                    | financesInvoices_2026-06-25.json                    | The Selling Partner API for Invoices                                           | 2026-06-25   | 2.0     | 2     | 2          | 17          |
| finances-api-model                                    | financesV0.json                                     | Selling Partner API for Finances                                               | v0           | 2.0     | 4     | 4          | 97          |
| finances-api-model                                    | finances_2024-06-19.json                            | The Selling Partner API for Finances                                           | 2024-06-19   | 2.0     | 3     | 3          | 33          |
| finances-api-model                                    | transfers_2024-06-01.json                           | The Selling Partner API for Transfers.                                         | 2024-06-01   | 2.0     | 3     | 4          | 29          |
| fulfillment-inbound-api-model                         | fulfillmentInboundV0.json                           | Selling Partner API for Fulfillment Inbound                                    | v0           | 2.0     | 6     | 6          | 44          |
| fulfillment-inbound-api-model                         | fulfillmentInbound_2024-03-20.json                  | The Selling Partner API for FBA inbound operations.                            | 2024-03-20   | 2.0     | 36    | 45         | 140         |
| fulfillment-outbound-api-model                        | fulfillmentOutbound_2020-07-01.json                 | Selling Partner APIs for Fulfillment Outbound                                  | 2020-07-01   | 2.0     | 13    | 14         | 119         |
| fulfillment-outbound-api-model                        | fulfillmentOutbound_2026-07-04.json                 | The Selling Partner API for Fulfillment Outbound                               | 2026-07-04   | 2.0     | 9     | 9          | 94          |
| invoices-api-model                                    | InvoicesApiModel_2024-06-19.json                    | The Selling Partner API for Invoices.                                          | 2024-06-19   | 2.0     | 8     | 10         | 25          |
| listings-items-api-model                              | listingsItems_2020-09-01.json                       | Selling Partner API for Listings Items                                         | 2020-09-01   | 2.0     | 1     | 3          | 7           |
| listings-items-api-model                              | listingsItems_2021-08-01.json                       | Selling Partner API for Listings Items                                         | 2021-08-01   | 2.0     | 2     | 5          | 37          |
| listings-restrictions-api-model                       | listingsRestrictions_2021-08-01.json                | Selling Partner API for Listings Restrictions                                  | 2021-08-01   | 2.0     | 1     | 1          | 6           |
| merchant-fulfillment-api-model                        | merchantFulfillmentV0.json                          | Selling Partner API for Merchant Fulfillment                                   | v0           | 2.0     | 4     | 5          | 105         |
| messaging-api-model                                   | messaging.json                                      | Selling Partner API for Messaging                                              | v1           | 2.0     | 11    | 11         | 28          |
| messaging-api-model                                   | messaging_2026-04-20.json                           | The Selling Partner API for Messaging Automations                              | 2026-04-20   | 2.0     | 2     | 4          | 13          |
| notifications-api-model                               | notifications.json                                  | Selling Partner API for Notifications                                          | v1           | 2.0     | 6     | 10         | 38          |
| orders-api-model                                      | ordersV0.json                                       | Selling Partner API for Orders                                                 | v0           | 2.0     | 9     | 10         | 88          |
| orders-api-model                                      | orders_2026-01-01.json                              | The Selling Partner API for Orders                                             | 2026-01-01   | 2.0     | 2     | 2          | 75          |
| product-fees-api-model                                | productFeesV0.json                                  | Selling Partner API for Product Fees                                           | v0           | 2.0     | 3     | 3          | 24          |
| product-pricing-api-model                             | productPricingV0.json                               | Selling Partner API for Pricing                                                | v0           | 2.0     | 6     | 6          | 72          |
| product-pricing-api-model                             | productPricing_2022-05-01.json                      | Selling Partner API for Pricing                                                | 2022-05-01   | 2.0     | 2     | 2          | 64          |
| product-type-definitions-api-model                    | definitionsProductTypes_2020-09-01.json             | Selling Partner API for Product Type Definitions                               | 2020-09-01   | 2.0     | 2     | 2          | 8           |
| promotions-api-model                                  | promotions_2025-12-01.json                          | The Selling Partner API for Promotions                                         | 2025-12-01   | 2.0     | 3     | 3          | 41          |
| replenishment-api-model                               | replenishment-2022-11-07.json                       | Selling Partner API for Replenishment                                          | 2022-11-07   | 2.0     | 3     | 3          | 42          |
| reports-api-model                                     | reports_2020-09-04.md                               | (stub: "This API has been removed.")                                           | -            | -       | 0     | 0          | 0           |
| reports-api-model                                     | reports_2021-06-30.json                             | Selling Partner API for Reports                                                | 2021-06-30   | 2.0     | 5     | 9          | 13          |
| sales-api-model                                       | sales.json                                          | Selling Partner API for Sales                                                  | v1           | 2.0     | 1     | 1          | 7           |
| seller-wallet-api-model                               | sellerWallet_2024-03-01.json                        | The Selling Partner API for Amazon Seller Wallet Open Banking API              | 2024-03-01   | 2.0     | 8     | 12         | 41          |
| sellers-api-model                                     | sellers.json                                        | The Selling Partner API for Sellers                                            | v1           | 2.0     | 2     | 2          | 12          |
| services-api-model                                    | services.json                                       | Selling Partner API for Services                                               | v1           | 2.0     | 16    | 17         | 75          |
| shipment-invoicing-api-model                          | shipmentInvoicingV0.json                            | Selling Partner API for Shipment Invoicing                                     | v0           | 2.0     | 3     | 3          | 25          |
| shipping-api-model                                    | shipping.json                                       | Selling Partner API for Shipping                                               | v1           | 2.0     | 9     | 9          | 64          |
| shipping-api-model                                    | shippingV2.json                                     | Amazon Shipping API                                                            | v2           | 2.0     | 19    | 20         | 188         |
| solicitations-api-model                               | solicitations.json                                  | Selling Partner API for Solicitations                                          | v1           | 2.0     | 2     | 2          | 9           |
| supply-sources-api-model                              | supplySources_2020-07-01.json                       | Selling Partner API for Supply Sources                                         | 2020-07-01   | 2.0     | 3     | 6          | 42          |
| support-api-model                                     | support_2025-02-01.json                             | The Selling Partner API for Support                                            | 2025-02-01   | 2.0     | 3     | 3          | 16          |
| tokens-api-model                                      | tokens_2021-03-01.json                              | Selling Partner API for Tokens                                                 | 2021-03-01   | 2.0     | 1     | 1          | 5           |
| tracking-api-model                                    | tracking_2026-01-30.json                            | The Selling Partner API for tracking services provided by Amazon.              | 2026-01-30   | 2.0     | 1     | 1          | 13          |
| uploads-api-model                                     | uploads_2020-11-01.json                             | Selling Partner API for Uploads                                                | 2020-11-01   | 2.0     | 1     | 1          | 4           |
| vehicles-api-model                                    | vehicles_2024-11-01.json                            | The Selling Partner API for Automotive.                                        | 2024-11-01   | 2.0     | 1     | 1          | 13          |
| vendor-direct-fulfillment-inventory-api-model         | vendorDirectFulfillmentInventoryV1.json             | Selling Partner API for Direct Fulfillment Inventory Updates                   | v1           | 2.0     | 1     | 1          | 9           |
| vendor-direct-fulfillment-orders-api-model            | vendorDirectFulfillmentOrdersV1.json                | Selling Partner API for Direct Fulfillment Orders                              | v1           | 2.0     | 3     | 3          | 27          |
| vendor-direct-fulfillment-orders-api-model            | vendorDirectFulfillmentOrders_2021-12-28.json       | Selling Partner API for Direct Fulfillment Orders                              | 2021-12-28   | 2.0     | 3     | 3          | 27          |
| vendor-direct-fulfillment-payments-api-model          | vendorDirectFulfillmentPaymentsV1.json              | Selling Partner API for Direct Fulfillment Payments                            | v1           | 2.0     | 1     | 1          | 18          |
| vendor-direct-fulfillment-sandbox-test-data-api-model | vendorDirectFulfillmentSandboxData_2021-10-28.json  | Selling Partner API for Vendor Direct Fulfillment Sandbox Test Data            | 2021-10-28   | 2.0     | 2     | 2          | 12          |
| vendor-direct-fulfillment-shipping-api-model          | vendorDirectFulfillmentShippingV1.json              | Selling Partner API for Direct Fulfillment Shipping                            | v1           | 2.0     | 8     | 9          | 38          |
| vendor-direct-fulfillment-shipping-api-model          | vendorDirectFulfillmentShipping_2021-12-28.json     | Selling Partner API for Direct Fulfillment Shipping                            | 2021-12-28   | 2.0     | 9     | 11         | 39          |
| vendor-direct-fulfillment-transactions-api-model      | vendorDirectFulfillmentTransactionsV1.json          | Selling Partner API for Direct Fulfillment Transaction Status                  | v1           | 2.0     | 1     | 1          | 5           |
| vendor-direct-fulfillment-transactions-api-model      | vendorDirectFulfillmentTransactions_2021-12-28.json | Selling Partner API for Direct Fulfillment Transaction Status                  | 2021-12-28   | 2.0     | 1     | 1          | 4           |
| vendor-invoices-api-model                             | vendorInvoices.json                                 | Selling Partner API for Retail Procurement Payments                            | v1           | 2.0     | 1     | 1          | 23          |
| vendor-orders-api-model                               | vendorOrders.json                                   | Selling Partner API for Retail Procurement Orders                              | v1           | 2.0     | 4     | 4          | 30          |
| vendor-shipments-api-model                            | vendorShipments.json                                | Selling Partner API for Retail Procurement Shipments                           | v1           | 2.0     | 3     | 4          | 55          |
| vendor-transaction-status-api-model                   | vendorTransactionStatus.json                        | Selling Partner API for Retail Procurement Transaction Status                  | v1           | 2.0     | 1     | 1          | 5           |

### `schemas/`

- `schemas/feeds/` 5 JSON files (3 with `$schema` draft-07, 2 examples without), `schemas/notifications/`
  26 (draft-07; 5 with the `#` form of the URI, 21 without), `schemas/reports/` 22 (draft-07): JSON
  Schema, not Swagger. They describe feed payloads, notification payloads and report documents.
- `schemas/data-kiosk/` 4 GraphQL schema files (`.graphql`): Data Kiosk queries are GraphQL text
  sent through `dataKiosk_2023-11-15.json`; the Swagger model does not type the query or its
  result.

### Constructs a generator must handle

| Construct | Count and where |
|---|---|
| `allOf` | 31 (aplusContent 14, productPricingV0 6, promotions 5, productPricing_2022-05-01 3, finances_2024-06-19, notifications, supplySources 1 each) |
| `additionalProperties` | 32, in 18 files |
| `enum` without `type` | 1: productPricing_2022-05-01.json `ShippingOption.shippingOptionType` (`enum: ["DEFAULT"]`) |
| array parameters | 136: `collectionFormat: csv` 65, no `collectionFormat` (Swagger default csv) 69, `multi` 2 (fulfillmentInbound_2024-03-20 getItemCompliance, listPrepDetails) |
| `format: byte` | 2: `Blob` in deliveryShipmentInvoiceV2022-07-01 and shipmentInvoicingV0 |
| `type: file`, `formData`, `format: binary`, `oneOf`, `anyOf`, `discriminator` | 0 |
| non-JSON media types | `produces: application/hal+json` in messaging.json and solicitations.json (HAL `_links`, `_embedded`); every other file `application/json` |
| header parameters | 41, e.g. `x-amzn-idempotency-token` (fbaInventory), `x-amzn-fulfillment-service-id` (fulfillmentOutbound_2026-07-04, 9 operations), `x-amzn-IdempotencyKey` and `x-amzn-shipping-business-id` (shippingV2), `destAccountDigitalSignature` and `amountDigitalSignature` (sellerWallet) |
| path-item keys that are not methods | `parameters` 67, `x-amzn-api-sandbox` 39, `x-amzn-api-sandbox-only` 7 |
| file-level `parameters` / `responses` | aplusContent_2020-11-01.json `parameters` (3 entries; at the pinned commit no `#/parameters/...` reference uses them, each operation repeats its parameters inline); InvoicesApiModel_2024-06-19.json empty `responses` |
| `uniqueItems` | 38: `true` 35 (aplusContent 16, replenishment 18, transfers_2024-06-01 1), `false` 3 (aplusContent `ContentMetadataRecordList`, `PublishRecordList`, `ContentModuleList`). Of the 35, 25 reach a request (aplusContent: 4 operation parameters, `AsinSet`, `DecoratorSet`; all 18 in replenishment; transfers `paymentMethodTypes`), 7 sit on definitions only answers carry (aplusContent `MessageSet`, `ContentBadgeSet`, `AsinBadgeSet`, `AsinMetadataSet`, `ContentReferenceKeySet`, `MediaInfo.status`, `RelatedMedia.status`) and 3 on the unused file-level parameters |
| `multipleOf` | 2, both `5` on services.json `slotDuration` (type `number`, no `minimum` or `maximum`): `FixedSlotCapacityQuery` (request) and `FixedSlotCapacity` (answer) |
| self-referencing definitions | catalogItems_2022-04-01 `ItemBrowseClassification`, finances_2024-06-19 `Breakdown` and `Balance`, financesInvoices_2026-06-25 `Breakdown` |
| duplicate operationId in one file | shippingV2.json `linkCarrierAccount` on both PUT and POST `/shipping/v2/carrierAccounts/{carrierId}` |
| property names that shadow Python builtins | `type` 47, `id` 19, `self` 6 (HAL), `format` 5; no Python keyword |
| `deprecated: true` | 6, all in ordersV0.json: getOrders, getOrder, getOrderBuyerInfo, getOrderAddress, getOrderItems, getOrderItemsBuyerInfo |
| removed operations still in a model | catalogItemsV0.json listCatalogCategories: removal date 2026-08-26 in sp-api-deprecations.md, still present and not marked `deprecated` |
| `x-` extensions | `x-amzn-RequestId` 3580, `x-amzn-RateLimit-Limit` 1302 (response headers), `x-amzn-api-sandbox` 784, `x-docgen-enum-table-extension` 607 (per-value enum descriptions), `x-example` 352, `x-amzn-api-internal` 66, `x-amzn-api-sandbox-only` 12, `x-examples` 10, `x-amzn-fulfillment-service-id` 10, `x-amazon-spds-sandbox-behaviors` 9, `x-components` 1, `x-amzn-IdempotencyKey` 1, `x-amazon-spds-greedy-path-parameter` 1, `x-amz-server-side-encryption` 1 |
| `x-amzn-api-internal` | on 66 operations, always the value `"INTERNAL_AND_EXTERNAL"`; its meaning is UNVERIFIED (no docs page read explains it) |
| auth metadata | no `securityDefinitions` and no `security` in any file |

## 8. Pagination

READ IN A MODEL FILE: for each operation, the query parameter that takes a token (name ending in
`token`, idempotency and `requestToken` excluded) and the path in the 2xx response schema
(following `$ref` and `allOf`) of a property named like a next-page token. 85 operations carry one
or both (the rows below; recounted by a script over the generator's own reading). The generator
writes a pager for the 81 that carry both; the last four rows have no token parameter to follow.
Five token parameters say in their description that the token goes alone ("as the only
parameter", "with any other parameter(s) will cause the request to fail"): reports getReports,
feeds getFeeds, aplusContent searchContentDocuments, listContentDocumentAsinRelations and
searchContentPublishRecords. Their pagers send later pages with the token and the parameters the
model marks required (the A+ Content ones require `marketplaceId` and path parameters).

| Request parameter | Response property | Operations | Files |
|---|---|---|---|
| `paginationToken` | `pagination.nextToken` | 20 | dataKiosk getQueries, externalFulfillmentShipments getShipments, fulfillmentInbound_2024-03-20 (15), messaging_2026-04-20, orders_2026-01-01 searchOrders, promotions searchPromotions |
| `nextToken` | `nextToken` | 16 | awd (4), externalFulfillmentReturns, feeds getFeeds, financeRemittance getRemittanceHeaders, financesInvoices getInvoiceHeaders, finances_2024-06-19 (2), transfers (2), InvoicesApiModel (2), reports getReports, support listContacts |
| `NextToken` | `payload.NextToken` | 9 | financesV0 (4), fulfillmentInboundV0 (2, with `QueryType=NEXT_TOKEN`), ordersV0 (3) |
| `nextToken` | `payload.pagination.nextToken` | 8 | vendorDirectFulfillmentOrdersV1, vendorDirectFulfillmentShippingV1 (3), vendorOrders (2), vendorShipments (2) |
| `pageToken` | `pagination.nextToken` | 7 | actionItems, actionPlans, catalogItems 2020-12-01 and 2022-04-01, fulfillmentOutbound_2026-07-04, listingsItems_2021-08-01, vehicles |
| `nextToken` | `pagination.nextToken` | 5 | fbaInventory getInventorySummaries, vendorDirectFulfillmentOrders_2021-12-28, vendorDirectFulfillmentShipping_2021-12-28 (3) |
| `nextPageToken` | `nextPageToken` | 5 | sellerWallet (2), services (2), supplySources |
| `nextToken` | `payload.nextToken` | 4 | finances_2024-06-19 listTransactions, fulfillmentOutbound_2020-07-01 (2), notifications getSubscriptions |
| `pageToken` | `nextPageToken` | 3 | aplusContent (3) |
| `pageToken` | `payload.nextPageToken` | 1 | services getServiceJobs |
| `paginationToken` | `selection.selectionDetails.pagination.nextToken` | 1 | promotions getSelection |
| `nextTokenForLineItems` | `nextTokenForLineItems` | 2 | financeRemittance getRemittance, financesInvoices getInvoice (line items of one record) |
| body `nextToken` | `nextToken` | 1 | support listCases (token in the POST body) |
| none | `pagination.nextToken` | 1 | dataKiosk getQuery |
| none | `payload.NextToken` | 1 | fulfillmentInboundV0 getShipmentItemsByShipmentId |
| none | nested `...selection.selectionDetails.pagination.nextToken` (4 places: `selection`, `purchaseRequirements.selection`, `latestRevision.selection`, `latestRevision.purchaseRequirements.selection`) | 1 | promotions getPromotion |

The response paths above stop at arrays: searchPromotions also carries the four nested tokens of
getPromotion inside each item of its `promotions` array, which page that promotion's selection,
not the search.

INFERRED: no single convention exists; the generator needs a per-operation (request parameter,
response path) pair, derived from the schema and checked by a test, not one hard-coded name.
Page-size parameters vary too (`pageSize`, `maxResultsPerPage`, `MaxResultsPerPage`, `PageSize`,
`maxResults` in a body).

## Still UNVERIFIED

- The date SigV4 stopped being required (Amazon's own client dropped it 2023-09-29; no announcement
  found).
- Meaning of `x-amzn-api-internal: "INTERNAL_AND_EXTERNAL"` on 66 operations.
- Whether production private-app credentials work against the sandbox endpoints.
- Whether the EU stores missing from the sandbox endpoint table (Ireland, Belgium, South Africa,
  Saudi Arabia) have a sandbox.
- Default rate and burst for the 41 operations that state none in the model or on a rate-limit page.
- What the Tokens API answers for the concrete document path of a RESTRICTED report type, with and
  without the role for it (section 6; only a settlement report, which is not restricted, was tried).
- The charset of report document types other than settlement reports (section 6).

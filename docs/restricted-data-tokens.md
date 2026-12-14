# Restricted Data Tokens

[Back to the README](../README.md)

Operations that return personal data (Orders v0 `getOrder`, `getOrderAddress`, the direct
fulfillment shipping labels and the others Amazon lists) need a Restricted Data Token instead of the
access token. The transport asks the Tokens API for one per operation path, sends the call with it,
and keeps it until shortly before it expires. With `sandbox = true` the token is requested from the
production host of the region (Amazon's sandbox needs a production token), and the call itself goes
to the sandbox. For Orders v0 `getOrders`, `getOrder` and
`getOrderItems` it asks for the data elements in `[amazon.restricted_data] data_elements`; an
application without the matching roles sets `enabled = false` (or empties `data_elements`), and
Amazon then leaves the personal data out or refuses the call. `getReportDocument` goes with the access
token by default: only a report that holds personal data (order reports with buyer data) needs a
Restricted Data Token, and the operation alone does not tell which report that is. To download such
reports set `report_documents = true`; every `getReportDocument` call then goes with a token
requested for its concrete document path (Amazon allows only a specific path for this operation;
no data elements), which the application's role must allow. That token is asked for on each call and not
kept.

When the Tokens API answers such a request with 400 `InvalidInput` "Invalid or unsupported document
ID found" (it does for the document of a report that holds no personal data, such as a settlement
report), the call is sent with the access token instead and the logger
`lib_amazon_api.adapters.restricted_tokens` writes a WARNING naming the operation and the document
path. What Amazon answers for a restricted report when the application lacks the role is not known,
so a report that does hold personal data may come back without it; the WARNING says so. The answer
is not remembered: every call asks again. The match ignores case, runs of whitespace and a trailing
period; any other code, a longer message, or another status still raises as below.

When the Tokens API refuses a token, nothing is sent for the call, and the error names the
operation you called, what its token was asked for, the possible causes, the settings above that
send the call without a token, and ends with Amazon's first error code and message:

- `ApiError` (status 400) for an answer like `InvalidInput: Application does not have access to
  one or more requested data elements: [buyerInfo, shippingAddress]` (the application lacks the role
  for a data element in `data_elements`);
- `AuthenticationError` (status 401 or 403) when the request is refused with a fresh access token;
  the application may hold none of the roles the Tokens API requires.

A token answer that cannot be used raises `AuthenticationError` with status 200: one without a
`restrictedDataToken`, one whose `expiresIn` is not above 0 and at most 86400 seconds, or one whose token is not
printable ASCII text (it could never be sent as a header). An answer larger than 32 MiB once
decoded is a `NetworkError` that is not read and not asked for again.

`status`, `errors` and `operation` (`createRestrictedDataToken`) are the Tokens API's own.

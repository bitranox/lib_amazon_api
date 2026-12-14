# Integration tests

[Back to the README](../README.md)

Contents:

- [Read-only tests against a live seller account](#read-only-tests-against-a-live-seller-account)

`tests/integration/` calls Amazon's hosted SP-API sandbox with the credentials of a sandbox
application (registered in the Solution Provider Portal as "Application type: Sandbox"). The tests
carry the markers `integration` and `local_only`, so `make test` and CI never run them. The sandbox
tests call no production host: Restricted Data Tokens are switched off (the library requests them
from production), and the production endpoint points at an unreachable local port. The read-only
production tests (below) run only when their own variables are set.

Keep the credentials in a file outside the repository, one `key=value` pair per line (`#` starts a
comment line; `security_key` and `token` are accepted as the names of the secret and the refresh
token):

```text
client_id=amzn1.application-oa2-client.example
client_secret=amzn1.oa2-cs.v1.example
refresh_token=Atzr|example-sandbox-refresh-token
```

The client id and secret come from "View sandbox credentials", the refresh token from "Create
Token" on the portal's Sandbox Testing page. Name the file in the environment and run the tests:

```bash
export LIB_AMAZON_API_TEST_CREDENTIALS_FILE=/path/outside/the/repository/amazon-sandbox.txt
make testintegration
```

`LIB_AMAZON_API___AMAZON__CLIENT_ID`, `..._CLIENT_SECRET` and `..._REFRESH_TOKEN` in the environment
work instead of the file; with neither, every sandbox test skips. The tests send every static
sandbox entry of every model (`x-amzn-api-sandbox`) through the generated client and compare the
answer with the model's canned response; an entry the sandbox answers differently is a strict
`xfail` listed with its reason in `tests/integration/sandbox_known.py`. An entry goes to the one
sandbox host that serves its operation where the sandbox serves it on one host only (measured,
`SANDBOX_HOSTS` in `tests/integration/sandbox_cases.py`), else to the region of the marketplace it
names, else to the NA host. A grantless operation is sent with a token for its scope, and Login
with Amazon grants that token to a production application only (a sandbox application's request
answers 400 `invalid_scope`), so the 18 grantless entries use the production credentials file of
the next section and skip without it; they still go to the sandbox hosts only. They also
run the FBA Inventory dynamic sandbox end to end, `health` and `catalog-search` through the command
line, and a report download.

## Read-only tests against a live seller account

`tests/integration/test_live_production_readonly.py` calls the production host with an application
a seller authorized. It runs only when both variables are set; the library's own
`LIB_AMAZON_API___AMAZON__*` variables never turn it on:

```bash
export LIB_AMAZON_API_TEST_PRODUCTION_CREDENTIALS_FILE=/path/outside/the/repository/amazon-production.txt
export LIB_AMAZON_API_TEST_PRODUCTION_REGION=EU   # NA, EU or FE: the seller's region
make testintegration
```

The file has the format above (`auth_token` is accepted as the refresh token's name too). Every
client call goes through a guard that refuses any operation that is not a GET before it leaves the
process. The one exception is a Listings Items submission in Amazon's validation-only mode
(`mode=VALIDATION_PREVIEW`), which Amazon checks and does not save, so a run changes nothing on the
account. Those tests submit a stock of 0 for one of the seller's own listings and a new offer with
a stock of 0, then read back that nothing changed and nothing was created. They need the seller id
([Finding your seller id](finding-your-seller-id.md)) and skip without it. Give it as a `seller_id=`
line in the credentials file, or in the environment (which wins):

```bash
export LIB_AMAZON_API_TEST_PRODUCTION_SELLER_ID=A1EXAMPLESELLER
```

Because the account's data changes, the tests
assert the names of the fields an answer carries and how the library behaves, never a value, and a
test whose data the account lacks at the moment (no order in the last 30 days, no finished
settlement report) skips. Without the seller id a full run sends ten SP-API calls, three Tokens API
requests, three Login with Amazon requests and two downloads; the Listings Items tests add one
search per Amazon store until one holds a listing the seller fulfils, two validation previews and
two reads. The library's rate limiter spaces them.

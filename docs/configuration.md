# Configuration

[Back to the README](../README.md)

Contents:

- [The settings](#the-settings)
- [The token cache and the rate limiter](#the-token-cache-and-the-rate-limiter)
- [Where the configuration files go](#where-the-configuration-files-go)

[Finding your seller id](finding-your-seller-id.md) has a page of its own.

## The settings

The settings live in the `[amazon]` section and are read with
[lib_layered_config](https://github.com/bitranox/lib_layered_config): the bundled defaults, then the
app, host and user configuration files ([where they go](#where-the-configuration-files-go)), then a
`.env` file (searched from the working directory upward), then the environment. A `.env` line is named `AMAZON__<KEY>`, an environment variable
`LIB_AMAZON_API___AMAZON__<KEY>`; a nested key adds its table, as in `AMAZON__HTTP__MAX_RETRIES`.
As a configuration file:

```toml
[amazon]
client_id = "amzn1.application-oa2-client.example"
client_secret = "example-client-secret"
refresh_token = "Atzr|example-refresh-token"
region = "EU"                        # NA, EU or FE
marketplace_ids = ["DE", "FR"]       # store codes (DE-NONAMAZON for sales outside Amazon) or marketplace ids, all of the region above
seller_id = "A2EXAMPLESELLER"        # needed by asin-for-sku and catalog-search --type SKU; see "Finding your seller id"
sandbox = false                      # true: calls go to the sandbox hosts; a Restricted Data Token still comes from production
application = "my-tool/1.0"          # Name/Version put in front of the user-agent, at most 200 characters

[amazon.token_cache]
enabled = true                       # share access tokens between processes through a file
path = ""                            # the cache file, absolute (~ is expanded); empty: lwa_tokens.json in the per-user cache folder
refresh_margin = 60.0                # seconds before expiry a token is replaced (0 to 3000), Restricted Data Tokens too
lock_timeout = 10.0                  # seconds to wait for the cache file's lock (within a call, at most its call_timeout's rest), above 0, at most 3600

[amazon.http]
request_timeout = 30.0               # hard deadline of one SP-API exchange, seconds, above 0, at most 2147483
lwa_timeout = 15.0                   # hard deadline of one Login with Amazon exchange, seconds, above 0, at most 2147483
max_retries = 4                      # 0 to 20, after a 429; after a 5xx, a failed connection or an undecodable answer for GET, HEAD, OPTIONS, PUT, DELETE (and for any failed token request)
backoff_base = 1.0                   # first backoff step, seconds, above 0, at most 3600; not above backoff_cap
backoff_cap = 30.0                   # longest backoff step, seconds, above 0, at most 3600
call_timeout = 600.0                 # one call in all: limiter waits, token requests, exchanges, retries, backoff; seconds, above 0, at most 2147483

[amazon.documents]                   # feed and report document transfers (see "Feed and report documents")
socket_timeout = 30.0                # seconds one socket operation of a transfer may take (not the whole transfer), above 0, at most 2147483
max_retries = 4                      # retries of one download or upload after its first attempt, in all, 0 to 20
backoff_base = 1.0                   # first backoff step, seconds, above 0, at most 3600; not above backoff_cap
backoff_cap = 30.0                   # longest backoff step, seconds, above 0, at most 3600
max_document_bytes = 33554432        # longest JSON document ReportContent.parse reads whole, bytes (32 MiB), 1 to 1 TiB
max_row_bytes = 1048576              # longest row ReportContent.rows reads, bytes (1 MiB), 1 to 1 TiB

[amazon.restricted_data]
enabled = true                       # restricted operations with a Restricted Data Token; false: with the access token
data_elements = ["buyerInfo", "shippingAddress"]  # any of buyerInfo, shippingAddress, buyerTaxInformation; [] for none
report_documents = false             # true: getReportDocument with a Restricted Data Token too

[amazon.rate_limit]                  # the client-side rate limiter (see below)
enabled = true                       # false: send at once, leave the pace to Amazon's 429 answers and the retries
share = 1.0                          # fraction of every rate and burst this process uses, above 0, at most 1

[amazon.rate_limit.overrides]        # rate (req/s, above 0, at most 1000) and burst (1 to 1000) by <api>.<operationId>[.<METHOD>]
# "orders_v0.getOrders" = { rate = 0.5, burst = 30 }
# "shipping_v2.linkCarrierAccount.POST" = { rate = 10, burst = 10 }   # the POST only, not the PUT
```

An override's key holds a dot, so a `.env` or environment name cannot spell one entry; there the
whole table is one JSON object, whose entries are added to those of the configuration files:

```bash
export LIB_AMAZON_API___AMAZON__RATE_LIMIT__OVERRIDES='{"orders_v0.getOrders": {"rate": 0.5, "burst": 30}}'
# or, in a .env file:
# AMAZON__RATE_LIMIT__OVERRIDES={"orders_v0.getOrders": {"rate": 0.5, "burst": 30}}
```

Each key's full description, with its `.env` and environment spelling, is in the bundled
`src/lib_amazon_api/defaultconfig.d/20-amazon.toml`. An invalid value stops `load_settings()` with a
`ConfigurationError` that names the key and the reason, never the value; that includes a
`backoff_base` above its `backoff_cap` in `[amazon.http]` or `[amazon.documents]`. One rule is
checked where the value is used, with a `ConfigurationError` too: `create_transport` refuses an
override key that names no operation (or a method the operation does not have).
The SP-API and Login with Amazon hosts are not configuration keys: a `.env` file found above the
working directory could otherwise send the credentials elsewhere.

In code, `settings_from_section` validates a whole `[amazon]` section given as a mapping and raises
the same `ConfigurationError`. To change a value of the loaded settings, change their dump and
validate it again; `model_copy(update=...)` does not validate, so it would accept any value:

```python
from lib_amazon_api.config import load_settings, settings_from_section

data = load_settings().model_dump()
data["http"]["max_retries"] = 2
data["rate_limit"]["overrides"]["orders_v0.getOrders"] = {"rate": 0.5, "burst": 30}
settings = settings_from_section(data)
print(settings.http.max_retries, settings.rate_limit.overrides["orders_v0.getOrders"])
```

which prints `2 rate=0.5 burst=30`; with `99` in place of `2` it raises `ConfigurationError` with the
message `invalid [amazon] configuration: amazon.http.max_retries: Input should be less than or equal to 20`.
`load_settings(get_config(profile="staging"))` loads a [profile](#where-the-configuration-files-go).

## The token cache and the rate limiter

The cache file holds one entry per Login with Amazon grant. Each time a token is stored, the entries
of other grants whose token has expired, or that cannot be read, are dropped, so the file holds the
grants in use rather than every grant the deployment ever served.

A cache file that cannot be written (a folder without write permission, a full disk, a lock that
times out) does not stop a call: the token is used in the process that fetched it. The first such
failure of each file in a process is logged at WARNING, naming the file and the error class, never
a token: `token cache <path> could not be written (<error class>): tokens are not shared with other
processes until it can`; later ones go to DEBUG. Check `[amazon.token_cache] path` and the folder's
permissions.

The token cache is shared between processes; the rate limiter is not. Every transport of one process
draws from the same buckets, but each process has its own, so several processes calling for one
seller can together send faster than Amazon's rate, and Amazon then answers 429, which the transport
retries. `[amazon.rate_limit] share` keeps them within it: with N such processes, `1 / N` (0.5 for
two) cuts every rate and burst of each process to its part. `overrides` sets the rate and burst of
one operation per seller for a usage plan above the documented one, in production and against the
sandbox alike. Where Amazon also limits the operation per application, across all its sellers
(Catalog Items, Listings Items, Listings Restrictions, Product Type Definitions), the limiter keeps a
second bucket shared by every seller; an override raises it to its own rate and burst where they are
lower, so one seller can use the whole override, and never lowers it. `share` still applies, and an
answer's `x-amzn-RateLimit-Limit` header no longer moves an overridden operation; a key that names no
operation stops `create_transport` with a `ConfigurationError`. Without an override, the sandbox
paces every operation at 5 requests per second, burst 15, with no application-wide bucket, and an
answer's rate header never sets a rate below 0.0056 requests per second (the lowest Amazon
documents); a header that is not a plain decimal number (ASCII digits and an optional fraction), or
that states more than 1000 requests per second, is ignored. `enabled = false` sends every call at once and leaves the pace to Amazon's 429 answers
and the retries after them.

An override key is `<api>.<operationId>`, the generated package and Amazon's operationId, which
applies to every HTTP method of that operationId, or `<api>.<operationId>.<METHOD>`, which applies
to that method only and wins over the key without it. The method is `GET`, `PUT`, `POST`, `DELETE`
or `PATCH`, in upper case. One model file can use an operationId twice: shippingV2
`linkCarrierAccount` is a PUT at 80 requests per second, burst 100, and a POST at 5, burst 10. So
`"shipping_v2.linkCarrierAccount.POST"` raises the POST and leaves the PUT at its own rate, while
`"shipping_v2.linkCarrierAccount"` sets both. A method word in lower case or outside that list stops
`load_settings()` itself with a `ConfigurationError` naming the key; a method the operation does not
have (`"orders_v0.getOrders.POST"`) names no operation and stops `create_transport`. In code,
`parse_operation_key` reads a key into an `OperationKey`, and `OVERRIDE_METHODS` holds the methods.

## Where the configuration files go

Each layer is one `config.toml` plus every `*.toml` in the `config.d/` directory beside it, read after
it in name order; a later file sets only the keys it names. The app layer is for every user of the
machine, the host layer for one machine (a shared configuration tree for several hosts), the user
layer for one account:

- Linux:
  - app: `/etc/xdg/lib_amazon_api/config.toml`, then `/etc/lib_amazon_api/config.toml`
  - host: `/etc/xdg/lib_amazon_api/hosts/<hostname>.toml` (its fragments in `hosts/<hostname>.d/`)
  - user: `~/.config/lib_amazon_api/config.toml` (`$XDG_CONFIG_HOME/lib_amazon_api/` when set)
- macOS:
  - app: `/Library/Application Support/bitranox/lib_amazon_api/config.toml`
  - host: `/Library/Application Support/bitranox/lib_amazon_api/hosts/<hostname>.toml`
  - user: `~/Library/Application Support/bitranox/lib_amazon_api/config.toml`
- Windows:
  - app: `%ProgramData%\bitranox\lib_amazon_api\config.toml`
  - host: `%ProgramData%\bitranox\lib_amazon_api\hosts\<hostname>.toml`
  - user: `%APPDATA%\bitranox\lib_amazon_api\config.toml`

`<hostname>` is the machine's name as Python's `socket.gethostname()` returns it. A missing file or
directory is skipped. To set a value, write it under its table in one of these files; for the
current user on Linux:

```bash
mkdir -p ~/.config/lib_amazon_api
cat > ~/.config/lib_amazon_api/config.toml <<'TOML'
[amazon]
region = "EU"

[amazon.http]
max_retries = 2

[amazon.rate_limit.overrides]
"orders_v0.getOrders" = { rate = 0.5, burst = 30 }
TOML
python -c "from lib_amazon_api.config import load_settings; s = load_settings(); print(s.region, s.http.max_retries)"
```

which prints `EU 2`. A profile keeps a second set of files: `get_config(profile="staging")`
reads `profile/staging/` below each of these directories (for example
`~/.config/lib_amazon_api/profile/staging/config.toml`) in place of the files above; the bundled
defaults, the `.env` file and the environment still apply, and `load_settings(get_config(profile="staging"))`
validates the result.

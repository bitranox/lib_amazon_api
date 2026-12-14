# Command line

[Back to the README](../README.md)

The SP-API commands (`health`, `call`, `asin-for-sku` and `catalog-search`) read the same
configuration. Each takes `--json`, which prints one envelope `{"ok", "command", "data", "skipped"}`
on stdout, with an `error` object when `ok` is false, a usage error included; `skipped` is always
empty, as these commands skip no check. The envelope is ASCII: every other character is a `\uXXXX`
escape, so it stays readable through any stdout encoding, and a script compares its values after
parsing the JSON, not in the raw text. `info` prints the installed package's metadata; it reads no
configuration and takes no `--json`.

Errors and warnings go to stderr; text from Amazon's answers is printed with its control characters
replaced. Where stdout or stderr cannot encode a character (on Windows with Python 3.11 to 3.14 when
the output is redirected or piped, in the ANSI code page), the human output writes it as a backslash
escape (`\u65e5`) instead of failing, and the command keeps its exit code. The exit code is 0 when
the answer is yes, 1 when the call worked and the answer is no, and 2 on an error.

```bash
lib-amazon-api health                                    # marketplaces and participation
lib-amazon-api call orders_v0 getOrder --param order_id=123-1234567-1234567
lib-amazon-api call catalog_items_2022_04_01 get_catalog_item -p asin=B000TEST01 -p marketplace_ids=A1PA6795UKMFR9
lib-amazon-api asin-for-sku SKU-1 --json                 # needs [amazon] seller_id
lib-amazon-api catalog-search --identifier 4006381333931 --type EAN -m DE
lib-amazon-api info                                      # the installed package's metadata
```

`call` takes the API as its package name and the operation as Amazon's id (`getOrder`) or the method
name (`get_order`); a `--param` value is read as JSON when it parses as the parameter's type, else as
text, else as a comma-separated list. `asin-for-sku` lists only the marketplaces that have the
listing; `catalog-search` reads every page of each marketplace's answer. A `-m` store must belong to
the configured region. `lib-amazon-api <command> --help` lists every option.

`--version` prints the version. `--traceback` (the default) shows the full Python traceback of an
unexpected error and `--no-traceback` only its message; a failed SP-API call or a configuration
error prints one `error:` line either way. A deprecated operation called through `call` prints its
`DeprecationWarning` as a `warning:` line on stderr.

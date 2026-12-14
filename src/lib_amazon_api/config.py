"""The ``[amazon]`` configuration: loaded with lib_layered_config, checked once at the boundary.

:func:`get_config` reads every layer (bundled defaults in ``defaultconfig.toml`` and
``defaultconfig.d/``, then app, host, user, ``.env`` and environment). :func:`load_settings`
turns its ``[amazon]`` section into an :class:`AmazonSettings` model; everything after that
reads typed fields only.

The base URLs of the SP-API and of Login with Amazon are not configuration keys on purpose:
the ``.env`` layer is searched upward from the working directory, so a writable directory above
it could otherwise send the credentials to another host. Tests pass those URLs to
:func:`lib_amazon_api.composition.create_transport` directly.
"""

from __future__ import annotations

import os
import sys
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Self, cast

from lib_layered_config import Config, read_config
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    SecretStr,
    StringConstraints,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from . import __init__conf__
from .domain.credentials import GrantlessScope, LwaCredentials
from .domain.documents import DEFAULT_MAX_DOCUMENT_BYTES, DEFAULT_MAX_ROW_BYTES, MAX_LIMIT_BYTES, DocumentLimits
from .domain.marketplaces import Marketplace, Region, resolve_marketplace
from .domain.rate_limit import RateOverride, RatePolicy, parse_override_key
from .domain.restricted import DataElement
from .domain.timeouts import MAX_TIMEOUT_SECONDS

__all__ = [
    "AmazonSettings",
    "ConfigurationError",
    "DocumentSettings",
    "HttpSettings",
    "RateLimitSettings",
    "RateOverrideSettings",
    "RestrictedDataSettings",
    "TokenCacheSettings",
    "default_token_cache_path",
    "get_config",
    "get_default_config_path",
    "load_settings",
    "settings_from_section",
]

_CACHE_DIR_NAME = "lib_amazon_api"
_CACHE_FILE_NAME = "lwa_tokens.json"
_MAX_RETRIES_CEILING = 20
# Far above any rate or burst Amazon documents (the highest is 80 requests per second); a larger
# value is a typo, not a usage plan.
_MAX_OVERRIDE_RATE = 1000.0
_MAX_OVERRIDE_BURST = 1000


class ConfigurationError(ValueError):
    """The ``[amazon]`` configuration is missing a value or holds one that is not valid."""


def _split_list(value: object) -> object:
    # An environment variable or .env line arrives as one string: "DE, FR" means two stores.
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return value


def _blank_to_none(value: object) -> object:
    # The bundled defaults spell "not set" as an empty string, as .env.example does.
    return None if isinstance(value, str) and not value.strip() else value


def _absolute_cache_path(path: Path | None) -> Path | None:
    # The file is shared between processes: a relative path (or a "~" taken literally) would give
    # each working directory its own file, and a directory literally named "~".
    if path is None:
        return None
    try:
        expanded = path.expanduser()
    except RuntimeError:
        raise ValueError("starts with ~ but the home directory is unknown; give an absolute path") from None
    if not expanded.is_absolute():
        raise ValueError("must be an absolute path (a leading ~ is expanded)")
    return expanded


def _resolved_marketplaces(value: object) -> object:
    # Each entry is resolved once, here; a Marketplace (a settings dump validated again keeps its
    # ids, but code may pass the type itself) is kept. The refusal names the entry by position: a
    # value pasted into the wrong key (a secret, say) must not reach a log through the error.
    entries = _split_list(value)
    if not isinstance(entries, (list, tuple)):
        return entries
    return tuple(_resolved_entry(entry, position=position) for position, entry in enumerate(cast("list[object] | tuple[object, ...]", entries), start=1))


def _resolved_entry(entry: object, *, position: int) -> Marketplace:
    if isinstance(entry, Marketplace):
        return entry
    if isinstance(entry, str):
        try:
            return resolve_marketplace(entry)
        except ValueError:
            pass
    raise ValueError(f"entry {position} names no known marketplace: give a code such as DE or a marketplace id")


def _marketplace_id(marketplace: Marketplace) -> str:
    return marketplace.marketplace_id


class _Section(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TokenCacheSettings(_Section):
    """``[amazon.token_cache]``: where access tokens are shared between processes.

    Attributes:
        enabled: Share tokens through a file; off keeps them in the process.
        path: The cache file, an absolute path (a leading ``~`` is expanded); empty means
            :func:`default_token_cache_path`.
        refresh_margin: Seconds before expiry from which a token is replaced: an access token, and
            also a Restricted Data Token (which is kept in the process, never in the file).
        lock_timeout: Seconds to wait for the file lock.
    """

    enabled: bool = True
    path: Annotated[Path | None, BeforeValidator(_blank_to_none), AfterValidator(_absolute_cache_path)] = None
    refresh_margin: float = Field(default=60.0, ge=0, le=3000)
    lock_timeout: float = Field(default=10.0, gt=0, le=3600)


class _RetrySettings(_Section):
    """The retry fields ``[amazon.http]`` and ``[amazon.documents]`` share, and their one cross-field rule."""

    max_retries: int = Field(default=4, ge=0, le=_MAX_RETRIES_CEILING)
    backoff_base: float = Field(default=1.0, gt=0, le=3600)
    backoff_cap: float = Field(default=30.0, gt=0, le=3600)

    @model_validator(mode="after")
    def _base_within_cap(self) -> Self:
        if self.backoff_base > self.backoff_cap:
            raise ValueError("backoff_base must not exceed backoff_cap")
        return self


class HttpSettings(_RetrySettings):
    """``[amazon.http]``: deadlines and retries.

    Attributes:
        request_timeout: Hard deadline of one SP-API exchange, in seconds.
        lwa_timeout: Hard deadline of one Login with Amazon exchange, in seconds.
        max_retries: Retries after a 429; for GET, HEAD, OPTIONS, PUT and DELETE also after a 5xx,
            a connection that failed before an answer arrived, or an answer whose content-encoding
            did not decode.
        backoff_base: First backoff step, in seconds; not above ``backoff_cap``.
        backoff_cap: Longest backoff step, in seconds.
        call_timeout: What one call of a generated method may take in all, in seconds: rate-limiter
            waits, token requests, every exchange, every retry and backoff. A wait that would
            overrun it raises CallTimeoutError at once, and each exchange gets at most what is left.
    """

    request_timeout: float = Field(default=30.0, gt=0, le=MAX_TIMEOUT_SECONDS)
    lwa_timeout: float = Field(default=15.0, gt=0, le=MAX_TIMEOUT_SECONDS)
    # The worst legitimate call today (five 30 second exchanges with the backoff between them, a
    # limiter wait and the token requests) stays below the default.
    call_timeout: float = Field(default=600.0, gt=0, le=MAX_TIMEOUT_SECONDS)


class DocumentSettings(_RetrySettings):
    """``[amazon.documents]``: how a feed or report document transfer is retried, and how much of a document a typed parse holds.

    A download that fails with HTTP 500, 502, 503 or 504, a dropped connection or a socket
    timeout continues from the next byte; an upload is sent again to the same URL while it is
    younger than 4 minutes.

    Attributes:
        socket_timeout: What one socket operation of a transfer (connect, one read, one write) may
            take, in seconds; a stalled one ends the attempt, which is retried. Not a bound on the
            whole transfer, which a large report may need long for.
        max_retries: Retries of one download or upload after its first attempt, in all (0 tries once).
        backoff_base: First backoff step, in seconds; not above ``backoff_cap``.
        backoff_cap: Longest backoff step, in seconds.
        max_document_bytes: The longest document ``parse_document`` reads whole, in bytes.
        max_row_bytes: The longest row (or other root member) ``iter_rows`` holds, in bytes.
    """

    socket_timeout: float = Field(default=30.0, gt=0, le=MAX_TIMEOUT_SECONDS)
    max_document_bytes: int = Field(default=DEFAULT_MAX_DOCUMENT_BYTES, ge=1, le=MAX_LIMIT_BYTES)
    max_row_bytes: int = Field(default=DEFAULT_MAX_ROW_BYTES, ge=1, le=MAX_LIMIT_BYTES)

    @property
    def limits(self) -> DocumentLimits:
        """The two byte limits as the typed parse takes them."""
        return DocumentLimits(max_document_bytes=self.max_document_bytes, max_row_bytes=self.max_row_bytes)


class RestrictedDataSettings(_Section):
    """``[amazon.restricted_data]``: Restricted Data Tokens for operations that return personal data.

    Attributes:
        enabled: Send restricted operations with a Restricted Data Token, requested from the
            Tokens API when needed; off sends them with the access token (Amazon then leaves
            the personal data out, or refuses).
        data_elements: The personal data requested for Orders v0 getOrders, getOrder and
            getOrderItems; empty sends those three with the access token.
        report_documents: Send Reports getReportDocument with a Restricted Data Token too
            (requested for the concrete document path, no data elements). Needed to download a
            report that holds personal data; off sends it with the access token. A document the
            Tokens API answers "Invalid or unsupported document ID found" for is fetched with
            the access token and a WARNING.
    """

    enabled: bool = True
    data_elements: Annotated[tuple[DataElement, ...], BeforeValidator(_split_list)] = (DataElement.BUYER_INFO, DataElement.SHIPPING_ADDRESS)
    report_documents: bool = False


class RateOverrideSettings(_Section):
    """One entry of ``[amazon.rate_limit.overrides]``: the rate and burst of one operation.

    Attributes:
        rate: Requests per second per selling partner and application pair, above 0, at most 1000.
        burst: Bucket size of that pair, 1 to 1000.
    """

    rate: float = Field(gt=0, le=_MAX_OVERRIDE_RATE, allow_inf_nan=False)
    burst: int = Field(ge=1, le=_MAX_OVERRIDE_BURST)


class RateLimitSettings(_Section):
    """``[amazon.rate_limit]``: how the client-side rate limiter paces this process.

    The limiter starts from Amazon's usage plan of each operation (the rate and burst in its model,
    or in its rate-limit page) and follows the ``x-amzn-RateLimit-Limit`` header of each answer.

    Attributes:
        enabled: Wait for a token before each call; off sends at once and leaves the pace to
            Amazon's 429 answers and the retries after them.
        share: The fraction of every rate and burst this process uses, above 0 and at most 1;
            with N processes calling for one seller, ``1/N`` keeps them within Amazon's rate.
        overrides: Rate and burst by ``<api>.<operationId>`` (``orders_v0.getOrder``), in place
            of Amazon's per seller, for a usage plan above the documented one, in production and
            against the sandbox alike. Such a key applies to every HTTP method of the
            operationId; ``<api>.<operationId>.<METHOD>`` (``shipping_v2.linkCarrierAccount.POST``,
            the method one of GET, PUT, POST, DELETE, PATCH in upper case) applies to that method
            only and wins over the key without one. An application-wide rate Amazon names for the operation is
            raised to the override where it is lower, never lowered. ``share`` still applies, and
            an answer's header no longer moves it. A key naming no operation is refused when the
            transport is built.
    """

    enabled: bool = True
    share: float = Field(default=1.0, gt=0, le=1, allow_inf_nan=False)
    overrides: dict[str, RateOverrideSettings] = Field(default_factory=dict[str, RateOverrideSettings])

    @field_validator("overrides")
    @classmethod
    def _operation_keys(cls, value: dict[str, RateOverrideSettings]) -> dict[str, RateOverrideSettings]:
        for key in value:
            parse_override_key(key)
        return value

    @property
    def policy(self) -> RatePolicy:
        """The settings as the rate limiter takes them, each key read into an :class:`~lib_amazon_api.domain.rate_limit.OverrideKey`."""
        overrides = tuple(
            (parse_override_key(key), RateOverride(rate=self.overrides[key].rate, burst=self.overrides[key].burst)) for key in sorted(self.overrides)
        )
        return RatePolicy(enabled=self.enabled, share=self.share, overrides=overrides)


class AmazonSettings(_Section):
    """``[amazon]``: credentials, region, stores and the five subsections.

    Attributes:
        client_id: The LWA client id of the application; None when not set (an empty value).
        client_secret: The LWA client secret; None when not set.
        refresh_token: The selling partner's refresh token; None for grantless calls only.
        region: NA, EU or FE; None when not set.
        marketplace_ids: The stores, given by code (``DE``) or marketplace id and resolved when
            the settings load; empty means none chosen. A dump holds their marketplace ids.
        seller_id: The selling partner id (used by some operations, and to key rate limits);
            None when not set.
        sandbox: Call the sandbox hosts; a Restricted Data Token is still requested from the
            region's production host.
        application: ``Name/Version`` of the application, put in front of the user agent; None
            when not set.
        token_cache: ``[amazon.token_cache]``.
        http: ``[amazon.http]``.
        documents: ``[amazon.documents]``.
        restricted_data: ``[amazon.restricted_data]``.
        rate_limit: ``[amazon.rate_limit]``.
    """

    client_id: Annotated[str | None, BeforeValidator(_blank_to_none)] = None
    client_secret: Annotated[SecretStr | None, BeforeValidator(_blank_to_none)] = None
    refresh_token: Annotated[SecretStr | None, BeforeValidator(_blank_to_none)] = None
    region: Annotated[Region | None, BeforeValidator(_blank_to_none)] = None
    marketplace_ids: Annotated[tuple[Annotated[Marketplace, PlainSerializer(_marketplace_id)], ...], BeforeValidator(_resolved_marketplaces)] = ()
    seller_id: Annotated[str | None, BeforeValidator(_blank_to_none)] = None
    sandbox: bool = False
    application: Annotated[Annotated[str, StringConstraints(max_length=200)] | None, BeforeValidator(_blank_to_none)] = None
    token_cache: TokenCacheSettings = TokenCacheSettings()
    http: HttpSettings = HttpSettings()
    documents: DocumentSettings = DocumentSettings()
    restricted_data: RestrictedDataSettings = RestrictedDataSettings()
    rate_limit: RateLimitSettings = RateLimitSettings()

    @field_validator("region", mode="before")
    @classmethod
    def _upper_region(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("marketplace_ids")
    @classmethod
    def _stores_of_the_region(cls, value: tuple[Marketplace, ...], info: ValidationInfo) -> tuple[Marketplace, ...]:
        # region is declared first, so it is validated (or missing, when invalid) by now. The
        # region's host does not serve another region's store.
        region = info.data.get("region")
        foreign = next((position for position, item in enumerate(value, start=1) if region and item.region is not region), None)
        if foreign is not None:
            raise ValueError(f"entry {foreign} is a store of another region than {region}")
        return value

    def credentials(self) -> LwaCredentials:
        """Return the LWA credentials.

        Raises:
            ConfigurationError: client_id or client_secret is not set.
        """
        secret = self.client_secret.get_secret_value() if self.client_secret is not None else ""
        if self.client_id is None or not secret:
            raise ConfigurationError("[amazon] client_id and client_secret must be set")
        refresh = self.refresh_token.get_secret_value() if self.refresh_token is not None else None
        return LwaCredentials(client_id=self.client_id, client_secret=secret, refresh_token=refresh)

    def required_region(self) -> Region:
        """Return the region.

        Raises:
            ConfigurationError: region is not set.
        """
        if self.region is None:
            raise ConfigurationError("[amazon] region must be set to NA, EU or FE")
        return self.region

    def partner(self, scope: GrantlessScope | None) -> str:
        """Return the rate-limit partner key: the grantless scope, the seller id, or the token's hash."""
        if scope is not None:
            return scope.value
        return self.seller_id if self.seller_id is not None else self.credentials().cache_identity(None)


def get_default_config_path() -> Path:
    """Return the bundled ``defaultconfig.toml`` (its ``defaultconfig.d/`` is read with it).

    Examples:
        >>> get_default_config_path().name
        'defaultconfig.toml'
    """
    return Path(__file__).parent / "defaultconfig.toml"


@lru_cache(maxsize=4)
def get_config(*, profile: str | None = None, start_dir: str | None = None) -> Config:
    """Read every configuration layer (cached per profile and start directory).

    Args:
        profile: Optional profile name, a ``profile/<name>/`` subdirectory in every layer.
        start_dir: Where the ``.env`` search starts; the working directory when None.

    Returns:
        The merged configuration.
    """
    return read_config(
        vendor=__init__conf__.LAYEREDCONF_VENDOR,
        app=__init__conf__.LAYEREDCONF_APP,
        slug=__init__conf__.LAYEREDCONF_SLUG,
        profile=profile,
        default_file=get_default_config_path(),
        start_dir=start_dir,
    )


def _problem_lines(error: ValidationError) -> str:
    lines: list[str] = []
    for item in error.errors(include_input=False, include_url=False):
        location = ".".join(str(part) for part in item["loc"])
        lines.append(f"amazon.{location}: {item['msg']}" if location else f"amazon: {item['msg']}")
    return "; ".join(lines)


def load_settings(config: Config | None = None) -> AmazonSettings:
    """Return the ``[amazon]`` section as settings.

    Args:
        config: The merged configuration; :func:`get_config` when None.

    Returns:
        The settings.

    Raises:
        ConfigurationError: A value is not valid; the message names each key and reason, never a value.
    """
    section: object = (config if config is not None else get_config()).get("amazon", default={})
    return settings_from_section(section)


def settings_from_section(section: object) -> AmazonSettings:
    """Validate an ``[amazon]`` section already read from somewhere.

    Args:
        section: The section's mapping (nested tables as nested mappings).

    Returns:
        The settings.

    Raises:
        ConfigurationError: A value is not valid; the message names each key and reason, never a value.

    Examples:
        >>> settings_from_section({"region": "eu"}).region
        <Region.EU: 'EU'>
        >>> settings_from_section({"region": "XX"})
        Traceback (most recent call last):
        ...
        lib_amazon_api.config.ConfigurationError: invalid [amazon] configuration: amazon.region: Input should be 'NA', 'EU' or 'FE'
    """
    try:
        return AmazonSettings.model_validate(section)
    except ValidationError as exc:
        problems = _problem_lines(exc)
    raise ConfigurationError(f"invalid [amazon] configuration: {problems}")


def _absolute_folder(variable: str) -> Path | None:
    # The XDG base directory spec calls a relative value invalid, to be ignored: taken as it is,
    # each working directory would get its own cache file, as a relative configured path would.
    value = os.environ.get(variable)
    return Path(value) if value and Path(value).is_absolute() else None


def default_token_cache_path() -> Path:
    """Return the per-user cache file for access tokens.

    Linux uses ``$XDG_CACHE_HOME`` (else ``~/.cache``) and Windows ``%LOCALAPPDATA%`` (else
    ``~/AppData/Local``), each with a ``lib_amazon_api`` folder. A variable holding a relative
    path is ignored, as an unset one is.
    """
    if sys.platform == "win32":
        base = _absolute_folder("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    else:
        base = _absolute_folder("XDG_CACHE_HOME") or Path.home() / ".cache"
    return base / _CACHE_DIR_NAME / _CACHE_FILE_NAME

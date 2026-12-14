"""The ``[amazon]`` configuration: bundled defaults, layering, validation and redaction."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

import pytest
import rtoml
from lib_layered_config import read_config
from pydantic import BaseModel

from lib_amazon_api import __init__conf__
from lib_amazon_api.config import (
    AmazonSettings,
    ConfigurationError,
    DocumentSettings,
    RestrictedDataSettings,
    default_token_cache_path,
    get_default_config_path,
    load_settings,
    settings_from_section,
)
from lib_amazon_api.domain import DocumentLimits, GrantlessScope, Region
from lib_amazon_api.domain.marketplaces import resolve_marketplace
from lib_amazon_api.domain.restricted import DataElement

if TYPE_CHECKING:
    from pathlib import Path

    from lib_layered_config import Config

SECRET = "the-client-secret"
ENV_PREFIX = __init__conf__.LAYEREDCONF_SLUG.upper() + "___AMAZON__"


@pytest.fixture(autouse=True)
def _no_exported_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start every test without the developer's own ``LIB_AMAZON_API___*`` variables.

    docs/integration-tests.md has contributors export their sandbox credentials that way;
    the environment outranks every file layer, so one exported key would change what these tests
    read. A test sets the variables it means after this ran.
    """
    prefix = __init__conf__.LAYEREDCONF_SLUG.upper() + "___"
    for name in [name for name in os.environ if name.upper().startswith(prefix)]:
        monkeypatch.delenv(name)


def _isolated_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    """Read the real layers with every location pointed into ``tmp_path``."""
    for name in ("XDG_CONFIG_HOME", "XDG_CONFIG_DIRS", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    for name in ("LIB_LAYERED_CONFIG_ETC", "LIB_LAYERED_CONFIG_MAC_APP_ROOT", "LIB_LAYERED_CONFIG_MAC_HOME_ROOT"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    return read_config(
        vendor=__init__conf__.LAYEREDCONF_VENDOR,
        app=__init__conf__.LAYEREDCONF_APP,
        slug=__init__conf__.LAYEREDCONF_SLUG,
        default_file=get_default_config_path(),
        start_dir=str(tmp_path),
    )


@pytest.mark.os_agnostic
def test_the_bundled_defaults_load_as_settings_with_nothing_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = load_settings(_isolated_config(tmp_path, monkeypatch))

    assert (settings.client_id, settings.region, settings.refresh_token, settings.marketplace_ids) == (None, None, None, ())
    assert settings.token_cache.path is None
    assert settings.http.max_retries == 4
    assert settings.documents == DocumentSettings(max_retries=4, backoff_base=1.0, backoff_cap=30.0, max_document_bytes=33554432, max_row_bytes=1048576)
    assert settings.documents.limits == DocumentLimits(max_document_bytes=32 * 1024 * 1024, max_row_bytes=1024 * 1024)
    assert settings.restricted_data == RestrictedDataSettings()
    assert settings.restricted_data.data_elements == (DataElement.BUYER_INFO, DataElement.SHIPPING_ADDRESS)
    assert settings.restricted_data.report_documents is False


def _bundled() -> dict[str, Any]:
    data: dict[str, Any] = rtoml.loads((get_default_config_path().parent / "defaultconfig.d" / "20-amazon.toml").read_text(encoding="utf-8"))
    amazon: dict[str, Any] = data["amazon"]
    return amazon


def _sections() -> dict[str, type[BaseModel]]:
    """Each sub-section of ``[amazon]`` by name, with its settings class."""
    return {name: kind for name, field in AmazonSettings.model_fields.items() if isinstance(kind := field.annotation, type) and issubclass(kind, BaseModel)}


@pytest.mark.os_agnostic
def test_every_bundled_key_is_a_settings_field() -> None:
    amazon = _bundled()

    assert set(amazon) == set(AmazonSettings.model_fields)
    assert set(_sections()) >= {"token_cache", "http", "documents", "restricted_data"}
    for name, kind in _sections().items():
        assert set(amazon[name]) == set(kind.model_fields), name


@pytest.mark.os_agnostic
def test_the_bundled_file_states_every_model_default() -> None:
    # The file documents each default with its unit and bounds; the model is what a caller who
    # builds AmazonSettings() or passes a partial section gets. They must name the same values.
    bundled = settings_from_section(_bundled())

    assert bundled == AmazonSettings()
    for name, kind in _sections().items():
        assert getattr(bundled, name) == kind(), name


@pytest.mark.os_agnostic
def test_environment_values_reach_the_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_PREFIX + "REGION", "eu")
    monkeypatch.setenv(ENV_PREFIX + "MARKETPLACE_IDS", "DE, FR")
    monkeypatch.setenv(ENV_PREFIX + "HTTP__MAX_RETRIES", "7")
    monkeypatch.setenv(ENV_PREFIX + "DOCUMENTS__MAX_RETRIES", "9")
    monkeypatch.setenv(ENV_PREFIX + "DOCUMENTS__BACKOFF_BASE", "0.25")
    monkeypatch.setenv(ENV_PREFIX + "DOCUMENTS__BACKOFF_CAP", "12")
    monkeypatch.setenv(ENV_PREFIX + "DOCUMENTS__MAX_DOCUMENT_BYTES", "1000")
    monkeypatch.setenv(ENV_PREFIX + "DOCUMENTS__MAX_ROW_BYTES", "200")
    monkeypatch.setenv(ENV_PREFIX + "SANDBOX", "true")
    monkeypatch.setenv(ENV_PREFIX + "RESTRICTED_DATA__DATA_ELEMENTS", "buyerTaxInformation, buyerInfo")

    settings = load_settings(_isolated_config(tmp_path, monkeypatch))

    assert settings.region is Region.EU
    assert [m.code for m in settings.marketplace_ids] == ["DE", "FR"]
    assert (settings.http.max_retries, settings.sandbox) == (7, True)
    assert settings.documents == DocumentSettings(max_retries=9, backoff_base=0.25, backoff_cap=12.0, max_document_bytes=1000, max_row_bytes=200)
    assert settings.documents.limits == DocumentLimits(max_document_bytes=1000, max_row_bytes=200)
    assert settings.restricted_data.data_elements == (DataElement.BUYER_TAX_INFORMATION, DataElement.BUYER_INFO)


@pytest.mark.os_agnostic
def test_a_dotenv_file_in_the_start_directory_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("AMAZON__CLIENT_ID=from-dotenv\nAMAZON__SELLER_ID=S1\n", encoding="utf-8")

    settings = load_settings(_isolated_config(tmp_path, monkeypatch))

    assert (settings.client_id, settings.seller_id) == ("from-dotenv", "S1")


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("section", "key"),
    [
        ({"region": "XX"}, "amazon.region"),
        ({"marketplace_ids": ["DE", "ZZ"]}, "amazon.marketplace_ids"),
        ({"http": {"max_retries": -1}}, "amazon.http.max_retries"),
        ({"http": {"call_timeout": 0}}, "amazon.http.call_timeout"),
        ({"http": {"call_timeout": 2147484}}, "amazon.http.call_timeout"),
        ({"documents": {"max_retries": 21}}, "amazon.documents.max_retries"),
        ({"documents": {"max_retries": -1}}, "amazon.documents.max_retries"),
        ({"documents": {"backoff_base": 0}}, "amazon.documents.backoff_base"),
        ({"documents": {"backoff_cap": 3601}}, "amazon.documents.backoff_cap"),
        ({"documents": {"max_document_bytes": 0}}, "amazon.documents.max_document_bytes"),
        ({"documents": {"max_row_bytes": 1024**4 + 1}}, "amazon.documents.max_row_bytes"),
        ({"documents": {"retries": 3}}, "amazon.documents.retries"),
        ({"token_cache": {"refresh_margin": 4000}}, "amazon.token_cache.refresh_margin"),
        ({"restricted_data": {"data_elements": "buyerInfo,emailAddress"}}, "amazon.restricted_data.data_elements"),
        ({"endpoint": "https://elsewhere.example"}, "amazon.endpoint"),
    ],
)
def test_an_invalid_value_is_refused_naming_the_key(section: dict[str, Any], key: str) -> None:
    with pytest.raises(ConfigurationError, match=key.replace(".", r"\.")):
        settings_from_section(section)


@pytest.mark.os_agnostic
def test_a_token_cache_path_starting_with_a_tilde_is_expanded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))

    settings = settings_from_section({"token_cache": {"path": "~/amazon/lwa_tokens.json"}})

    assert settings.token_cache.path == tmp_path / "amazon" / "lwa_tokens.json"


@pytest.mark.os_agnostic
@pytest.mark.parametrize("path", ["lwa_tokens.json", "cache/lwa_tokens.json", "./lwa_tokens.json"])
def test_a_relative_token_cache_path_is_refused(path: str) -> None:
    with pytest.raises(ConfigurationError, match=r"amazon\.token_cache\.path: Value error, must be an absolute path"):
        settings_from_section({"token_cache": {"path": path}})


@pytest.mark.os_agnostic
def test_an_absolute_token_cache_path_is_kept(tmp_path: Path) -> None:
    assert settings_from_section({"token_cache": {"path": str(tmp_path / "t.json")}}).token_cache.path == tmp_path / "t.json"


@pytest.mark.os_agnostic
def test_a_refusal_never_repeats_a_secret_value() -> None:
    with pytest.raises(ConfigurationError) as caught:
        settings_from_section({"client_secret": SECRET, "http": {"request_timeout": "soon"}})

    assert SECRET not in str(caught.value)
    assert "soon" not in str(caught.value)


@pytest.mark.os_agnostic
def test_a_store_of_another_region_is_refused_by_its_position() -> None:
    with pytest.raises(ConfigurationError, match=r"amazon\.marketplace_ids: Value error, entry 2 is a store of another region than EU"):
        settings_from_section({"region": "EU", "marketplace_ids": ["DE", "US"]})

    assert [m.code for m in settings_from_section({"region": "NA", "marketplace_ids": ["US", "CA"]}).marketplace_ids] == ["US", "CA"]
    assert [m.code for m in settings_from_section({"marketplace_ids": ["DE", "US"]}).marketplace_ids] == ["DE", "US"]


@pytest.mark.os_agnostic
def test_a_non_amazon_marketplace_is_configured_by_its_code_or_its_id() -> None:
    settings = settings_from_section({"region": "EU", "marketplace_ids": ["DE", "de-nonamazon", "A1ZFFQZ3HTUKT9"]})

    assert [(m.code, m.marketplace_id) for m in settings.marketplace_ids] == [
        ("DE", "A1PA6795UKMFR9"),
        ("DE-NONAMAZON", "A38D8NSA03LJTC"),
        ("FR-NONAMAZON", "A1ZFFQZ3HTUKT9"),
    ]
    with pytest.raises(ConfigurationError, match=r"entry 1 is a store of another region than NA"):
        settings_from_section({"region": "NA", "marketplace_ids": ["UK-NONAMAZON"]})


@pytest.mark.os_agnostic
def test_an_unknown_marketplace_is_refused_by_its_position_without_its_value() -> None:
    with pytest.raises(ConfigurationError) as caught:
        settings_from_section({"marketplace_ids": ["DE", "VALUE-PASTED-INTO-THE-WRONG-KEY"]})

    message = str(caught.value)
    assert "VALUE-PASTED-INTO-THE-WRONG-KEY" not in message
    assert "amazon.marketplace_ids: Value error, entry 2 names no known marketplace: give a code such as DE or a marketplace id" in message


@pytest.mark.os_agnostic
def test_secrets_are_redacted_in_the_settings_repr() -> None:
    settings = AmazonSettings.model_validate({"client_id": "app", "client_secret": SECRET, "refresh_token": "refresh-value"})

    assert SECRET not in repr(settings)
    assert "refresh-value" not in repr(settings)
    assert settings.credentials().client_secret == SECRET


@pytest.mark.os_agnostic
def test_missing_credentials_or_region_are_named() -> None:
    with pytest.raises(ConfigurationError, match="client_id and client_secret"):
        AmazonSettings().credentials()
    with pytest.raises(ConfigurationError, match="region"):
        AmazonSettings().required_region()


@pytest.mark.os_agnostic
def test_the_rate_limit_partner_is_the_scope_the_seller_or_the_token_hash() -> None:
    settings = AmazonSettings.model_validate({"client_id": "app", "client_secret": "s", "refresh_token": "r"})

    assert settings.partner(GrantlessScope.NOTIFICATIONS) == "sellingpartnerapi::notifications"
    assert settings.partner(None).startswith("app:refresh:")
    assert settings.model_copy(update={"seller_id": "S1"}).partner(None) == "S1"


@pytest.mark.os_agnostic
def test_the_token_cache_lives_in_the_user_cache_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    path = default_token_cache_path()

    assert path.name == "lwa_tokens.json"
    assert path.parent.name == "lib_amazon_api"


@pytest.mark.os_agnostic
@pytest.mark.parametrize("relative", ["rel/cache", "."])
def test_a_relative_user_cache_folder_variable_is_ignored(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, relative: str) -> None:
    # The XDG base directory spec: a relative value is invalid and to be ignored. Taken as it is,
    # each working directory would get its own cache file, which a configured path may not do either.
    for name in ("XDG_CACHE_HOME", "LOCALAPPDATA"):
        monkeypatch.setenv(name, relative)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))

    path = default_token_cache_path()

    assert path.is_absolute()
    assert tmp_path in path.parents


_UNKNOWN_HOME = r"amazon\.token_cache\.path: Value error, starts with ~ but the home directory is unknown; give an absolute path"


@pytest.mark.os_posix
def test_a_token_cache_path_under_an_unknown_user_s_home_is_refused() -> None:
    with pytest.raises(ConfigurationError, match=_UNKNOWN_HOME):
        settings_from_section({"token_cache": {"path": "~nosuchuser-lib-amazon-api/lwa_tokens.json"}})


@pytest.mark.os_windows
def test_a_token_cache_path_starting_with_a_tilde_is_refused_without_a_home(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("USERPROFILE", "HOMEPATH", "HOMEDRIVE", "HOME"):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(ConfigurationError, match=_UNKNOWN_HOME):
        settings_from_section({"token_cache": {"path": "~/lwa_tokens.json"}})


@pytest.mark.os_agnostic
@pytest.mark.parametrize("section", ["http", "documents"])
def test_a_backoff_base_above_its_cap_is_refused_when_the_settings_load(section: str) -> None:
    with pytest.raises(ConfigurationError) as caught:
        settings_from_section({section: {"backoff_base": 50, "backoff_cap": 10}})

    assert str(caught.value) == f"invalid [amazon] configuration: amazon.{section}: Value error, backoff_base must not exceed backoff_cap"


@pytest.mark.os_agnostic
@pytest.mark.parametrize("section", ["http", "documents"])
def test_a_backoff_base_equal_to_its_cap_is_kept(section: str) -> None:
    settings = settings_from_section({section: {"backoff_base": 10, "backoff_cap": 10}})

    assert (getattr(settings, section).backoff_base, getattr(settings, section).backoff_cap) == (10.0, 10.0)


@pytest.mark.os_agnostic
def test_the_configured_stores_are_resolved_once_when_the_settings_load() -> None:
    settings = settings_from_section({"region": "EU", "marketplace_ids": "de, A13V1IB3VIYZZH"})

    assert settings.marketplace_ids == (resolve_marketplace("DE"), resolve_marketplace("FR"))


@pytest.mark.os_agnostic
@pytest.mark.parametrize("blank", [None, "", "  "])
def test_an_unset_text_setting_is_none(blank: str | None) -> None:
    section = {"client_id": blank, "client_secret": blank, "seller_id": blank, "application": blank}

    settings = settings_from_section({key: value for key, value in section.items() if value is not None})

    assert (settings.client_id, settings.client_secret, settings.seller_id, settings.application) == (None, None, None, None)


@pytest.mark.os_agnostic
def test_the_settings_dump_validates_back_to_the_same_settings() -> None:
    settings = settings_from_section(
        {"client_id": "app", "client_secret": SECRET, "region": "EU", "marketplace_ids": ["DE", "FR-NONAMAZON"], "seller_id": "S1", "application": "Shop/1.0"}
    )

    assert settings_from_section(settings.model_dump()) == settings
    assert settings.model_dump()["marketplace_ids"] == ("A1PA6795UKMFR9", "A1ZFFQZ3HTUKT9")


@pytest.mark.os_agnostic
def test_a_refusal_escapes_the_control_characters_of_a_key_it_names() -> None:
    with pytest.raises(ConfigurationError) as caught:
        settings_from_section({"http": {"retries\nINFO forged": 1}})

    assert str(caught.value) == "invalid [amazon] configuration: amazon.http.retries\\u000aINFO forged: Extra inputs are not permitted"

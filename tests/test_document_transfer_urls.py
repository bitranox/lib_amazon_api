"""Which presigned URLs a document transfer reaches: https always, plain http only beside a local SP-API endpoint."""

from __future__ import annotations

import pytest
from sp_api_fakes import Reply, make_settings, running_server

from lib_amazon_api.composition import TransportOverrides, create_document_transfer
from lib_amazon_api.domain import DocumentError


@pytest.mark.os_agnostic
def test_a_production_transfer_refuses_an_answer_naming_a_plain_http_loopback_url() -> None:
    with running_server([Reply(body=b"secret")]) as storage:
        transfer = storage.owns(create_document_transfer(make_settings(), overrides=TransportOverrides(endpoint="https://sp.example")))
        with pytest.raises(DocumentError) as caught:
            list(transfer.download(storage.url + "/download"))
    assert str(caught.value) == "a document URL must be an https URL"
    assert storage.requests == []


@pytest.mark.os_agnostic
def test_a_transfer_with_no_overrides_refuses_plain_http() -> None:
    with running_server([Reply(body=b"secret")]) as storage:
        transfer = storage.owns(create_document_transfer(make_settings()))
        with pytest.raises(DocumentError):
            list(transfer.download(storage.url + "/download"))
    assert storage.requests == []


@pytest.mark.os_agnostic
def test_a_transfer_beside_a_local_sp_api_endpoint_reaches_a_local_storage() -> None:
    with running_server([Reply(body=b"content")]) as storage:
        transfer = storage.owns(create_document_transfer(make_settings(), overrides=TransportOverrides(endpoint=storage.url)))
        assert b"".join(transfer.download(storage.url + "/download")) == b"content"


@pytest.mark.os_agnostic
def test_a_local_transfer_still_refuses_plain_http_to_another_host() -> None:
    with running_server([Reply(body=b"content")]) as storage:
        transfer = storage.owns(create_document_transfer(make_settings(), overrides=TransportOverrides(endpoint=storage.url)))
        with pytest.raises(DocumentError) as caught:
            list(transfer.download("http://198.51.100.7/download"))
    assert str(caught.value) == "a document URL must be an https URL (http only for a loopback host)"

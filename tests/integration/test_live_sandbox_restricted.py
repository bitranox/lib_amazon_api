"""What the sandbox run cannot check yet: Restricted Data Tokens.

A sandbox call to a restricted operation takes a Restricted Data Token from the PRODUCTION Tokens
API (sp-api-facts.md, section 3), and these tests call no production host. The static entries of
restricted operations still run in test_live_sandbox_static, sent with the access token
(``[amazon.restricted_data] enabled = false``); what stays open is the token path itself.
"""

from __future__ import annotations

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.local_only, pytest.mark.os_agnostic]

_NEEDS_PRODUCTION = "needs a Restricted Data Token from the production Tokens API; no production call is made until the maintainer allows it"


@pytest.mark.skip(reason=_NEEDS_PRODUCTION)
def test_a_restricted_operation_goes_with_a_token_the_production_tokens_api_issued() -> None:
    """Orders v0 getOrder in the sandbox with an RDT requested from production."""


@pytest.mark.skip(reason=_NEEDS_PRODUCTION)
def test_the_tokens_api_grants_a_get_report_document_token_for_a_restricted_report_document() -> None:
    """A concrete ``/reports/2021-06-30/documents/<id>`` path of a restricted report type is granted.

    Amazon's page allows only a specific path for getReportDocument; production answered the
    document of a settlement report (not restricted) with 400 "Invalid or unsupported document ID
    found". What it answers for a restricted report needs such a report and its role.
    """

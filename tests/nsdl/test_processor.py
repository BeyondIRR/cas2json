# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2025-2026 BeyondIRR <https://beyondirr.com/>
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

"""
Account summary of NSDL statements: the account lines of each template, and how holders and the
DP / Client IDs attach to the accounts.

Older statements print the IDs on the line after the account; from October 2026 the account type
sits between the DP name and the IDs, so the account and its IDs read as one line.
"""

from decimal import Decimal

import pytest

from cas2json.nsdl.processor import NSDLProcessor
from cas2json.types import BasePageData


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("NSDL Demat Account 2 1,234.50", ("NSDL", 2, Decimal("1234.50"))),
        ("CDSL Demat Account 12 4,36,924.78", ("CDSL", 12, Decimal("436924.78"))),
        ("NSDL Demat Account DP ID:IN300000 Client ID:10000001 2 1,234.50", ("NSDL", 2, Decimal("1234.50"))),
        ("CDSL Demat Account DP ID:12000000 Client ID:00000001 12 4,36,924.78", ("CDSL", 12, Decimal("436924.78"))),
        ("NSDL Demat Account ACCOUNT HOLDER", None),
    ],
)
def test_account_line(line, expected):
    assert NSDLProcessor.extract_nsdl_cdsl_demat(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("DP ID:IN300000 Client ID:10000001", ("IN300000", "10000001")),
        ("DP ID : 12000000 Client ID: 00000001", ("12000000", "00000001")),
        ("NSDL Demat Account DP ID:IN300000 Client ID:10000001 2 1,234.50", ("IN300000", "10000001")),
        ("ALPHA BANK LIMITED", None),
    ],
)
def test_dp_and_client_id(line, expected):
    assert NSDLProcessor.extract_dp_client_id(line) == expected


@pytest.mark.parametrize(
    "lines",
    [
        (
            "ALPHA BRAVO (PAN:ABXXXXXX1C)",
            "ALPHA BANK LIMITED",
            "NSDL Demat Account 2 1,234.50",
            "DP ID:IN300000 Client ID:10000001",
            "BRAVO BROKING LIMITED",
            "CDSL Demat Account 3 2,000.00",
            "DP ID:12000000 Client ID:00000001",
            "Mutual Fund Folios 1 Folios 2 3,000.00",
        ),
        (
            "ALPHA BRAVO [ABXXXXXX1C]",
            "ALPHA BANK LIMITED",
            "NSDL Demat Account DP ID:IN300000 Client ID:10000001 2 1,234.50",
            "BRAVO BROKING LIMITED",
            "CDSL Demat Account DP ID:12000000 Client ID:00000001 3 2,000.00",
            "Mutual Fund Folios 1 Folios 2 3,000.00",
        ),
    ],
    ids=["ids-on-next-line", "ids-on-account-line"],
)
def test_summary_accounts_carry_their_ids_and_holders(lines):
    page = BasePageData(lines_data=[(line, []) for line in lines], width=595, height=842)
    data = NSDLProcessor().process_statement([page])

    accounts = {(account.ac_type, account.dp_id, account.client_id): account for account in data.accounts}
    assert set(accounts) == {("NSDL", "IN300000", "10000001"), ("CDSL", "12000000", "00000001"), ("MF", "", "")}
    nsdl, cdsl = accounts["NSDL", "IN300000", "10000001"], accounts["CDSL", "12000000", "00000001"]
    assert (nsdl.name, nsdl.schemes_count, nsdl.units) == ("ALPHA BANK LIMITED", 2, Decimal("1234.50"))
    assert (cdsl.name, cdsl.schemes_count, cdsl.units) == ("BRAVO BROKING LIMITED", 3, Decimal("2000.00"))
    for account in (nsdl, cdsl):
        assert [(holder.name, holder.pan) for holder in account.holders] == [("ALPHA BRAVO", "ABXXXXXX1C")]

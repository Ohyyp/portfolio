# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from pathlib import Path

from helpers import har_entry


def sample_robinhood_entries(
    *,
    include_roth_positions: bool = False,
    include_crypto: bool = True,
    include_shell_traditional: bool = True,
    with_auth: bool = False,
    derivatives: tuple[str, str] = ("450.25", "-50.00"),
) -> list[dict[str, object]]:
    cid = "11111111-2222-3333-4444-555555555555"
    rhd = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    nid = "99999999-8888-7777-6666-555555555555"
    headers = [{"name": "Authorization", "value": "Bearer secret"}] if with_auth else []
    account_rows = [
        {"account_number": "100000001", "brokerage_account_type": "individual", "portfolio_cash": "-1250.50"},
        {"account_number": "200000002", "brokerage_account_type": "ira_roth", "portfolio_cash": "0.0000"},
    ]
    if include_shell_traditional:
        account_rows.append(
            {"account_number": "300000003", "brokerage_account_type": "ira_traditional", "portfolio_cash": "0.0000"}
        )
    entries = [
        har_entry(
            "https://api.robinhood.com/accounts/?default_to_all_accounts=true",
            {"results": account_rows},
            headers=headers,
        ),
        har_entry(
            "https://bonfire.robinhood.com/accounts/unified/",
            {
                "results": [
                    {
                        "account_number": "100000001",
                        "brokerage_account_type": "individual",
                        "has_futures_account": True,
                    },
                    {"account_number": "200000002", "brokerage_account_type": "ira_roth", "has_futures_account": False},
                ]
            },
        ),
        har_entry(
            "https://api.robinhood.com/positions/?account_number=100000001&nonzero=true",
            {
                "results": [
                    {"symbol": s, "quantity": q, "account_number": "100000001"}
                    for s, q in (
                        ("CORE", "12.50000000"),
                        ("EXTRA_ETF", "5.00000000"),
                        ("BRK.B", "1.00000000"),
                        ("STOCK", "4.00000000"),
                        ("NEW_EQ", "0.12500000"),
                        ("ZEROED", "0.00000000"),
                    )
                ]
            },
        ),
        har_entry(
            "https://bonfire.robinhood.com/portfolio/account/100000001/live",
            {
                "account_number": "100000001",
                "brokerage_cash": "-1250.5000",
                "futures_market_value": derivatives[0],
                "option_market_value": derivatives[1],
                "forex_market_value": "300.00",
                "equity_market_value": "2000.00",
                "deposit_adjusted_market_value": "1449.75",
            },
        ),
        har_entry(
            f"https://api.robinhood.com/marketdata/futures/quotes/v1/?ids={cid}",
            {
                "status": "SUCCESS",
                "data": [{"status": "SUCCESS", "data": {"instrument_id": cid, "symbol": "/MICROZ26:XCME"}}],
            },
        ),
        har_entry(
            f"https://api.robinhood.com/ceres/v1/accounts/{rhd}/aggregated_positions",
            {"results": [{"accountId": rhd, "contractId": cid, "quantity": "2"}]},
        ),
        har_entry(
            f"https://api.robinhood.com/ceres/v1/accounts/{rhd}/aggregated_positions?contractType=EVENT_CONTRACT",
            {"results": []},
        ),
    ]
    if include_crypto:
        entries.extend(
            [
                har_entry(
                    "https://nummus.robinhood.com/accounts/?default_to_all_accounts=true",
                    {"results": [{"id": nid, "rhs_account_number": "100000001"}]},
                ),
                har_entry(
                    f"https://nummus.robinhood.com/holdings/?account_id={nid}&nonzero=true",
                    {
                        "results": [
                            {"account_id": nid, "currency": {"code": "BTC"}, "quantity": "0.016000000000000000"},
                            {"account_id": nid, "currency": {"code": "ETH"}, "quantity": "0.000000000000000000"},
                        ]
                    },
                ),
            ]
        )
    if include_roth_positions:
        entries.append(
            har_entry(
                "https://api.robinhood.com/positions/?account_number=200000002&nonzero=true",
                {"results": [{"symbol": "CORE", "quantity": "7.25000000", "account_number": "200000002"}]},
            )
        )
    return entries


def sample_multi_broker_config(path: Path) -> Path:
    path.write_text(
        """[strategy.core]
CORE = 100

[strategy.satellite]
STOCK = 10

[accounts.robinhood.individual]
leverage_amount = 5000
leverage_mode = "min"
blocked_assets = ["CORE"]

[accounts.robinhood.individual.futures]
MICRO = 1

[accounts.robinhood.individual.fixed_assets]
CASH = -100
EXTRA_ETF = 5
CORE = 10

STOCK = 2

[accounts.robinhood.roth_ira.fixed_assets]
CORE = 5

[accounts.fidelity.401k.fixed_assets]
CASH = -500
CORE = 20

[accounts.fidelity.individual]
blocked_assets = ["STOCK"]

[accounts.fidelity.individual.fixed_assets]
CASH = 100
CORE = 5

STOCK = 10

[accounts.fidelity.roth_401k.fixed_assets]
CORE = 12

[accounts.fidelity.hsa.fixed_assets]
CORE = 3

[accounts.charles_schwab.individual.fixed_assets]
ALT = 50

[instruments.substitutions]
OLD = "CORE"

[instruments.futures.MICRO]
quote = "MICRO=F"
multiplier = 5
target = "CORE"
""",
        encoding="utf-8",
    )
    return path


def write_fidelity_csv(path: Path, *, include_extra_cma: bool = False, single_account_only: bool = False) -> Path:
    lines = [
        "Account number,Account name,Symbol,Description,Quantity,Last price,Last price change,Current value,"
        "Today's gain/loss dollar,Today's gain/loss percent,Total gain/loss dollar,Total gain/loss percent,"
        "Percent of account,Cost basis total,Average cost basis,Type",
        "Z00000001,Individual - TOD,SPAXX**,HELD IN MONEY MARKET,,,,$2500.00,,,,,10.00%,,,Cash,",
        "Z00000001,Individual - TOD,Pending Activity,Pending Activity,,,,-$150.25,,,,,,,,Cash,",
        "Z00000001,Individual - TOD,CORE,CORE ETF,10,$100.00,,$1000.00,,,,,,,,Cash,",
        "Z00000001,Individual - TOD,CORE,CORE ETF,2.5,$100.00,,$250.00,,,,,,,,Margin,",
        "Z00000001,Individual - TOD,BRK.B,BERKSHIRE HATHAWAY,3,$450.00,,$1350.00,,,,,,,,Margin,",
        "Z00000001,Individual - TOD,STOCK,SAMPLE EQUITY,12,$200.00,,$2400.00,,,,,,,,Margin,",
    ]
    if not single_account_only:
        plan_row = (
            "10001,EXAMPLE PLAN,,BROKERAGELINK,95000.00,$1.00,$0.00,"
            "$95000.00,$0.00,0.00%,$0.00,0.00%,--,$95000.00,$1.00,,"
        )
        lines.extend(
            [
                plan_row,
                "600000001,BrokerageLink,FDRXX**,HELD IN MONEY MARKET,,,,$267.21,,,,,1.00%,,,Cash,",
                "600000001,BrokerageLink,CORE,CORE ETF,25,$100.00,,$2500.00,,,,,,,,Cash,",
                "600000002,BrokerageLink Roth,FDRXX**,HELD IN MONEY MARKET,,,,$0.13,,,,,0.00%,,,Cash,",
                "600000002,BrokerageLink Roth,CORE,CORE ETF,123.456,$100.00,,$12345.60,,,,,,,,Cash,",
                "200000003,Health Savings Account,FDRXX,HELD IN MONEY MARKET,,,,$180.50,,,,,3.00%,,,Cash,",
                "200000003,Health Savings Account,CORE,CORE ETF,45.678,$100.00,,$4567.80,,,,,,,,Cash,",
            ]
        )
    if include_extra_cma:
        lines.append("900000009,Cash Management,SPAXX**,HELD IN MONEY MARKET,,,,$500.00,,,,,100.00%,,,Cash,")
    lines.extend(
        [
            "",
            '"The data and information in this spreadsheet is provided to you solely for your use."',
            "",
            '"Brokerage services are provided by Fidelity Brokerage Services LLC."',
            "",
            '"Date downloaded Nov-27-2026 2:25 a.m ET"',
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def write_schwab_single_csv(
    path: Path, *, account_header: str = "Individual ...111", ticker: str = "ALT", qty: str = "75", cash: str = "$0.00"
) -> Path:
    path.write_text(
        "\n".join(
            [
                f'"Positions for account {account_header} as of 02:26 AM ET, 2026/11/27"',
                "",
                '"Symbol","Description","Qty (Quantity)","Price","Mkt Val (Market Value)","Asset Type"',
                f'"{ticker}","SAMPLE EQUITY","{qty}","600.00","$45,000.00","Equity"',
                f'"Cash & Cash Investments","--","--","--","{cash}","Cash and Money Market"',
                '"Positions Total","","--","--","$45,000.00","--"',
            ]
        ),
        encoding="utf-8",
    )
    return path


def write_schwab_all_accounts_csv(path: Path) -> Path:
    path.write_text(
        "\n".join(
            [
                '"Positions for All-Accounts as of 02:26 AM ET, 2026/11/27"',
                "",
                '"Individual ...111"',
                '"Symbol","Description","Qty (Quantity)","Price","Mkt Val (Market Value)","Asset Type"',
                '"ALT","SAMPLE EQUITY","1,250.5","$10.00","$12,505.00","Equity"',
                '"Cash & Cash Investments","--","--","--","($500.25)","Cash and Money Market"',
                '"Account Total","","--","--","$12,004.75","--"',
                "",
                '"Roth IRA ...222"',
                '"Symbol","Description","Qty (Quantity)","Price","Mkt Val (Market Value)","Asset Type"',
                '"CORE","CORE ETF","15","$100.00","$1,500.00","ETFs & Closed End Funds"',
                '"Cash & Cash Investments","--","--","--","-$25.50","Cash and Money Market"',
                '"Account Total","","--","--","$1,474.50","--"',
                "",
                '"Positions Total","","--","--","$13,479.25","--"',
            ]
        ),
        encoding="utf-8",
    )
    return path

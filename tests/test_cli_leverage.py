# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

import json
from decimal import Decimal

import pytest
from helpers import assert_no_forbidden_keys, make_config, quote, run_allocator

import portfolio_allocator
from configuration import Config


def test_run_calculates_account_leverage_from_total_portfolio_equity(monkeypatch, capsys) -> None:
    config = make_config(
        {"leveraged": {"money": 100, "leverage_rate": 10}, "other": {"money": 900}},
        satellite={"STOCK": 10},
        equity_lot_size=1,
    )
    report, _ = run_allocator(monkeypatch, capsys, config, {"CORE": quote(100, "ETF"), "STOCK": quote(10)})
    assert "| STOCK | STOCK | $10.00 | 11 |" in report and "**Leverage maximum:** 10% ($100.00)" in report
    assert "**Borrowed:** $10.00" in report and "**Cash:** -$10.00" in report and "**Equity:** $1,000.00" in report


@pytest.mark.parametrize(
    "core, satellite, expected_etf_lines",
    [
        (
            {"NEW": 50, "OTHER": 50},
            {"STOCK": 0},
            ["| OLD | OLD | $100.00 | 4 |", "| NEW | NEW | $100.00 | 1 |", "| OTHER | OTHER | $100.00 | 5 |"],
        ),
        (
            {"CORE": 100},
            {"NEW": 50},
            ["| OLD | OLD | $100.00 | 4 |", "| NEW | NEW | $100.00 | 1 |", "| CORE | CORE | $100.00 | 5 |"],
        ),
    ],
)
def test_run_counts_substitutes_for_core_and_satellite_targets(
    monkeypatch, capsys, core, satellite, expected_etf_lines
) -> None:
    money = 1001 if "OTHER" in core else 1000
    fixed = {"OLD": 4, **({"STOCK": 1} if "STOCK" in satellite else {})}
    config = make_config(
        {"account": {"money": money, "fixed_assets": fixed}},
        core=core,
        satellite=satellite,
        substitutions={"OLD": "NEW"},
    )
    market = {
        "CORE": quote(100, "ETF"),
        "NEW": quote(100, "ETF"),
        "OLD": quote(100, "ETF"),
        "OTHER": quote(100, "ETF"),
        "STOCK": quote(1),
    }
    report, _ = run_allocator(
        monkeypatch, capsys, config, {k: v for k, v in market.items() if k in {*core, *satellite, *fixed}}
    )
    assert all(line in report for line in expected_etf_lines)


def test_run_treats_substitution_sources_as_configured_etfs(monkeypatch, capsys) -> None:
    config = make_config({"account": {"fixed_assets": {"OLD": 1, "STOCK": 1}}}, substitutions={"OLD": "CORE"})
    market = {"CORE": quote(100, "ETF"), "OLD": quote(100, "EQUITY"), "STOCK": quote(1, "ETF")}
    out, err = run_allocator(monkeypatch, capsys, config, market)
    assert "configured ETF assets as ETFs: OLD" in err and "### ETFs" in out and "### Equities" not in out


@pytest.mark.parametrize("leverage", [{"leverage_amount": 20}, {"leverage_rate": 20}])
def test_minimum_mode_runs_end_to_end_and_shareable_hides_amounts(monkeypatch, capsys, leverage) -> None:
    config = make_config(
        brokers={"private_broker": {"private_account": {"money": 100, "leverage_mode": "min", **leverage}}},
        satellite={"UNUSED": 0},
        equity_lot_size=1,
    )
    market = {"CORE": quote(70, "ETF"), "UNUSED": quote(70)}
    full, _ = run_allocator(monkeypatch, capsys, config, market)
    assert "**Leverage minimum:**" in full and "**Borrowed:** $40.00" in full
    assert "| CORE | CORE | $70.00 | 1 | $70.00 |" in full and "| UNUSED | UNUSED | $70.00 | 1 | $70.00 |" in full
    shareable_raw, _ = run_allocator(monkeypatch, capsys, config, market, shareable=True)
    shareable = json.loads(shareable_raw)
    assert_no_forbidden_keys(shareable)
    assert shareable["summary"]["borrowingPct"] == 40.0
    assert all(p not in shareable_raw for p in ("Private Broker", "Private Account", "$20.00", "$40.00"))


@pytest.mark.parametrize(
    "account, market_dict, message",
    [
        (
            {
                "money": 100,
                "leverage_amount": 20,
                "leverage_mode": "min",
                "blocked_assets": ["CORE", "UNUSED"],
                "fixed_assets": {"UNUSED": 1},
            },
            {"CORE": quote(10, "ETF"), "UNUSED": quote(10)},
            "Cannot satisfy minimum borrowing",
        ),
        (
            {"money": 0, "leverage_amount": 20, "leverage_mode": "min"},
            {"CORE": quote(10, "ETF")},
            "base equity must be greater than zero",
        ),
    ],
)
def test_cli_domain_failures_return_1_without_output(monkeypatch, capsys, account, market_dict, message) -> None:
    config = make_config({"account": account}, satellite={"UNUSED": 0})
    monkeypatch.setattr(portfolio_allocator, "load_config", lambda path: config)
    monkeypatch.setattr(portfolio_allocator, "fetch_market_data", lambda tickers: market_dict)
    assert portfolio_allocator.main(["unused.toml"]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and message in captured.err


@pytest.mark.parametrize("mode", ["max", "min"])
@pytest.mark.parametrize("leverage", [{"leverage_amount": 20}, {"leverage_rate": 10}])
@pytest.mark.parametrize("cash_input", [False, True])
def test_existing_debt_above_target_keeps_account_and_reports_actual_leverage(
    monkeypatch, capsys, mode, leverage, cash_input
) -> None:
    borrower = {"fixed_assets": {"CORE": 14, "STOCK": 1}, "leverage_mode": mode, **leverage}
    borrower["fixed_assets"]["CASH"] = -50 if cash_input else None
    if not cash_input:
        borrower["fixed_assets"].pop("CASH")
        borrower["money"] = 100
    config = make_config(
        brokers={"private_broker": {"private_account": borrower, "funded_account": {"money": 100}}},
        core={"CORE": 50, "OTHER": 50},
        satellite={"STOCK": 50},
    )
    market = {"CORE": quote(10, "ETF"), "OTHER": quote(10, "ETF"), "STOCK": quote(10)}
    snapshots = []
    orig = portfolio_allocator.print_report
    monkeypatch.setattr(
        portfolio_allocator,
        "print_report",
        lambda states, *a, **kw: (
            snapshots.append([(s.holdings.copy(), s.free_cash, s.base_money) for s in states]),
            orig(states, *a, **kw),
        ),
    )
    out, err = run_allocator(monkeypatch, capsys, config, market)
    assert err == "" and snapshots[-1] == [({"CORE": 14, "STOCK": 1}, -50, 100), ({"OTHER": 10}, 0, 100)]
    assert "| Borrowing / equity | $50.00 | 25.00% |" in out and "| Borrowing / equity | $50.00 | 50.00% |" in out
    assert "| Exposure / equity | $250.00 | 125.00% |" in out
    label, budget = (
        ("minimum" if mode == "min" else "maximum"),
        ("10% ($20.00)" if "leverage_rate" in leverage else "$20.00"),
    )
    assert f"**Leverage {label}:** {budget} · **Borrowed:** $50.00" in out

    pub_out, pub_err = run_allocator(monkeypatch, capsys, config, market, shareable=True)
    assert pub_err == "" and snapshots[-1] == snapshots[0]
    pub_json = json.loads(pub_out)
    assert_no_forbidden_keys(pub_json)
    assert pub_json["summary"]["borrowingPct"] == 25.0 and pub_json["summary"]["totalExposurePct"] == 125.0
    assert all(p not in pub_out for p in ("Private Broker", "Private Account", "Funded Account", "20.00", "50.00"))


@pytest.mark.parametrize("threshold, expected_shares, expected_debt", [(50, 14, 50), (10, 11, 20)])
def test_existing_debt_is_not_added_to_equity_or_borrowed_twice(
    monkeypatch, capsys, threshold, expected_shares, expected_debt
) -> None:
    config = make_config(
        {
            "account": {
                "money": 100,
                "fixed_assets": {"CORE": 11, "UNUSED": 1},
                "leverage_amount": threshold,
                "leverage_mode": "min",
            }
        },
        satellite={"UNUSED": 0},
    )
    market = {"CORE": quote(10, "ETF"), "UNUSED": quote(10)}
    full, _ = run_allocator(monkeypatch, capsys, config, market)
    assert "**Equity:** $100.00" in full and f"**Borrowed:** ${expected_debt}.00" in full
    assert f"| CORE | CORE | $10.00 | {expected_shares} |" in full
    pub_raw, _ = run_allocator(monkeypatch, capsys, config, market, shareable=True)
    public = json.loads(pub_raw)
    assert_no_forbidden_keys(public)
    assert public["summary"]["borrowingPct"] == float(expected_debt)


@pytest.mark.parametrize("shareable", [False, True])
def test_fixed_cash_can_be_allocated_and_matches_an_explicit_equity_snapshot(monkeypatch, capsys, shareable) -> None:
    config = make_config(
        {
            "borrower": {
                "money": 1000,
                "fixed_assets": {"CORE": 2, "STOCK": Decimal("0.25")},
                "leverage_amount": 200,
                "leverage_mode": "min",
                "futures": {"MICRO": 1},
            },
            "other": {"money": 300, "fixed_assets": {"CORE": 2}},
        },
        satellite={"STOCK": 50},
        equity_lot_size=1,
        futures={"MICRO": {"quote": "MICRO=F", "multiplier": 2, "target": "CORE"}},
    )
    market = {"CORE": quote(100, "ETF"), "STOCK": quote(40), "MICRO=F": quote(100, "FUTURE")}
    original, _ = run_allocator(monkeypatch, capsys, config, market, shareable=shareable)
    data = config.model_dump()
    for account in data["accounts"]["broker"].values():
        value = sum((shares * market[ticker].price for ticker, shares in account["fixed_assets"].items()), Decimal(0))
        account["fixed_assets"]["CASH"] = account.pop("money") - value
    rerun, _ = run_allocator(monkeypatch, capsys, Config.model_validate(data), market, shareable=shareable)
    if shareable:
        orig_json, rerun_json = json.loads(original), json.loads(rerun)
        orig_json["summary"].pop("updatedAt")
        rerun_json["summary"].pop("updatedAt")
        assert rerun_json == orig_json
    else:
        assert rerun == original and "| CASH |" not in original and "| STOCK | STOCK | $40.00 | 21.250 |" in original


@pytest.mark.parametrize("cash", ["0", "-20", "50.123456"])
def test_negative_or_positive_cash_preserves_existing_debt_and_equity_without_money(monkeypatch, capsys, cash) -> None:
    account = {"money": Decimal(120) + Decimal(cash), "fixed_assets": {"CORE": 12}, "leverage_amount": 50}
    market = {"CORE": quote(10, "ETF"), "STOCK": quote(10)}
    original, _ = run_allocator(monkeypatch, capsys, make_config({"account": account}), market)
    account.pop("money")
    account["fixed_assets"]["CASH"] = Decimal(cash)
    rerun, _ = run_allocator(monkeypatch, capsys, make_config({"account": account}), market)
    assert rerun == original

# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

import re
from decimal import Decimal
from pathlib import Path

import pytest
from helpers import har_entry, write_har
from sync_fixtures import (
    sample_multi_broker_config,
    sample_robinhood_entries,
    write_fidelity_csv,
    write_schwab_all_accounts_csv,
    write_schwab_single_csv,
)

import portfolio_sync
from configuration import load_config


def test_fidelity_csv_all_accounts_and_skips_missing_accounts(tmp_path, capsys) -> None:
    csv_all = write_fidelity_csv(tmp_path / "Portfolio_Positions.csv", include_extra_cma=True)
    config_path = sample_multi_broker_config(tmp_path / "config.toml")
    assert portfolio_sync.main([str(csv_all), str(config_path)]) == 0
    err = capsys.readouterr().err
    assert "Ignoring unconfigured fidelity.cash_management (Cash Management)." in err
    assert all(f"Updated fidelity.{k}:" in err for k in ("401k", "individual", "roth_401k", "hsa"))

    config = load_config(config_path)
    assert config.accounts["fidelity"]["individual"].blocked_assets == ["STOCK"]
    assert config.accounts["fidelity"]["individual"].fixed_assets == {
        "BRK-B": Decimal("3"),
        "CASH": Decimal("2349.75"),
        "CORE": Decimal("12.5"),
        "STOCK": Decimal("12"),
    }
    assert config.accounts["fidelity"]["401k"].fixed_assets == {"CASH": Decimal("267.21"), "CORE": Decimal("25")}
    assert config.accounts["fidelity"]["roth_401k"].fixed_assets == {
        "CASH": Decimal("0.13"),
        "CORE": Decimal("123.456"),
    }
    assert config.accounts["fidelity"]["hsa"].fixed_assets == {"CASH": Decimal("180.5"), "CORE": Decimal("45.678")}

    csv_single = write_fidelity_csv(tmp_path / "single.csv", single_account_only=True)
    assert portfolio_sync.main([str(csv_single), str(config_path)]) == 0
    err = capsys.readouterr().err
    assert "No changes for fidelity.individual." in err
    assert all(f"Skipping fidelity.{k}" in err for k in ("401k", "roth_401k", "hsa"))
    assert load_config(config_path).accounts["fidelity"]["401k"].fixed_assets == {
        "CASH": Decimal("267.21"),
        "CORE": Decimal("25"),
    }


def test_schwab_csv_single_all_accounts_dry_run_and_delete(tmp_path, capsys) -> None:
    single_csv = write_schwab_single_csv(tmp_path / "schwab_single.csv")
    config_path = sample_multi_broker_config(tmp_path / "config.toml")
    original = config_path.read_text(encoding="utf-8")

    assert portfolio_sync.main(["--dry-run", str(single_csv), str(config_path)]) == 0
    assert "[dry-run] Updated charles_schwab.individual: ALT: 50 -> 75" in capsys.readouterr().err
    assert config_path.read_text(encoding="utf-8") == original

    assert portfolio_sync.main(["--delete", str(single_csv), str(config_path)]) == 0
    assert not single_csv.exists()
    assert load_config(config_path).accounts["charles_schwab"]["individual"].fixed_assets == {"ALT": Decimal("75")}

    all_csv = write_schwab_all_accounts_csv(tmp_path / "schwab_all.csv")
    assert portfolio_sync.main([str(all_csv), str(config_path)]) == 0
    assert "Ignoring unconfigured charles_schwab.roth_ira" in capsys.readouterr().err
    assert load_config(config_path).accounts["charles_schwab"]["individual"].fixed_assets == {
        "ALT": Decimal("1250.5"),
        "CASH": Decimal("-500.25"),
    }


def test_unified_all_brokers_default_config_and_delete(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    har_path = write_har(tmp_path / "robinhood.har", sample_robinhood_entries())
    fid_csv = write_fidelity_csv(tmp_path / "Portfolio_Positions.csv")
    schwab_csv = write_schwab_single_csv(tmp_path / "Individual-Positions.csv", cash="$250.50")
    config_path = sample_multi_broker_config(tmp_path / "config.toml")

    assert portfolio_sync.main(["--delete", har_path.name, fid_csv.name, schwab_csv.name]) == 0
    err = capsys.readouterr().err
    assert all(f"Updated {b}.individual:" in err for b in ("robinhood", "fidelity", "charles_schwab"))
    assert not any(p.exists() for p in (har_path, fid_csv, schwab_csv))

    config = load_config(config_path)
    assert config.accounts["robinhood"]["individual"].derivatives_equity == Decimal("400.25")
    assert config.accounts["charles_schwab"]["individual"].fixed_assets == {
        "ALT": Decimal("75"),
        "CASH": Decimal("250.5"),
    }


def test_merges_disjoint_schwab_csvs(tmp_path, capsys) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        "[strategy.core]\nCORE = 100\n[strategy.satellite]\nALT = 10\n"
        "[accounts.schwab.individual.fixed_assets]\nALT = 1\n[accounts.schwab.roth_ira.fixed_assets]\nCORE = 1\n",
        encoding="utf-8",
    )
    csv1 = write_schwab_single_csv(tmp_path / "ind.csv", account_header="Individual ...111", ticker="ALT", qty="5")
    csv2 = write_schwab_single_csv(tmp_path / "roth.csv", account_header="Roth IRA ...222", ticker="CORE", qty="10")
    assert portfolio_sync.main([str(csv1), str(csv2), str(config_path)]) == 0
    err = capsys.readouterr().err
    assert "Updated schwab.individual:" in err and "Updated schwab.roth_ira:" in err
    config = load_config(config_path)
    assert config.accounts["schwab"]["individual"].fixed_assets == {"ALT": Decimal("5")}
    assert config.accounts["schwab"]["roth_ira"].fixed_assets == {"CORE": Decimal("10")}


def _write_text(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def _rh_fut_entries(cid: str, qty: str, extra: dict | None = None) -> list[dict[str, object]]:
    entries = [
        har_entry(
            "https://api.robinhood.com/accounts/",
            {"results": [{"account_number": "1", "brokerage_account_type": "individual"}]},
        ),
        har_entry(
            "https://api.robinhood.com/positions/?account_number=1",
            {"results": [{"symbol": "CORE", "quantity": "1", "account_number": "1"}]},
        ),
    ]
    if extra:
        entries.append(extra)
    entries.append(
        har_entry(
            "https://api.robinhood.com/ceres/v1/accounts/rhd/aggregated_positions",
            {"results": [{"contractId": cid, "quantity": qty}]},
        )
    )
    return entries


ERROR_CASES = {
    "empty_har": lambda d, c: [_write_text(d / "empty.har", "{}"), c],
    "negative_futures": lambda d, c: [
        write_har(d / "bad_fut.har", _rh_fut_entries("00000000-0000-0000-0000-000000000000", "-1")),
        c,
    ],
    "undeclared_futures": lambda d, c: [
        write_har(
            d / "undef_fut.har",
            _rh_fut_entries(
                "11111111-2222-3333-4444-555555555555",
                "1",
                har_entry(
                    "https://api.robinhood.com/marketdata/futures/quotes/v1/",
                    {
                        "data": [
                            {
                                "data": {
                                    "instrument_id": "11111111-2222-3333-4444-555555555555",
                                    "symbol": "/UNDECLAREDZ26:XCME",
                                }
                            }
                        ]
                    },
                ),
            ),
        ),
        c,
    ],
    "unrecognized": lambda d, c: [_write_text(d / "bad.csv", "col_a,col_b\n1,2\n"), c],
    "duplicate_fidelity_key": lambda d, c: [
        _write_text(
            d / "dup.csv",
            "Account number,Account name,Symbol,Description,Quantity,Current value\n"
            "1,Individual,CORE,CORE ETF,5,$500.00\n2,Individual - TOD,CORE,CORE ETF,6,$600.00\n",
        ),
        c,
    ],
    "negative_shares": lambda d, c: [write_schwab_single_csv(d / "neg.csv", qty="-2"), c],
    "non_bare_ticker_option": lambda d, c: [
        write_schwab_single_csv(d / "opt.csv", ticker="NVDA 01/15/2027 150.00 C", qty="1"),
        c,
    ],
    "non_bare_ticker_dot": lambda d, c: [write_schwab_single_csv(d / "dot.csv", ticker="FOO.BAR", qty="1"), c],
    "explicit_money": lambda d, c: [
        write_schwab_single_csv(d / "schwab.csv"),
        _write_text(
            d / "money.toml",
            "[strategy.core]\nCORE = 100\n[strategy.satellite]\nALT = 10\n"
            "[accounts.charles_schwab.individual]\nmoney = 1000\n",
        ),
    ],
    "missing_broker": lambda d, c: [
        write_fidelity_csv(d / "fid.csv", single_account_only=True),
        _write_text(
            d / "nofid.toml",
            "[strategy.core]\nCORE = 100\n[strategy.satellite]\nALT = 10\n"
            "[accounts.charles_schwab.individual.fixed_assets]\nALT = 10\n",
        ),
    ],
    "duplicate_schwab_source": lambda d, c: [
        write_schwab_single_csv(d / "s1.csv"),
        write_schwab_single_csv(d / "s2.csv"),
        c,
    ],
    "only_toml": lambda d, c: [c],
}


@pytest.mark.parametrize(
    ("setup_case", "message"),
    [
        ("empty_har", "No HAR entries found"),
        ("negative_futures", "positive integer long futures"),
        ("undeclared_futures", r"Missing \[instruments\.futures\.<SYMBOL>\]"),
        ("unrecognized", "Unrecognized broker export format"),
        ("duplicate_fidelity_key", "Multiple Fidelity accounts map to 'individual'"),
        ("negative_shares", "Negative share count for ALT"),
        ("non_bare_ticker_option", "Unsupported non-bare-key ticker"),
        ("non_bare_ticker_dot", "Unsupported non-bare-key ticker"),
        ("explicit_money", "uses explicit money"),
        ("missing_broker", r"No \[accounts\.fidelity\.\*\] accounts configured"),
        ("duplicate_schwab_source", r"Duplicate export data for charles_schwab\.individual"),
        ("only_toml", "At least one broker export file"),
    ],
)
def test_sync_errors_return_status_1_without_traceback(tmp_path, capsys, setup_case, message) -> None:
    config_path = sample_multi_broker_config(tmp_path / "config.toml")
    argv = [str(p) for p in ERROR_CASES[setup_case](tmp_path, config_path)]
    assert portfolio_sync.main(argv) == 1
    err = capsys.readouterr().err
    assert "Error:" in err and "Traceback" not in err and re.search(message, err)

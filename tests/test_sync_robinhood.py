# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from decimal import Decimal

from helpers import write_har
from sync_fixtures import (
    sample_multi_broker_config,
    sample_robinhood_entries,
    write_fidelity_csv,
    write_schwab_single_csv,
)

import portfolio_sync
from configuration import load_config


def test_robinhood_har_updates_individual_skips_unloaded_roth_and_ignores_shell_account(tmp_path, capsys) -> None:
    har_path = write_har(tmp_path / "rh.har", sample_robinhood_entries(), truncate_tail=True)
    config_path = sample_multi_broker_config(tmp_path / "config.toml")

    assert portfolio_sync.main([str(har_path), str(config_path)]) == 0
    err = capsys.readouterr().err
    assert "Updated robinhood.individual" in err and "+crypto BTC=0.016" in err
    assert "Skipping robinhood.roth_ira" in err and "Ignoring unconfigured robinhood.traditional_ira" not in err

    updated_text = config_path.read_text(encoding="utf-8")
    assert "#" not in updated_text and "ZEROED" not in updated_text

    config = load_config(config_path)
    individual = config.accounts["robinhood"]["individual"]
    assert individual.derivatives_equity == Decimal("400.25") and individual.leverage_amount == Decimal("5000")
    assert individual.leverage_mode == "min" and individual.blocked_assets == ["CORE"]
    assert individual.futures == {"MICRO": 2} and individual.crypto == {"BTC": Decimal("0.016")}
    assert individual.fixed_assets == {
        "BRK-B": Decimal("1"),
        "CASH": Decimal("-1250.5"),
        "CORE": Decimal("12.5"),
        "EXTRA_ETF": Decimal("5"),
        "NEW_EQ": Decimal("0.125"),
        "STOCK": Decimal("4"),
    }
    assert config.accounts["robinhood"]["roth_ira"].fixed_assets == {"CORE": Decimal("5")}
    assert config.accounts["charles_schwab"]["individual"].fixed_assets == {"ALT": Decimal("50")}


def test_robinhood_har_preserves_crypto_cleans_zero_derivatives_and_marks_dry_run_notes(tmp_path, capsys) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        "[strategy.core]\nCORE = 100\n[strategy.satellite]\nSTOCK = 0\n"
        "[accounts.robinhood.individual.fixed_assets]\nCORE = 10\nSTOCK = 1\n"
        '[instruments.futures.MICRO]\nquote = "MICRO=F"\nmultiplier = 5\ntarget = "CORE"\n',
        encoding="utf-8",
    )
    har_with_deriv = write_har(tmp_path / "rh1.har", sample_robinhood_entries(include_crypto=True))
    assert portfolio_sync.main([str(har_with_deriv), str(config_path)]) == 0
    capsys.readouterr()
    assert "[accounts.robinhood.individual]\n" in config_path.read_text(encoding="utf-8")

    har_zero = write_har(
        tmp_path / "rh2.har", sample_robinhood_entries(include_crypto=False, derivatives=("0.00", "0.00"))
    )
    assert portfolio_sync.main(["--dry-run", str(har_zero), str(config_path)]) == 0
    err = capsys.readouterr().err
    assert "[dry-run] Note: Keeping existing robinhood.individual.crypto" in err
    assert "[dry-run] Updated robinhood.individual:" in err
    assert "[accounts.robinhood.individual]\n" in config_path.read_text(encoding="utf-8")

    assert portfolio_sync.main([str(har_zero), str(config_path)]) == 0
    assert "[accounts.robinhood.individual]\n" not in config_path.read_text(encoding="utf-8")
    assert load_config(config_path).accounts["robinhood"]["individual"].crypto == {"BTC": Decimal("0.016")}


def test_robinhood_har_updates_roth_ira_without_explicit_zero_cash_and_preserves_grouping(tmp_path) -> None:
    har_path = write_har(tmp_path / "rh.har", sample_robinhood_entries(include_roth_positions=True))
    config_path = sample_multi_broker_config(tmp_path / "config.toml")
    assert portfolio_sync.main([str(har_path), str(config_path)]) == 0
    text = config_path.read_text(encoding="utf-8")
    assert load_config(config_path).accounts["robinhood"]["roth_ira"].fixed_assets == {"CORE": Decimal("7.25")}
    roth_block = text.split("[accounts.robinhood.roth_ira.fixed_assets]", maxsplit=1)[1].split(
        "[accounts.fidelity", maxsplit=1
    )[0]
    assert "CASH" not in roth_block
    indiv_block = text.split("[accounts.robinhood.individual.fixed_assets]", maxsplit=1)[1].split(
        "[accounts.robinhood.roth_ira", maxsplit=1
    )[0]
    assert "CORE = 12.5\nEXTRA_ETF = 5\n\nBRK-B = 1\nNEW_EQ = 0.125\nSTOCK = 4" in indiv_block


def test_unsanitized_har_warning_and_dry_run_preserve_config(tmp_path, capsys) -> None:
    har_path = write_har(tmp_path / "rh.har", sample_robinhood_entries(with_auth=True))
    config_path = sample_multi_broker_config(tmp_path / "config.toml")
    original = config_path.read_text(encoding="utf-8")
    assert portfolio_sync.main(["--dry-run", str(har_path), str(config_path)]) == 0
    err = capsys.readouterr().err
    assert "Warning: HAR contains authentication headers" in err and "[dry-run] Updated robinhood.individual" in err
    assert config_path.read_text(encoding="utf-8") == original


def test_split_mode_sync_updates_only_holdings_and_preserves_config_toml(tmp_path, capsys) -> None:
    config_text = (
        'holdings = "holdings.toml"\n[strategy.core]\nCORE = 100\n[strategy.satellite]\nSTOCK = 10\n'
        '[accounts.robinhood.individual]\nleverage_amount = 5000\nleverage_mode = "min"\nblocked_assets = ["CORE"]\n'
        '[accounts.fidelity.individual]\nblocked_assets = ["STOCK"]\n[instruments.substitutions]\nOLD = "CORE"\n'
        '[instruments.futures.MICRO]\nquote = "MICRO=F"\nmultiplier = 5\ntarget = "CORE"\n'
    )
    config_path = tmp_path / "config.toml"
    config_path.write_text(config_text, encoding="utf-8")
    holdings_path = tmp_path / "holdings.toml"
    holdings_path.write_text(
        "[accounts.robinhood.individual]\nderivatives_equity = 100\n"
        "[accounts.robinhood.individual.futures]\nMICRO = 1\n"
        "[accounts.robinhood.individual.fixed_assets]\nCASH = -100\nEXTRA_ETF = 5\nCORE = 10\n\nSTOCK = 2\n"
        "[accounts.fidelity.individual.fixed_assets]\nCASH = 100\nCORE = 5\n\nSTOCK = 10\n"
        "[accounts.charles_schwab.individual.fixed_assets]\nALT = 50\n",
        encoding="utf-8",
    )
    har_path = write_har(tmp_path / "rh.har", sample_robinhood_entries())
    fid_csv = write_fidelity_csv(tmp_path / "fid.csv", single_account_only=True)
    schwab_csv = write_schwab_single_csv(tmp_path / "schwab.csv")

    assert portfolio_sync.main(["--dry-run", str(har_path), str(fid_csv), str(schwab_csv), str(config_path)]) == 0
    assert "[dry-run] Updated robinhood.individual:" in capsys.readouterr().err
    assert config_path.read_text(encoding="utf-8") == config_text

    assert portfolio_sync.main(["--delete", str(har_path), str(fid_csv), str(schwab_csv), str(config_path)]) == 0
    capsys.readouterr()
    assert not any(p.exists() for p in (har_path, fid_csv, schwab_csv))
    assert config_path.read_text(encoding="utf-8") == config_text
    updated_holdings = holdings_path.read_text(encoding="utf-8")
    assert all(s not in updated_holdings for s in ("[strategy", "[instruments", "leverage_amount", "blocked_assets"))
    indiv_block = updated_holdings.split("[accounts.robinhood.individual.fixed_assets]", maxsplit=1)[1].split(
        "[accounts.fidelity", maxsplit=1
    )[0]
    assert "CORE = 12.5\nEXTRA_ETF = 5\n\nBRK-B = 1\nNEW_EQ = 0.125\nSTOCK = 4" in indiv_block

    rh = load_config(config_path).accounts["robinhood"]["individual"]
    assert rh.leverage_amount == Decimal("5000") and rh.leverage_mode == "min" and rh.blocked_assets == ["CORE"]
    assert (
        rh.derivatives_equity == Decimal("400.25")
        and rh.futures == {"MICRO": 2}
        and rh.crypto == {"BTC": Decimal("0.016")}
    )
    assert load_config(config_path).accounts["charles_schwab"]["individual"].fixed_assets == {"ALT": Decimal("75")}

    har_zero = write_har(
        tmp_path / "rh_zero.har", sample_robinhood_entries(include_crypto=False, derivatives=("0.00", "0.00"))
    )
    assert portfolio_sync.main([str(har_zero), str(config_path)]) == 0
    capsys.readouterr()
    assert "[accounts.robinhood.individual]\n" not in holdings_path.read_text(encoding="utf-8")
    assert load_config(config_path).accounts["robinhood"]["individual"].leverage_amount == Decimal("5000")


def test_sync_preserves_allow_purchases_false_and_lot_size(tmp_path, capsys) -> None:
    csv_path = write_schwab_single_csv(tmp_path / "schwab.csv", cash="$25.00")
    single_cfg = tmp_path / "single.toml"
    single_cfg.write_text(
        "[strategy.core]\nCORE = 100\n[strategy.satellite]\nALT = 0\n"
        "[accounts.charles_schwab.individual]\nallow_purchases = false\n"
        "[accounts.charles_schwab.individual.fixed_assets]\nALT = 1\n",
        encoding="utf-8",
    )
    assert portfolio_sync.main([str(csv_path), str(single_cfg)]) == 0
    capsys.readouterr()
    assert "allow_purchases = false" in single_cfg.read_text(encoding="utf-8")
    assert load_config(single_cfg).accounts["charles_schwab"]["individual"].allow_purchases is False

    holdings_path = tmp_path / "holdings.toml"
    holdings_path.write_text("[accounts.charles_schwab.individual.fixed_assets]\nALT = 1\n", encoding="utf-8")
    split_cfg = tmp_path / "split.toml"
    split_text = (
        'holdings = "holdings.toml"\n[strategy.core]\nCORE = 100\n[strategy.satellite]\nALT = 0\n'
        "[accounts.charles_schwab.individual]\nallow_purchases = false\n"
    )
    split_cfg.write_text(split_text, encoding="utf-8")
    assert portfolio_sync.main([str(csv_path), str(split_cfg)]) == 0
    capsys.readouterr()
    assert split_cfg.read_text(encoding="utf-8") == split_text
    assert "allow_purchases" not in holdings_path.read_text(encoding="utf-8")
    assert load_config(split_cfg).accounts["charles_schwab"]["individual"].allow_purchases is False

    for lot_val, present in ((1, True), (100, False)):
        lot_cfg = tmp_path / f"lot_{lot_val}.toml"
        lot_cfg.write_text(
            f"[strategy]\nequity_lot_size = {lot_val}\n[strategy.core]\nCORE = 100\n[strategy.satellite]\nALT = 0\n"
            "[accounts.charles_schwab.individual.fixed_assets]\nALT = 100\n",
            encoding="utf-8",
        )
        assert portfolio_sync.main([str(csv_path), str(lot_cfg)]) == 0
        capsys.readouterr()
        assert ("equity_lot_size" in lot_cfg.read_text(encoding="utf-8")) is present
        assert load_config(lot_cfg).strategy.equity_lot_size == lot_val

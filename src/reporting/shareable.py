# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

import json
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

from allocation import AccountState, compute_holding_values
from configuration import HUNDRED, ZERO, crypto_quote_ticker
from market_data import MarketQuote

from .formatting import (
    PERCENTAGE_QUANTUM,
    apportioned_percentages,
    crypto_holdings_values,
    drawdown_ratio,
    exposure_by_target,
    group_futures,
    percentage,
    portfolio_totals,
    truncate_money,
)


def _pct_float(value: Decimal) -> float:
    result = float(value.quantize(PERCENTAGE_QUANTUM, rounding=ROUND_HALF_UP))
    return 0.0 if result == 0.0 else result


def _money_float(value: Decimal) -> float:
    result = float(truncate_money(value))
    return 0.0 if result == 0.0 else result


def _ratio_pct(value: Decimal | None) -> float | None:
    return _pct_float(value * HUNDRED) if value is not None else None


def _build_treemap_bucket(
    bucket_name: str,
    entries: Sequence[tuple[Decimal, Decimal | None, dict[str, object]]],
) -> dict[str, object] | None:
    if not entries:
        return None
    ordered = sorted(entries, key=lambda item: (-item[0], str(item[2]["ticker"])))
    bucket_weight = sum((w for w, _, _ in ordered), ZERO)
    weighted_1y = [w * yc for w, yc, _ in ordered if yc is not None]
    weight_sum_1y = sum((w for w, yc, _ in ordered if yc is not None), ZERO)
    bucket_1y = _ratio_pct(sum(weighted_1y, ZERO) / weight_sum_1y) if weight_sum_1y > ZERO else 0.0
    return {
        "name": bucket_name,
        "value": [_pct_float(bucket_weight), bucket_1y],
        "bucket": bucket_name,
        "children": [node for _, _, node in ordered],
    }


def _holding_record(
    ticker: str,
    name: str,
    asset_class: str,
    bucket: str,
    weight_pct: float,
    exposure_pct: float,
    price: Decimal,
    counts_toward: str | None,
    *,
    expense_ratio: Decimal | None = None,
    year_change: Decimal | None = None,
    all_time_high: Decimal | None = None,
    ytd_high: Decimal | None = None,
) -> dict[str, object]:
    ath_ratio = drawdown_ratio(price, all_time_high)
    ytd_ratio = drawdown_ratio(price, ytd_high)
    return {
        "ticker": ticker,
        "name": name,
        "assetClass": asset_class,
        "bucket": bucket,
        "weightPct": weight_pct,
        "exposurePct": exposure_pct,
        "price": _money_float(price),
        "expenseRatioPct": _ratio_pct(expense_ratio) if asset_class == "ETF" else None,
        "oneYearChangePct": _ratio_pct(year_change),
        "athDrawdownPct": _pct_float(ath_ratio * HUNDRED) if ath_ratio is not None else None,
        "ytdDrawdownPct": _pct_float(ytd_ratio * HUNDRED) if ytd_ratio is not None else None,
        "countsToward": counts_toward,
    }


def _spot_records(
    symbol: str,
    quote: MarketQuote,
    asset_class: str,
    bucket: str,
    weight_dec: Decimal,
    counts_toward: str | None,
) -> tuple[dict[str, object], dict[str, object]]:
    weight_pct = _pct_float(weight_dec)
    holding = _holding_record(
        symbol,
        quote.name or symbol,
        asset_class,
        bucket,
        weight_pct,
        weight_pct,
        quote.price,
        counts_toward,
        expense_ratio=quote.expense_ratio,
        year_change=quote.year_change,
        all_time_high=quote.all_time_high,
        ytd_high=quote.ytd_high,
    )
    one_year = holding["oneYearChangePct"]
    leaf = {
        "name": symbol,
        "value": [weight_pct, one_year if one_year is not None else 0.0],
        **{k: v for k, v in holding.items() if k not in {"name", "weightPct", "exposurePct"}},
    }
    return holding, leaf


def build_shareable_snapshot(
    account_states: Sequence[AccountState],
    market_data: Mapping[str, MarketQuote],
    substitutions: Mapping[str, str],
    core_tickers: Collection[str] = (),
    *,
    as_of: datetime | None = None,
) -> dict[str, object]:
    core_set = frozenset(core_tickers)
    assets = sorted(
        ((t, v) for t, v in compute_holding_values(account_states, market_data).items() if v > ZERO),
        key=lambda item: (-item[1], item[0]),
    )
    crypto_assets = sorted(
        ((s, v) for s, v in crypto_holdings_values(account_states, market_data).items() if v > ZERO),
        key=lambda item: (-item[1], item[0]),
    )
    cash = sum((state.free_cash + state.derivatives_equity for state in account_states), ZERO)
    tagged = sorted(
        [*((0, t, v) for t, v in assets), *((1, s, v) for s, v in crypto_assets)],
        key=lambda item: (-item[2], item[0], item[1]),
    )
    percentages = apportioned_percentages([*(value for _, _, value in tagged), cash])
    pct_ticker = {t: val for (kind, t, _), val in zip(tagged, percentages[:-1], strict=True) if kind == 0}
    pct_crypto = {s: val for (kind, s, _), val in zip(tagged, percentages[:-1], strict=True) if kind == 1}
    net_cash_pct = percentages[-1]
    gross_pct = sum(pct_ticker.values(), ZERO) + sum(pct_crypto.values(), ZERO)
    portfolio_equity, invested_total, total_borrowed, futures_notional = portfolio_totals(account_states, market_data)
    grouped_futures = group_futures(account_states)

    holdings_with_sort: list[tuple[Decimal, str, dict[str, object]]] = []
    bucket_entries: dict[str, list[tuple[Decimal, Decimal | None, dict[str, object]]]] = {"Core": [], "Satellite": []}

    def add_spot(
        symbol: str, quote: MarketQuote, asset_class: str, bucket: str, weight_dec: Decimal, target: str | None
    ) -> None:
        holding, leaf = _spot_records(symbol, quote, asset_class, bucket, weight_dec, target)
        holdings_with_sort.append((weight_dec, symbol, holding))
        if weight_dec > ZERO:
            bucket_entries[bucket].append((weight_dec, quote.year_change, leaf))

    for ticker, _ in assets:
        quote = market_data[ticker]
        target = substitutions.get(ticker)
        bucket = "Core" if ticker in core_set or (target is not None and target in core_set) else "Satellite"
        add_spot(ticker, quote, "ETF" if quote.is_etf else "Equity", bucket, pct_ticker[ticker], target)

    for symbol, _ in crypto_assets:
        add_spot(symbol, market_data[crypto_quote_ticker(symbol)], "Crypto", "Satellite", pct_crypto[symbol], None)

    for symbol, (future, _, notional) in grouped_futures.items():
        exp_dec = percentage(notional, portfolio_equity)
        holdings_with_sort.append(
            (
                exp_dec,
                symbol,
                _holding_record(
                    symbol,
                    market_data[future.quote].name or symbol,
                    "Futures",
                    "Futures",
                    0.0,
                    _pct_float(exp_dec),
                    future.price,
                    future.target,
                ),
            )
        )

    holdings = [row for _, _, row in sorted(holdings_with_sort, key=lambda item: (-item[0], item[1]))]
    allocation_tree = [
        node
        for bucket_name in ("Core", "Satellite")
        if (node := _build_treemap_bucket(bucket_name, bucket_entries[bucket_name])) is not None
    ]
    if net_cash_pct > ZERO:
        allocation_tree.append(
            {"name": "Cash", "value": [_pct_float(net_cash_pct), 0.0], "bucket": "Cash", "assetClass": "Cash"}
        )

    sec_vals, fut_vals = exposure_by_target(account_states, market_data, substitutions)
    exposure_targets: list[dict[str, object]] = []
    for target in sorted(
        set(sec_vals) | set(fut_vals), key=lambda t: (-(sec_vals.get(t, ZERO) + fut_vals.get(t, ZERO)), t)
    ):
        sec_q = percentage(sec_vals.get(target, ZERO), portfolio_equity).quantize(
            PERCENTAGE_QUANTUM, rounding=ROUND_HALF_UP
        )
        fut_q = percentage(fut_vals.get(target, ZERO), portfolio_equity).quantize(
            PERCENTAGE_QUANTUM, rounding=ROUND_HALF_UP
        )
        exposure_targets.append(
            {
                "target": target,
                "bucket": "Core" if target in core_set else "Satellite",
                "securitiesPct": _pct_float(sec_q),
                "futuresPct": _pct_float(fut_q),
                "totalPct": _pct_float(sec_q + fut_q),
            }
        )

    timestamp = (as_of or datetime.now(UTC)).astimezone(UTC)
    return {
        "schemaVersion": "1.0",
        "summary": {
            "asOf": timestamp.strftime("%Y-%m-%d"),
            "updatedAt": timestamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "currency": "USD",
            "grossExposurePct": _pct_float(gross_pct),
            "netCashPct": _pct_float(net_cash_pct),
            "borrowingPct": _pct_float(percentage(total_borrowed, portfolio_equity)),
            "futuresExposurePct": _pct_float(percentage(futures_notional, portfolio_equity)),
            "totalExposurePct": _pct_float(percentage(invested_total + futures_notional, portfolio_equity)),
            "holdingsCount": len(holdings),
        },
        "allocationTree": allocation_tree,
        "exposureTargets": exposure_targets,
        "holdings": holdings,
        "navHistory": {"dimensions": ["date"], "source": []},
    }


def print_shareable_report(
    account_states: Sequence[AccountState],
    market_data: Mapping[str, MarketQuote],
    substitutions: Mapping[str, str],
    core_tickers: Collection[str] = (),
) -> None:
    print(json.dumps(build_shareable_snapshot(account_states, market_data, substitutions, core_tickers), indent=2))

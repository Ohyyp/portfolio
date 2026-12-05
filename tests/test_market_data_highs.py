# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest

import market_data
from market_data import fetch_market_data, fetch_price_highs


def _patch_as_of(monkeypatch, as_of: datetime) -> None:
    orig = market_data.fetch_price_highs
    monkeypatch.setattr(market_data, "fetch_price_highs", lambda inst, price: orig(inst, price, as_of=as_of))


def _hist(highs, dates, tz=None, **extra):
    idx = pd.to_datetime(dates)
    if tz:
        idx = idx.tz_localize(tz)
    return pd.DataFrame({"High": highs, **extra}, index=idx)


def test_cryptocurrency_skips_stock_metrics_and_keeps_name_and_highs(monkeypatch):
    as_of = datetime(2026, 3, 15, tzinfo=UTC)
    _patch_as_of(monkeypatch, as_of)

    class FastInfo:
        def get(self, key):
            assert key in {"lastPrice", "quoteType", "yearChange"}
            return {"lastPrice": 50000, "quoteType": "CRYPTOCURRENCY", "yearChange": None}[key]

    instrument = SimpleNamespace(
        fast_info=FastInfo(),
        history_metadata={"longName": "Bitcoin USD"},
        history=lambda **kwargs: pd.DataFrame({"High": [60000]}, index=pd.DatetimeIndex([as_of])),
    )
    monkeypatch.setattr(market_data.yf, "Ticker", lambda ticker: instrument)
    result = fetch_market_data({"BTC-USD"})["BTC-USD"]
    assert result.price == 50000 and result.quote_type == "CRYPTOCURRENCY" and result.name == "Bitcoin USD"
    assert result.market_cap is None and result.year_change is None and result.all_time_high == result.ytd_high == 60000


def test_price_highs_use_one_adjusted_max_history_daily_high_not_close():
    history = _hist(
        [180, 200, 150, 160],
        ["2024-06-01", "2025-06-01", "2026-01-02", "2026-03-10"],
        "America/New_York",
        Close=[100, 100, 100, 100],
    )
    calls = []
    highs = fetch_price_highs(
        SimpleNamespace(history=lambda **kw: calls.append(kw) or history),
        Decimal(120),
        as_of=datetime(2026, 3, 15, tzinfo=UTC),
    )
    assert highs == (Decimal(200), Decimal(160))
    assert calls == [
        {
            "period": "max",
            "interval": "1d",
            "auto_adjust": True,
            "back_adjust": False,
            "actions": False,
            "prepost": False,
        }
    ]


@pytest.mark.parametrize(
    "close, adjusted_close, price, peak",
    [([100, 95], [95, 95], "95", "95"), ([50, 50], [50, 50], "50", "50")],
    ids=["cash-dividend", "already-split-adjusted"],
)
def test_adjusted_highs_do_not_create_drawdowns_or_double_adjust_splits(close, adjusted_close, price, peak):
    raw = _hist(
        close, ["2026-01-02", "2026-02-02"], "UTC", Open=close, Low=close, Close=close, **{"Adj Close": adjusted_close}
    )
    highs = fetch_price_highs(
        SimpleNamespace(history=lambda **kw: market_data.yf.utils.auto_adjust(raw)),
        Decimal(price),
        as_of=datetime(2026, 3, 1, tzinfo=UTC),
    )
    assert highs == (Decimal(peak), Decimal(peak))


def test_latest_quote_does_not_rebase_the_whole_adjusted_history():
    adjusted = _hist([100, 95], ["2026-01-02", "2026-02-02"], "UTC", Close=[99, 95])
    assert fetch_price_highs(
        SimpleNamespace(history=lambda **kw: adjusted), Decimal(97), as_of=datetime(2026, 3, 1, tzinfo=UTC)
    ) == (Decimal(100), Decimal(100))


def test_current_price_above_recorded_high_updates_both_peaks():
    assert fetch_price_highs(
        SimpleNamespace(history=lambda **kw: _hist([100], ["2026-01-02"], "UTC")),
        Decimal(110),
        as_of=datetime(2026, 3, 1, tzinfo=UTC),
    ) == (Decimal(110), Decimal(110))


def test_naive_history_uses_utc_calendar_for_ytd():
    assert fetch_price_highs(
        SimpleNamespace(history=lambda **kw: _hist([200, 150], ["2025-12-31", "2026-01-02"])),
        Decimal(100),
        as_of=datetime(2026, 3, 1, tzinfo=UTC),
    ) == (Decimal(200), Decimal(150))


def test_highs_ignore_invalid_prices_bad_dates_and_future_rows():
    bad_rows = _hist(
        [200, float("nan"), float("inf"), 0, -50, 150, 999, 1000],
        ["2025-01-02", "2026-01-02", "2026-01-03", "2026-01-04", "2026-01-05", "2026-02-02", "2026-12-31", None],
        "UTC",
    )
    assert fetch_price_highs(
        SimpleNamespace(history=lambda **kw: bad_rows), Decimal(100), as_of=datetime(2026, 3, 1, tzinfo=UTC)
    ) == (Decimal(200), Decimal(150))


@pytest.mark.parametrize(
    "as_of, expected_ytd",
    [(datetime(2027, 1, 1, 0, 30, tzinfo=UTC), Decimal(150)), (datetime(2027, 1, 1, 12, tzinfo=UTC), None)],
)
def test_ytd_uses_exchange_year_not_utc_year_and_never_reuses_last_year(as_of, expected_ytd):
    history = _hist([200, 150], ["2025-12-31", "2026-12-31"], "America/New_York")
    assert fetch_price_highs(SimpleNamespace(history=lambda **kw: history), Decimal(100), as_of=as_of) == (
        Decimal(200),
        expected_ytd,
    )


@pytest.mark.parametrize(
    "history",
    [
        pd.DataFrame(),
        pd.DataFrame({"Close": [100]}),
        pd.DataFrame({"High": [float("nan")]}, index=pd.to_datetime(["2026-01-02"])),
    ],
)
def test_unavailable_or_invalid_history_leaves_highs_missing(history):
    assert fetch_price_highs(SimpleNamespace(history=lambda **kw: history), Decimal(100)) == (None, None)


def test_history_failure_keeps_valid_price_and_other_optional_metadata(monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("history unavailable")

    inst = SimpleNamespace(
        fast_info={"lastPrice": 100, "quoteType": "EQUITY", "marketCap": 1000, "yearChange": 0.1},
        history=fail,
        history_metadata={"longName": "Example Stock"},
    )
    monkeypatch.setattr(market_data.yf, "Ticker", lambda ticker: inst)
    result = fetch_market_data({"STOCK"})["STOCK"]
    assert (
        result.price == 100
        and result.name == "Example Stock"
        and result.market_cap == 1000
        and result.year_change == Decimal("0.1")
    )
    assert result.all_time_high is None and result.ytd_high is None


def test_batch_reuses_fast_info_and_history_metadata_for_new_metrics(monkeypatch):
    as_of = datetime(2026, 3, 15, tzinfo=UTC)
    _patch_as_of(monkeypatch, as_of)

    class Instrument:
        def __init__(self):
            self.fast_info_reads = self.history_calls = 0
            self.history_metadata = {}

        @property
        def fast_info(self):
            self.fast_info_reads += 1
            return {"lastPrice": 100, "quoteType": "EQUITY"}

        def history(self, **kwargs):
            self.history_calls += 1
            self.history_metadata = {"longName": "Name From History"}
            return pd.DataFrame({"High": [150]}, index=pd.DatetimeIndex([as_of]))

    inst = Instrument()
    monkeypatch.setattr(market_data.yf, "Ticker", lambda ticker: inst)
    result = fetch_market_data({"STOCK"})["STOCK"]
    assert (
        inst.fast_info_reads == inst.history_calls == 1
        and result.name == "Name From History"
        and result.all_time_high == result.ytd_high == 150
    )

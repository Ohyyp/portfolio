# Portfolio Allocator

Portfolio Allocator is a Python 3.14 CLI for planning a core–satellite portfolio across brokerage accounts. It reads a private TOML snapshot, fetches Yahoo Finance prices and instrument types, and prints proposed holdings. It never connects to a broker or places trades.

## Setup and Usage

```bash
uv sync --locked
uv run portfolio-sync robinhood.com.har Portfolio_Positions.csv Positions.csv config.toml
uv run portfolio-sync --dry-run robinhood.com.har Portfolio_Positions.csv config.toml
uv run portfolio-allocator config.toml
uv run portfolio-allocator config.toml > report.md
uv run portfolio-allocator --shareable config.toml > portfolio.json
uv run portfolio-allocator --shareable --current config.toml > portfolio.json
```

Progress and errors go to stderr; stdout is a standalone Markdown report (or `PortfolioSnapshot` JSON v1.0 with `--shareable`) that can be redirected directly to a file. Configuration and required market-data failures return status 1.

- `portfolio-sync` imports local brokerage exports offline without sending requests or storing credentials, preserving strategies, existing `derivatives_equity` on CSV accounts, and any accounts or brokers absent from the supplied exports (`--dry-run` previews changes; `--delete` removes the synced inputs after updating).
- Robinhood Chrome `Export HAR (sanitized)` captures update `fixed_assets`, `derivatives_equity`, `futures`, and `crypto` (`nummus.robinhood.com`) for loaded `[accounts.robinhood.*]` accounts.
- Fidelity exports (`Positions -> All Accounts -> Download CSV`) map `Individual - TOD`, `BrokerageLink`, `BrokerageLink Roth`, and `Health Savings Account` rows, retain full fractional share precision, sum core money-market sweep positions (`SPAXX**`, `FDRXX**`, `FCASH**`) and `Pending Activity` into `fixed_assets.CASH`, and skip aggregate NetBenefits wrapper rows and disclaimers.
- Charles Schwab exports (`Accounts -> Positions -> Export`, single-account or All-Accounts CSV) map exact share counts and `Cash & Cash Investments` balances into `fixed_assets` under `[accounts.charles_schwab.*]` (or `[accounts.schwab.*]`).

## Architecture

- `src/portfolio_allocator.py`: CLI entrypoint and run orchestration
- `src/configuration/` (`__init__.py`, `models.py`): strict Pydantic TOML models, split-config merging, and normalization
- `src/market_data.py`: bounded concurrent Yahoo Finance client
- `src/allocation/` (`__init__.py`, `state.py`): core–satellite, ownership, and leverage allocation engine
- `src/reporting/` (`__init__.py`, `formatting.py`, `shareable.py`, `markdown.py`): shareable JSON snapshot builder and deterministic Markdown report writer
- `src/portfolio_sync/` (`__init__.py`, `common.py`, `har.py`, `robinhood.py`, `csv_parsers.py`, `toml_writer.py`): offline Robinhood HAR and Fidelity/Schwab CSV importer and comment-free TOML serializer

## Configuration

`config.toml`, `holdings.toml`, `report.md`, `portfolio.json`, `allocation.md`, `*.har`, and `*.csv` are Git-ignored because they contain private portfolio information. Broker and account names use lowercase snake_case; tickers are normalized to uppercase, and single-letter share-class suffixes such as `BRK.B` normalize to `BRK-B`.

Configuration supports both a single `config.toml` and a split layout where `config.toml` sets `holdings = "holdings.toml"` (resolved relative to `config.toml`):

- **Split layout (optional):** `config.toml` holds `holdings`, `strategy`, `instruments`, and optional account-level policy rules (`leverage_rate`, `leverage_amount`, `leverage_mode`, `allow_purchases`, `blocked_assets`) under `[accounts.<broker>.<account>]`, while `holdings.toml` holds only `[accounts.*]` balances and positions (`money`, `fixed_assets`, `derivatives_equity`, `futures`, `crypto`). Every policy account declared in `config.toml` must exist in `holdings.toml`, and `portfolio-sync` rewrites only `holdings.toml` while leaving `config.toml` untouched.
- **Single-file layout:** omit `holdings` to keep all three top-level namespaces together.

Configuration has three top-level logical namespaces:

- `strategy`: allocation goals in `strategy.core` and `strategy.satellite`.
- `accounts`: account snapshots and restrictions under `accounts.<broker>.<account>`, including fixed securities and held futures counts.
- `instruments`: shared instrument definitions in `instruments.substitutions` and `instruments.futures`.

`strategy` and `accounts` are required; `instruments` can be omitted when there are no substitutions or futures. Unknown fields are rejected at every level. This replaces the former top-level `core`, `satellite`, `broker`, `substitutions`, and `futures` tables; the old layout and mixed layouts are not accepted. Only the paths change: allocation rules, account and asset declaration order, and the CLI invocation stay the same.

```toml
[strategy.core]
SPYM = 40
QNDX = 60

[strategy.satellite]
NVDA = 15
SCHG = 10
AAPL = 0

[accounts.example_broker.taxable]
leverage_amount = 5000
leverage_mode = "max"
blocked_assets = ["VUG"]

[accounts.example_broker.taxable.fixed_assets]
NVDA = 100
QQQM = 25.5
CASH = 25000

[instruments.substitutions]
IVV = "SPYM"
QQQM = "QNDX"
```

`[strategy.satellite]` contains best-effort minimum exposure objectives as percentages of total planned leveraged portfolio money, including futures exposure. Each listed asset also has a one-share objective: `AAPL = 0` requests at least one share, while `AAPL = 3` requests at least 3% exposure and at least one share. Existing shares and configured ETF substitutes count toward the share objective; futures count toward exposure but not shares. The allocator rounds requested purchase deficits up to whole shares and never sells excess holdings. For example, with a $10,000 planning base and a $200 price, the full 3% objective needs two shares, not one. Fractional fixed holdings below one share request an additional whole share unless equivalent holdings already bring the combined position to at least one.

The table must be non-empty, each value must be an integer from 0 through 100, and the sum cannot exceed 100. Tickers are processed in declaration order, so the first entry has the highest purchase priority. Optional `strategy.equity_lot_size` (strict integer `>= 1`, default `100`; set `1` for single-share purchases) requires individual equity purchases to round upward so the post-purchase total share count in the holding account is a multiple of `equity_lot_size` (or buy `0` shares when insufficient buying power or existing fractional shares prevent reaching a multiple, while leaving already-satisfied equities untouched and leaving ETF purchases in 1-share increments). When buying power, borrowing limits, account ownership, lot-size constraints, or blocked purchases prevent full completion, buy as many allowed shares as possible and continue without an error. This includes the one-share objective: an unfunded entry can remain absent. Reports show actual resulting holdings and percentages, not an assurance that all objectives were met. Remove an entry to stop requesting it. A zero core weight remains inactive, and zero fixed shares remain an empty holding.

Each individual equity may be held in only one account across the entire portfolio, including positions outside the allocation tables and fractional fixed holdings. Multiple existing holders are a configuration error. An existing holder is the only account eligible for further purchases of that equity; if it is blocked or lacks buying power, leave the deficit unfilled rather than open another position. For an unowned equity, choose the eligible account that can fill the most of the requested whole shares, and never split the purchase. Compare `min(requested shares, account share capacity)`, not raw cash: if two accounts can both fill the request, configuration order wins even if one has more spare cash. ETFs may still span accounts; existing target/substitute holders retain priority, with the same fulfillment ranking within holder and non-holder groups. Equal fulfillment is resolved by broker declaration order, then account declaration order.

`[strategy.core]` is a dynamic ordered mapping of broad-market ETF weights; it is not limited to any built-in ticker list. Its integer weights must total exactly 100, and its tickers cannot also appear in `[strategy.satellite]`. A ticker listed in `[strategy.core]` is an explicit declaration that the asset is an ETF. If Yahoo's instrument type disagrees, the CLI prints a warning and continues to treat the configured core asset as an ETF because Yahoo metadata can lag new launches and ticker changes.

`[instruments.substitutions]` defines directional ETF equivalence for existing holdings. Each key is an older substitute holding and each value is the configured allocation target it counts toward. For example, `QQQM = "QNDX"` means existing QQQM and QNDX values both satisfy the QNDX target, while every new share is still QNDX. A substitute also makes its account an existing holder for placement priority. Targets must appear in `[strategy.satellite]` or `[strategy.core]`; a substitute cannot itself be an allocation target. Tickers declared on either side are treated as ETFs, with a warning if Yahoo disagrees.

After satellite purchases, the allocator treats existing configured core and substitute holdings plus remaining cash and unused borrowing power as one core pool. If an existing core group is above its target, the allocator freezes it instead of selling it, removes its current value and weight from the calculation, and redistributes the remaining pool across the remaining core weights. This repeats if redistribution exposes another overweight group. The final positive deficits therefore fit within available buying power before whole-share truncation; declaration order controls execution, not which core target is sacrificed.

Each `[accounts.<broker>.<account>]` supports:

- `money`: optional non-negative net account equity, after debt. When supplied, it is authoritative: initial cash equals `money` minus current fixed-security and crypto value, and negative cash represents existing borrowing. Mutually exclusive with `fixed_assets.CASH` and `derivatives_equity`. If omitted, equity is inferred from fixed securities plus crypto plus `CASH` (default zero) plus `derivatives_equity` (default zero).
- `derivatives_equity`: optional finite signed USD equity held in non-security derivatives (such as a linked futures sub-account balance and options mark-to-market), mutually exclusive with `money`. It is included in account and portfolio net equity without altering spendable brokerage `CASH` or interest-bearing borrowing, keeping `leverage_amount` and `leverage_mode` aligned with settled securities margin debt.
- `leverage_rate`: optional integer percentage from 0 through 99. It sets the account's borrowing budget to that percentage of total base equity across every account.
- `leverage_amount`: optional non-negative USD borrowing amount, mutually exclusive with `leverage_rate`. Across the portfolio, at most one account may have a positive rate or amount. Borrowing is drawn only when purchases take that account below zero cash.
- `leverage_mode`: `"max"` (default) prevents new purchases from taking borrowing above the configured amount or portfolio-based percentage; `"min"` requires actual borrowing to reach at least that amount. Existing debt at or above either threshold is retained: that account makes no new purchases and sells nothing, while other accounts may still allocate their available funds. Minimum mode requires a rate or amount, overrides normal account placement priority when needed, and may exceed its threshold by the final whole-share purchase. A zero threshold requires no borrowing.
- `allow_purchases`: optional boolean (default `true`). Setting `allow_purchases = false` keeps the account's holdings and cash in portfolio net equity and target exposure calculations while preventing any planned purchases in that account and excluding its spare cash from the allocatable core buying pool (cannot be combined with leverage settings or `blocked_assets`).
- `blocked_assets`: optional ticker list that prevents this account from receiving new purchases of those exact assets. Existing shares remain unchanged and continue to count toward portfolio objectives. A blocked equity holder cannot be bypassed by buying the same equity elsewhere. Unfilled satellite objectives do not cause an error; blocked core purchases can leave cash uninvested.
- `fixed_assets`: optional current share counts, plus the reserved `CASH` key for the starting USD cash balance. Decimal security shares retain their input precision for calculation; only `CASH` may be negative, representing an existing debit balance. Cash amounts are not share counts. Inferred account equity must remain non-negative.
- `crypto`: optional spot cryptocurrency holdings keyed by canonical coin symbol (e.g., `BTC = 0.016`). Symbols map to Yahoo Finance `<SYMBOL>-USD` quotes (so `BTC` quotes `BTC-USD` rather than colliding with an ETF named `BTC`), may span multiple accounts, count toward account and portfolio net equity and `Gross exposure`, are never bought or sold during stock/ETF allocation, and render in dedicated `Crypto` report sections (hiding quantities and dollar amounts in `--shareable`). `portfolio-sync` automatically imports Robinhood Crypto positions from `nummus.robinhood.com`.

For example, `fixed_assets = { STOCK = 10, CASH = 500 }` without `money` means net equity is ten STOCK shares at the fetched price plus $500. `CASH = -500` deducts $500 of existing borrowing instead. `CASH` remains available for subsequent allocation: omitting `money` does not freeze the account or reserve its cash. Existing securities are never sold, but available cash and configured borrowing can fund new purchases. With neither `money` nor `CASH`, initial cash remains zero as before, including accounts holding futures; no explicit `CASH = 0` is needed. Update nonzero `CASH` from the broker's current cash/debit balance; unlike an explicit equity snapshot, inferred equity now changes with security prices.

`CASH` is case-normalized and reserved exclusively for `fixed_assets`. It is never fetched as a market ticker, purchased as a security, counted toward allocation targets, or shown as a security row; existing account/portfolio cash summaries report its final balance. It cannot appear in strategy, substitutions, futures, or blocked purchases. A security literally named `CASH` is therefore not supported. TOML decimal literals are parsed directly as `Decimal`, without an intermediate binary float; decimal strings such as `CASH = "500.123456789"` are also accepted.

All configured percentages use TOML integers; decimal percentage literals are rejected. Unknown fields and invalid values are rejected. Total portfolio base equity must be positive; borrowing alone does not create equity. Required prices must be finite and positive, and a price failure aborts the complete allocation.

## Futures

Fixed long futures use global contract definitions and positive integer account counts:

```toml
[instruments.futures.MES]
quote = "MES=F"
multiplier = 5
target = "SPYM"

[instruments.futures.MNQ]
quote = "MNQ=F"
multiplier = 2
target = "QNDX"

[accounts.example_broker.taxable.futures]
MES = 1
MNQ = 1
```

Notional exposure is quote price × USD-per-point multiplier × contracts. Targets must be configured core or satellite tickers. Contract definitions and account symbols are normalized and validated; futures cannot also be securities. Only held contracts require quotes. Futures accounts follow the same input rules as all other accounts: use `money`, or `fixed_assets.CASH` (plus optional `derivatives_equity` when a broker segregates futures cash/margin and options mark-to-market outside the securities cash/margin ledger), or omit them for zero initial cash. Any supplied equity or cash/debit snapshot must reflect all funds and already recognized futures P&L. In cash-based input, net equity is fixed-security value plus cash plus `derivatives_equity` (default zero); futures notional is not added to it. Futures notional is neither equity nor a cash debit, and does not consume or create a borrowing allowance. There is no separate P&L addition, which would double-count the supplied snapshot.

Satellite targets use the existing planned securities budget plus futures exposure. Core pools and grouped deficits include futures mapped to their targets, alongside substitute ETFs. Overweight groups are frozen as before. Futures also count in minimum-borrowing deviation scoring, but never confer ETF holder placement priority. Only securities are bought; futures counts remain fixed. There is no shorting, automatic futures trading, or rollover.

`MES=F` and `MNQ=F` are rolling Yahoo quotes, used as estimates rather than exact valuations of a particular expiry. Set `quote` to a supported dated contract for expiry-specific pricing. Invalid quotes abort the run, without substituting ETF or index prices. CME specifies MES at $5 per point and MNQ at $2 per point ([contract overview](https://www.cmegroup.com/education/courses/micro-e-mini-futures/micro-e-mini-futures-products-overview)). Margin requirements, reserved collateral, daily settlement and margin calls are not modeled; remaining modeled cash is not necessarily spendable broker cash. Collateral is not an expense and must not be subtracted from net equity merely because it is reserved.

Both reports show public price and exposure percentages while keeping account details private. `report.md` separates securities-and-cash asset percentages from exposure percentages (`Assets and Exposure` includes net equity, total assets, borrowing/equity, futures exposure/equity, and total securities-plus-futures exposure/equity). Debt is summed per account, not offset by another account's cash. At account level, these ratios use account equity; portfolio ratios use portfolio equity. Zero-equity account ratios display `—`. The portfolio `Gross exposure` summary includes spot holdings plus futures notional (matching `Exposure / equity`) and also displays `Spot` when futures are held.

Full reports show aggregate and account contract counts, prices, multipliers, mapped targets and notionals. `Exposure by Target` combines securities, ETF substitutes and futures without combining their units. Shareable JSON (`--shareable`) retains `exposureTargets` (`securitiesPct`, `futuresPct`, `totalPct`), contract prices, `countsToward`, and `bucket`, while omitting contract counts, account identities, and all position/notional dollar amounts. Exposure tables are distinct from asset tables and are not additive to them.

## Allocation Rules

1. Value fixed securities and preserve explicit `money` as net equity, or infer equity as fixed-security value plus `fixed_assets.CASH` when `money` is omitted. Cash defaults to zero, may be negative for existing debt, and is excluded from securities. Holdings above equity imply existing debt, not extra equity. Existing debt counts toward the configured final borrowing threshold, so additional buying power is cash plus that threshold, floored at zero. An existing debt at or above the threshold is preserved in both modes without an error, further purchases in that account, or sales. Its full debt remains part of planning exposure, and an exceeded threshold never reduces another account's buying power. Accounts without a positive borrowing setting retain existing debt but cannot increase it. Reports keep the configured threshold separate from actual debt and calculate borrowing/equity from actual final debt, even when it exceeds the target.
2. Calculate the one permitted account's configured borrowing threshold: either `leverage_rate` times total portfolio base equity or the fixed `leverage_amount`. It increases that account's initial modeled buying power without appearing as positive cash. Purchases beyond cash create debt; `max` caps it, while `min` may cross the threshold as described below.
3. Reject individual equities already held in more than one account. Aggregate existing holdings and configured substitutes, then calculate satellite deficits against total planned leveraged portfolio exposure. Round positive exposure deficits up to whole shares and request at least one whole share when combined existing target/substitute shares are below one. Futures satisfy exposure only. Process satellite tickers exactly in `[strategy.satellite]` declaration order and only buy the target ticker. Fill as much as allowed; unmet satellite percentages or one-share objectives do not abort the run.
4. After satellite purchases, form the core pool from current core groups plus remaining account cash and unused borrowing power. Freeze overweight core groups, repeatedly renormalize the remaining weights over the remaining value, deduct grouped existing holdings from the reachable targets, and process positive deficits exactly in `[strategy.core]` declaration order.
5. For each ticker, respect `blocked_assets`. An individual equity stays in its sole holder account; if unowned, choose one account by greatest fulfillment of the requested share count, breaking ties in configuration order. ETFs visit eligible target/substitute holders first, then non-holders, ranking each group by greatest fulfillment of the request and then configuration order. Fill each visited account before continuing to the next, but never continue an equity purchase in another account. Capacities include configured borrowing and the minimum-mode final-share rounding described below.
6. In `"min"` mode, reach the minimum at the account boundary during ordinary allocation: round the borrower's remaining share capacity up instead of down, allowing the current asset's last whole share to cross the threshold. Never exceed the requested share count for that asset. Once debt reaches the minimum, this account receives no further purchases, including cheaper assets or assets it already holds. Its remaining buying power is zero, so overshoot does not reduce other accounts' core pool. This preserves the declared asset order and avoids reopening the borrower for a second split asset; existing positions and account restrictions can still require other splits.
7. If ordinary allocation cannot reach the minimum, reassign only this run's new ETF purchases from other accounts, including zero-percent satellite ETF purchases, following asset/account order and rounding the final lot up to the threshold. Never reassign individual equities or fixed holdings. If still insufficient, buy extra whole shares of unblocked, positive-weight targets, excluding equities held by another account and preferring positions already held by the borrower. Within that preference, minimize the change in summed squared dollar deviations from original satellite and renormalized core targets (including substitutes), then overshoot, then declaration order. Stop immediately at the minimum. This is deterministic, not globally optimal; excess borrowing is less than the final share's price. With no eligible asset, fail before emitting a report: the minimum borrowing constraint remains mandatory even though satellite objectives are best-effort. Asset prices never replace declaration order as allocation priority.
8. Never sell a surplus position and never create a fractional purchase. Uninvested cash remains in its account; borrowing appears as negative cash in the leveraged account. Both appear in the report. In minimum mode, other accounts may retain cash even while the borrower meets its debt requirement.

Fixed holdings may already be fractional. Their full input share precision is retained for valuation, ownership checks, aggregation and allocation; never quantize a holding before calculation. Every newly purchased satellite or core position uses whole shares, so adding an integer purchase preserves the original fractional holding. Only report rendering rounds fractional share counts to three decimal places with `ROUND_HALF_UP`; exact integers remain compact integers. Display rounding never changes position values, percentages or cash. Aggregate exact holdings before formatting, so rounded account rows need not add up to the rounded portfolio share count. A very small positive position can display `0.000` shares while its full value and ownership still count.

Satellite purchase counts round up to meet their minimums; core purchase counts independently round down to whole shares. Core rounding remainders stay as cash, even when enough cash remains to buy a cheaper asset. There is no final cash sweep or automatic overweight core purchase to spend those remainders; minimum-borrowing enforcement is the explicit exception described above.

Reported dollar values are truncated, never rounded, to cents. Each displayed amount is truncated independently, so displayed line items, account totals, and the portfolio total can differ by a few cents even though the underlying `Decimal` values reconcile exactly. Portfolio and account `Equity` are recalculated from final holdings plus cash, including a leveraged account's debit balance. `Gross exposure` excludes cash and debt, so it can exceed 100% of equity while cash is negative.

Market requests run concurrently with up to eight workers. Outside `[strategy.core]` and `[instruments.substitutions]`, only Yahoo `quoteType == "ETF"` is treated as an ETF; missing, unknown, and every other type fall back to equity. Configured core and substitution tickers use the explicit ETF declarations described above. Instrument type does not change allocation order; the TOML order does. `fast_info.yearChange` is also collected for ETFs and cryptocurrencies alongside equities.

The full Markdown report shows a `Portfolio` section first (starting with a `Planned Purchases` table whenever new shares are scheduled), followed by each account in configuration order. Portfolio tables aggregate shares and values by actual ticker across all accounts and show portfolio percentages; account tables retain both account and portfolio percentages. Substitutes remain separate ticker rows with their `Counts Toward` target, so shares of different ETFs are never combined. Each level has a compact equity and cash summary. The portfolio summary also shows gross exposure, and each account summary shows its borrowing budget, actual debt, and blocked purchases when configured. Broker and account snake_case names are converted to title case. ETF rows include current prices, asset names, expense ratios and categories from `funds_data`, and substitution targets from configuration; equity rows include prices, asset names, market capitalization, and one-year price change from `fast_info`. Optional metadata failures display `—` and do not abort allocation.

For a shareable snapshot, use `--shareable` (optionally combined with `--current` to report actual current holdings and balances without simulating planned purchases or fetching quotes for unheld strategy targets). This mode outputs pretty-printed `PortfolioSnapshot` v1.0 JSON (`schemaVersion: "1.0"`) directly compatible with the website's `portfolio.json` schema (`summary`, `allocationTree`, `exposureTargets`, `holdings`, and `navHistory`). It keeps public metadata (asset names, current prices, `assetClass`, `bucket`, `countsToward`, `expenseRatioPct`, `oneYearChangePct`, `athDrawdownPct`, `ytdDrawdownPct`, `grossExposurePct`, `netCashPct`, `borrowingPct`, `futuresExposurePct`, and `totalExposurePct`) while omitting brokers, account names, share counts, crypto quantities, contract counts, position values, portfolio equity, borrowing dollars, planned purchases, and all account-level sections. The ticker mix and percentages can still be sensitive, so `portfolio.json` remains Git-ignored. Diagnostics stay on stderr, allowing stdout to be redirected cleanly into `portfolio.json`.

The configured leverage rate or amount is a planning budget, not a representation of actual broker buying power or regulatory approval. The allocator does not check whether an account or security is margin-eligible, model initial or maintenance requirements, apply broker house rules, accrue margin interest, simulate margin calls, or include taxes, commissions, bid–ask spreads, slippage, or price movement between planning and execution. Yahoo Finance values can be delayed or incomplete. The allocator assumes that every account amount and market price is in USD and performs no foreign-exchange conversion. Supply a current `money` equity snapshot or a current `fixed_assets.CASH` cash/debit snapshot consistent with the configured securities and recognized futures P&L; stale snapshots will not match the broker. Confirm the proposed trades and debit balance against the current brokerage statement before acting.

## Price Peaks and Drawdowns

Both reports add three public price metrics to ETF and equity rows: `ATH` (all-time high), `ATH Drawdown` and `YTD High Drawdown`. Each non-futures ticker requests one maximum-available daily history through the existing concurrent market-data boundary, using `High` rather than closing prices, regular sessions only, and `auto_adjust=True` / `back_adjust=False`. Yahoo's history accounts for splits, and yfinance applies the `Adj Close / Close` factor to historical OHLC to account for dividends as well. This expresses historical highs on the latest adjusted price basis, similar to forward-adjusted charts; it does not guarantee the same adjustment method as a particular A-share chart vendor. ATH means the maximum in Yahoo's available ticker history, which may not cover the instrument's entire lifetime or a predecessor ticker. There is no 52-week-high substitute. See [yfinance's price-adjustment guide](https://ranaroussi.github.io/yfinance/advanced/price_adjustment.html).

Drawdown is `(current price / adjusted high - 1) × 100%`: negative below the peak, zero at a new peak. The current quote is included when it exceeds the downloaded high, since daily history may lag. Do not rescale the whole adjusted history to match the current quote: a difference from the latest daily close can be a real price move. YTD uses rows from January 1 through the run date in the history's exchange timezone (UTC if timezone information is absent); last year's highs are never reused when the current year has no valid rows. Invalid/non-positive highs and future-dated rows are ignored. Unavailable history or a missing current-year high displays `—`, independently of valid current prices and other metadata. These are current declines from adjusted peaks, not the maximum historical drawdown or an account's realized return. Futures tables omit these metrics because rolling contract history is not a consistent dated-contract price series. Peak data is informational only and never changes allocations: valuation and purchases prefer the latest timestamped Yahoo Finance quote across regular, pre-market, and post-market sessions for equities and ETFs (falling back to `fast_info.lastPrice` when extended-hours quotes are unavailable; futures and cryptocurrencies already stream live in `fast_info.lastPrice`). The separate `1Y Change` field remains the price change from `fast_info.yearChange`, without dividend adjustment. Names reuse history metadata after the history request. See the [yfinance history interface](https://ranaroussi.github.io/yfinance/reference/api/yfinance.Ticker.history.html).

## Development

The project uses two-level Python 3.14 modules and subpackages under `src/` with offline deterministic tests mocking Yahoo Finance and `Decimal` accounting throughout.

```bash
uv sync --locked
uv run ruff format .
uv run ruff check .
uv run ruff format --check .
uv run pytest
uv run python -m compileall -q src tests
```

Licensed under GPL-3.0-or-later. See [LICENSE](LICENSE).

# Repository Guide

## Scope

Keep this repository a focused Python 3.14 CLI. Use flat modules under `src/`; do not add a nested package, framework, or service layer without a feature that requires it. The program plans trades but never places them.

## Layout

- `src/portfolio_allocator.py`: CLI and orchestration
- `src/configuration.py`: strict TOML models and normalization
- `src/market_data.py`: concurrent Yahoo Finance boundary
- `src/allocation.py`: account state and allocation engine
- `src/reporting.py`: deterministic Markdown report
- `tests/`: offline tests matching those responsibilities
- `config.toml`: private, Git-ignored portfolio snapshot

## Workflow

Use `uv`; never edit `uv.lock` manually.

```bash
uv sync --locked
uv run portfolio-allocator config.toml
uv run ruff format .
uv run ruff check .
uv run ruff format --check .
uv run pytest
uv run python -m compileall -q src tests
```

## Commits and Cleanup

All new commit messages must follow Conventional Commits: `type(scope): description`, with an optional scope. Use `feat` for features, `fix` for bug fixes, and appropriate types such as `docs`, `refactor`, `test`, `ci`, or `chore` otherwise. Mark breaking changes with `!` or a `BREAKING CHANGE:` footer. Example: `feat(reporting): add portfolio-level holdings`.

Before committing, run the required checks and inspect the staged diff. Commit only when requested, and push only with explicit authorization. Do not rewrite existing commit history to change message formatting unless separately requested.

When asked to remove all temporary files, finish validation first, then remove regenerable project artifacts including `.venv`, test and lint caches, bytecode, build outputs, and egg-info. Preserve `config.toml` and requested report files. Recreate the environment with `uv sync --locked` when needed.

## Contracts

- Configuration has exactly three supported top-level namespaces: `strategy` (required `core` and `satellite`), `accounts` (required broker-to-account mappings), and optional `instruments` (`substitutions` and `futures`, both empty by default). Do not accept legacy top-level tables or compatibility aliases. Global futures definitions belong to `instruments.futures`; held contract counts belong to `accounts.<broker>.<account>.futures`. Preserve declaration order within each allocation table and account mapping.
- Models forbid unknown fields. Broker and account names are lowercase snake_case; tickers are normalized uppercase without duplicates.
- `[strategy.satellite]` is non-empty, contains strict integer best-effort minimum exposure percentages from 0 through 100, and totals at most 100. Every entry, including zero, also requests at least one share; existing target and substitute shares count, futures do not. Unmet percentages or one-share objectives are not errors: buy as much as permitted and report actual results. Fetch prices for zero-percent satellite entries too. Zero core weights and zero fixed shares retain their existing meanings.
- Each individual equity may have only one positive-share account holder, including fractional fixed positions and non-allocation tickers. Reject multiple existing holders before allocation. Existing owners remain the sole eligible account even when blocked or unfunded. An unowned equity selects one eligible account by the largest `min(requested shares, whole-share capacity)`, with ties in configuration order; never split or relocate equities. ETFs retain multi-account support and existing target/substitute holder priority, with the same fulfillment ranking within holder and non-holder groups. Apply configured ETF declarations before ownership checks; other non-ETF metadata types retain the equity fallback.
- `[strategy.core]` uses strict integer percentages, is non-empty, totals exactly 100, and cannot overlap `[strategy.satellite]`. Configured core tickers are treated as ETFs; warn rather than abort when Yahoo metadata disagrees.
- `[instruments.substitutions]` maps an existing ETF ticker to one configured target ticker. Existing substitute value counts toward that target, new purchases use only the target, and substitute holders receive existing-holder placement priority. Sources cannot be allocation targets; all declared substitution tickers are treated as ETFs.
- Account net equity and security shares are non-negative. `fixed_assets.CASH` is a finite signed USD cash/debit amount, not shares; negative values represent existing borrowing. Reserve normalized `CASH` exclusively for fixed asset input: reject it in all other ticker fields, never fetch its quote, and exclude it from security holdings, ownership checks, asset targets and security rows. Preserve its monetary precision rather than applying share truncation. An account may set either `leverage_rate`, a strict integer percentage from 0 through 99 based on total portfolio net equity, or `leverage_amount`, a fixed non-negative USD amount. They are mutually exclusive, and at most one account may have a positive borrowing setting. `leverage_mode` is `max` by default (new purchases cannot take debt above the amount) or `min` (actual debt must reach it). Existing debt at or above either threshold is retained without errors, new purchases in that account, or sales; report actual debt and leverage even above the target. Minimum mode requires a rate or amount. Debt appears as negative cash; only the configured account may increase its debt. Never imply that the configured amount is broker-approved buying power.
- `blocked_assets` is an optional normalized, duplicate-free account ticker list. Existing positions remain and count toward targets, but the account receives no new purchases of those exact tickers.
- New purchases are whole shares. Parse TOML decimal literals directly as Decimal and retain full input share precision for valuation, ownership checks, aggregation and allocation; never truncate or round stored holdings. Only report rendering rounds fractional shares to three decimals using ROUND_HALF_UP, while exact integers remain compact. Aggregate full-precision shares before formatting; tiny positive holdings remain real holdings even if displayed as 0.000. Reported dollar values are truncated to cents. Derive final account and portfolio values and percentages from final holdings plus cash, not input money.
- Explicit `money` is authoritative net equity after debt and is mutually exclusive with `fixed_assets.CASH`, including an explicit zero. With money, initial cash is money minus fixed-security value. Without money, infer equity as fixed-security value plus CASH (default zero); reject negative inferred account equity. Cash remains available for allocation and borrowing rules still apply: omitting money never freezes an account. Negative cash is existing borrowing. Never expose the real config in tests or docs.
- Prices use `Decimal(str(value))` and must be finite and positive. Aggregate all price failures before aborting.
- The model assumes every account amount and market price is USD and performs no FX conversion. Keep those limitations and the required `money` snapshot semantics in README rather than repeating them in every report.
- `fetch_market_data()` is the only batch network boundary, uses at most eight threads, and reuses one `fast_info` object per ticker.
- Outside explicitly configured core and substitution assets, only normalized `quoteType == "ETF"` is an ETF. Type failures retain valid prices and fall back to equity; configured ETF type mismatches warn and use the config declaration.
- Reuse history metadata for asset names. ETF expense ratio and category come from `funds_data`; equity market cap and one-year change come from `fast_info`. Optional metadata failures return missing values without aborting.
- Non-futures quotes also expose optional `all_time_high` and `ytd_high`, from one `history(period="max", interval="1d", auto_adjust=True, back_adjust=False, actions=False, prepost=False)` request per ticker inside the existing batch boundary. Use valid positive finite daily High values adjusted for splits and dividends, not closes or 52-week metadata. Keep yfinance's latest adjusted price basis; never rescale all history to force its latest close to equal a newer quote. Filter future dates and derive YTD from the history exchange calendar year (UTC fallback for naive history). Include current quote in each available high so a new peak has zero drawdown. With no current-year rows, leave YTD missing, not last year's high. History failures keep valid prices and other metadata. Full and shareable ETF/equity tables show ATH plus `(price / high - 1)` drawdowns for ATH and YTD high; missing values display `—`. These adjusted historical metrics never affect allocation or the current `fast_info.lastPrice` used for valuation; `fast_info.yearChange` retains its price-change semantics. Rolling futures are excluded.
- Reports use one compact summary line before their tables. The full report includes a portfolio-level section aggregating shares and values by actual ticker, followed by the existing account-level sections, including configured blocked purchases. Portfolio tables omit the account-percentage column; account tables retain it. `--shareable` emits aggregate ETF and equity sections with public market metadata, substitution targets, gross exposure, portfolio percentages, cash percentage, and leverage percentages. It never emits brokers, account names, shares, position values, portfolio equity, borrowing dollars, blocked-purchase settings, or account-level sections.

## Allocation Semantics

- `[instruments.futures.SYMBOL]` declares `quote`, a positive finite USD-per-point `multiplier`, and an allocation `target`. Account `futures` maps declared symbols to strict positive integer long contract counts. Futures accounts follow the same money/CASH defaults as other accounts: omitting both means zero initial cash, without requiring an explicit CASH entry. Any supplied snapshot includes recognized futures P&L and collateral effects; notional never becomes equity or cash. Futures cannot also be securities. Fetch only held contract quotes through the existing batch boundary; no ETF/index price fallback.
- Fixed futures exposure is quote × multiplier × contracts. It changes neither net equity nor cash nor borrowing limits. Add it to the satellite planning base, grouped target values, the core pool and minimum-borrowing deviation scoring. Do not add ETF holder priority, trade futures, roll contracts or model short positions. `money` already includes futures P&L and collateral; margin reserves and daily settlement are not modeled. Rolling quotes estimate exposure, not exact dated-contract valuation.
- Reports retain securities-only asset tables and add separate futures and grouped exposure tables. Show total assets = equity + summed account debt, borrowing/equity, and (securities + futures exposure)/equity at portfolio and account levels. Never net other accounts' positive cash against debt. Shareable output omits contracts and notional dollars. Asset percentages plus cash total 100%; exposure percentages need not. Undefined account ratios display `—`.

1. Calculate the one permitted account's borrowing threshold from either its percentage of total net equity or its fixed dollar amount. Net equity is explicit money or fixed-security value plus CASH. Existing debt counts toward that final debt threshold, never as additional equity. Targets use net equity plus the greater of existing debt and the configured threshold in each account. Keep existing debt at or above the threshold in either mode without errors or trades in that account. Clamp its remaining buying power to zero so an exceeded threshold never reduces another account's core pool. Accounts with no positive borrowing setting may retain existing debt but cannot increase it. These are modeled constraints, not broker-approved buying power.
2. Process `[strategy.satellite]` first and `[strategy.core]` second. Within each table, preserve ticker declaration order; asset order is allocation priority.
3. Satellite targets are best-effort minimum percentages of total planned leveraged portfolio exposure, including futures. Subtract existing target, substitute and mapped futures values across all accounts, never sell surpluses, and round requested exposure deficits up to whole shares. Also request one whole share if combined target/substitute shares are below one. Under account buying power, ownership and blocked-purchase constraints, fill as much as possible and continue without an error for unfilled satellite objectives.
4. After satellite purchases, the core pool is grouped core holdings plus remaining cash and borrowing power. Iteratively freeze overweight core groups and renormalize the remaining weights over the remaining pool until every unfrozen target is reachable without sales; then buy only whole-share target deficits.
5. For each asset, respect blocked purchases. Equities stay with the sole owner or select one account by requested-share fulfillment and TOML tie order; never fall back to another account for an owned equity. ETFs process eligible target/substitute holders first, then non-holders, ranking within each group by requested-share fulfillment and TOML tie order. Fill each account before continuing; never split equities across accounts.
6. Preserve deterministic broker declaration order, then account declaration order within each broker. Retain uninvestable or unallocated money as account cash, represent drawn leverage as negative cash, and include it in the report.
   Independently round core target purchase counts down; satellite minimums round up. Do not sweep combined core rounding remainders into extra purchases merely to spend cash. Minimum-borrowing enforcement is the explicit exception.
7. During ordinary allocation, positive minimum leverage rounds the borrower's remaining share capacity up at the current asset boundary, without exceeding requested shares. Once debt reaches the minimum, never reopen the account for later purchases, even existing positions. Clamp remaining buying power to zero so overshoot does not reduce other accounts' core pool. If still below the minimum after ordinary allocation, reassign only new ETF purchases (including zero-percent satellite ETFs) in asset/account order, rounding the final lot up; never move fixed holdings or equities. If necessary, buy extra eligible positive-weight target shares, excluding equities owned by another account and preferring positions already held, then the smallest change in summed squared dollar target deviations, then overshoot, then declaration order. Include substitutes in deviations and retain original targets. Stop at the minimum; overshoot is less than the last share's price. With no eligible asset, raise a domain error before emitting Markdown: minimum borrowing remains mandatory. Preserve declaration order rather than sorting assets by price. Reports label minimum/maximum; shareable output exposes only percentages.

Schema or algorithm changes require matching README, private config, and focused-test updates.

## Engineering

Use modern Python 3.14 syntax and `Decimal` for all financial arithmetic. Prefer typed boundaries and immutable slotted value objects. Keep stdout as valid standalone Markdown and stderr for diagnostics. Domain failures return 1 without a traceback; unexpected errors remain visible.

Tests must mock yfinance and remain independent of networks, market hours, ordering, and rate limits. Preserve unrelated working-tree changes. Avoid discretionary code comments, but retain mandatory licensing headers.

Preserve `LICENSE`, `.copywrite.hcl`, and every Python header:

```text
# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later
```

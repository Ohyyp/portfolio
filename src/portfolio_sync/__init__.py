# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

import argparse
import sys
import tomllib
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from pydantic import ValidationError

from configuration import (
    AccountConfig,
    Config,
    ConfigError,
    load_config,
    merge_split_config,
    read_toml,
    resolve_holdings_path,
)

from .common import AccountSnapshot, SyncError
from .csv_parsers import detect_and_parse_source
from .toml_writer import (
    apply_snapshot_to_account,
    read_existing_etf_groups,
    render_config_toml,
    render_holdings_toml,
)


def sync_portfolio_config(
    source_paths: Sequence[Path],
    config_path: Path,
    *,
    dry_run: bool = False,
    delete_sources: bool = False,
) -> None:
    if not source_paths:
        raise SyncError("At least one broker export file (.har or .csv) is required")
    config = load_config(config_path)
    holdings_path = resolve_holdings_path(config_path)
    target_path = holdings_path or config_path

    by_broker: dict[str, dict[str, AccountSnapshot]] = {}
    for path in source_paths:
        broker, snapshots = detect_and_parse_source(path, config)
        broker_map = by_broker.setdefault(broker, {})
        for acct_key, snap in snapshots.items():
            prev = broker_map.get(acct_key)
            if prev is not None and prev.positions is not None and snap.positions is not None:
                raise SyncError(f"Duplicate export data for {broker}.{acct_key}")
            if prev is None or snap.positions is not None:
                broker_map[acct_key] = snap

    try:
        raw_target = target_path.read_text(encoding="utf-8")
    except OSError as error:
        raise SyncError(f"Unable to read config {target_path}: {error}") from error

    newline = "\r\n" if "\r\n" in raw_target else "\n"
    etf_groups = read_existing_etf_groups(raw_target)
    configured_futures = list(config.instruments.futures)
    prefix = "[dry-run] " if dry_run else ""

    notes: list[str] = []
    summaries: list[tuple[str, str, str | None, tuple[str, ...]]] = []
    updated_brokers: dict[str, dict[str, AccountConfig]] = {
        broker: dict(accounts) for broker, accounts in config.accounts.items()
    }

    for broker, broker_snapshots in by_broker.items():
        configured_accounts = config.accounts.get(broker)
        if not configured_accounts:
            raise SyncError(f"No [accounts.{broker}.*] accounts configured")
        for extra_key, extra_snap in broker_snapshots.items():
            if extra_key not in configured_accounts and extra_snap.has_data:
                notes.append(f"{prefix}Note: Ignoring unconfigured {broker}.{extra_key} ({extra_snap.source_label}).")
        for account_name, existing in configured_accounts.items():
            snap = broker_snapshots.get(account_name)
            if snap is None or snap.positions is None:
                reason = (
                    "positions were not loaded in this HAR; open that account tab before exporting to sync it"
                    if broker == "robinhood"
                    else "account was not present in the provided CSV export(s)"
                )
                summaries.append((broker, account_name, reason, ()))
                continue
            updated_acct, changes, acct_notes = apply_snapshot_to_account(
                broker, account_name, existing, snap, configured_futures, prefix=prefix
            )
            updated_brokers[broker][account_name] = updated_acct
            notes.extend(acct_notes)
            summaries.append((broker, account_name, None, changes))

    updated_config = config.model_copy(update={"accounts": updated_brokers})
    is_split = holdings_path is not None
    rendered = (
        render_holdings_toml(updated_config, etf_groups) if is_split else render_config_toml(updated_config, etf_groups)
    ).replace("\n", newline)
    try:
        parsed_rendered = tomllib.loads(rendered, parse_float=Decimal)
        if is_split:
            merge_split_config(read_toml(config_path, "config"), parsed_rendered, str(holdings_path))
        else:
            Config.model_validate(parsed_rendered)
    except (ConfigError, tomllib.TOMLDecodeError, ValidationError) as error:
        raise SyncError(f"Generated invalid {'holdings ' if is_split else ''}config: {error}") from error

    for note in notes:
        print(note, file=sys.stderr)
    for broker, account_name, skipped, changes in summaries:
        if skipped is not None:
            print(f"{prefix}Note: Skipping {broker}.{account_name} ({skipped}).", file=sys.stderr)
        elif changes:
            print(f"{prefix}Updated {broker}.{account_name}: {'; '.join(changes)}", file=sys.stderr)
        else:
            print(f"{prefix}No changes for {broker}.{account_name}.", file=sys.stderr)

    if not dry_run:
        try:
            with target_path.open("w", encoding="utf-8", newline="") as handle:
                handle.write(rendered)
        except OSError as error:
            raise SyncError(f"Unable to write config {target_path}: {error}") from error
        if delete_sources:
            for source in source_paths:
                try:
                    source.unlink()
                except OSError as error:
                    raise SyncError(f"Synced config, but failed to delete export {source}: {error}") from error


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="portfolio-sync",
        description="Sync [accounts.*] holdings from Robinhood .har and Fidelity/Schwab Positions .csv exports.",
    )
    parser.add_argument(
        "paths",
        nargs="+",
        type=Path,
        help="broker export files (.har / .csv), optionally followed by the config .toml path",
    )
    parser.add_argument(
        "-c",
        "--config",
        type=Path,
        default=None,
        help="path to the TOML configuration file (default: trailing .toml argument or config.toml)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="preview changes on stderr without writing the config file"
    )
    parser.add_argument(
        "--delete",
        action="store_true",
        help="delete the synced export files after a successful sync",
    )
    args = parser.parse_args(argv)
    try:
        paths = list(args.paths)
        if args.config is not None:
            sources, cfg_path = paths, args.config
        elif len(paths) >= 2 and paths[-1].suffix.lower() == ".toml":
            sources, cfg_path = paths[:-1], paths[-1]
        elif len(paths) == 1 and paths[0].suffix.lower() == ".toml":
            raise SyncError("At least one broker export file (.har or .csv) is required")
        else:
            sources, cfg_path = paths, Path("config.toml")
        sync_portfolio_config(sources, cfg_path, dry_run=args.dry_run, delete_sources=args.delete)
    except (ConfigError, SyncError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

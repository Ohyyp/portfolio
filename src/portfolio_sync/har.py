# Copyright Ohyyp 2026
# SPDX-License-Identifier: GPL-3.0-or-later

import base64
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlparse

from .common import AUTH_HEADERS, UUID_RE, SyncError, _read_text


def _extract_uuid(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    match = UUID_RE.search(value)
    return match.group(1).lower() if match else None


def _load_har_entries(path: Path) -> list[dict[str, object]]:
    raw = _read_text(path, "HAR")
    entries: list[dict[str, object]] = []
    try:
        payload = json.loads(raw)
        if isinstance(payload, dict) and isinstance(payload.get("log"), dict):
            raw_entries = payload["log"].get("entries")
            if isinstance(raw_entries, list):
                entries = [entry for entry in raw_entries if isinstance(entry, dict)]
    except json.JSONDecodeError:
        entries_index = raw.find('"entries"')
        bracket_index = raw.find("[", entries_index) if entries_index != -1 else -1
        if bracket_index != -1:
            pos, length, decoder = bracket_index + 1, len(raw), json.JSONDecoder()
            while pos < length:
                while pos < length and raw[pos] in " \t\r\n,":
                    pos += 1
                if pos >= length or raw[pos] == "]":
                    break
                try:
                    item, pos = decoder.raw_decode(raw, pos)
                except json.JSONDecodeError:
                    break
                if isinstance(item, dict):
                    entries.append(item)

    if not entries:
        raise SyncError(f"No HAR entries found in {path}")
    if any(
        isinstance(h, dict) and str(h.get("name", "")).lower() in AUTH_HEADERS and bool(h.get("value"))
        for entry in entries
        for h in entry.get("request", {}).get("headers", [])
        if isinstance(entry.get("request"), dict)
    ):
        print(
            "Warning: HAR contains authentication headers; prefer Chrome's 'Export HAR (sanitized)'.",
            file=sys.stderr,
        )
    return entries


def _decode_robinhood_json(entry: Mapping[str, object]) -> Mapping[str, object] | None:
    request, response = entry.get("request"), entry.get("response")
    if not isinstance(request, Mapping) or not isinstance(response, Mapping):
        return None
    if request.get("method") != "GET" or response.get("status") != 200:
        return None
    netloc = urlparse(str(request.get("url", ""))).netloc.lower()
    if netloc != "robinhood.com" and not netloc.endswith(".robinhood.com"):
        return None
    content = response.get("content")
    text = content.get("text") if isinstance(content, Mapping) else None
    if not isinstance(text, str) or not text:
        return None
    if content.get("encoding") == "base64":
        try:
            text = base64.b64decode(text).decode("utf-8", errors="replace")
        except ValueError, UnicodeDecodeError:
            return None
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, Mapping) else None

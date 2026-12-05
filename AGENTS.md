# Agent Guide

Python 3.14 trade-planning CLI (never places trades). Two-level modules and subpackages under `src/` (`portfolio_allocator`, `configuration`, `market_data`, `allocation`, `reporting`, `portfolio_sync`) with matching offline `tests/`. Read [README.md](README.md) and local `CONTEXT.md` (when present) for full domain and sync contracts before changing behavior.

## Workflow

```bash
uv sync --locked
uv run ruff format .
uv run ruff check .
uv run ruff format --check .
uv run pytest
uv run python -m compileall -q src tests
```

## Rules

- Use `Decimal` for all financial math, strict Pydantic models (`extra="forbid"`), and immutable slotted value objects. Keep stdout as standalone Markdown (or `PortfolioSnapshot` JSON with `--shareable`), stderr for diagnostics, and exit `1` without tracebacks on domain errors.
- Keep code, tests, and `config.toml` strictly free of comments and docstrings, while retaining `LICENSE`, `.copywrite.hcl`, and the two-line `GPL-3.0-or-later` header on every `.py` file.
- Mock `yfinance` in all tests; never depend on networks, market hours, or real private `config.toml`, `.csv`, `.har`, or `CONTEXT.md` data.
- When asked to clean temporary files, finish validation first, then delete `.venv`, caches, bytecode, `build/`, `dist/`, and `*.egg-info/` while preserving `config.toml`, `CONTEXT.md`, and requested reports.

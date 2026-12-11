"""The checks both reviewers make of their config before a run."""

from __future__ import annotations

import math
from typing import Protocol

from .llm import Price


class Budgeted(Protocol):
    """What these checks read of a reviewer's `config.Config`."""

    price: Price
    cap_usd_per_pr: float
    first_round_share: float
    # Values config.toml gives that are not allowed, found while loading it.
    load_errors: list[str]


def validate(cfg: Budgeted) -> list[str]:
    """Refuse to run on a config that cannot enforce its own cap, or that gives
    a value that is not allowed."""
    errs: list[str] = list(cfg.load_errors)
    prices = (
        cfg.price.input_per_mtok,
        cfg.price.output_per_mtok,
    )
    # `nan <= 0` is false, so a NaN price would pass a plain comparison and
    # then pass every budget check too.
    if any(not math.isfinite(p) or p <= 0 for p in prices):
        errs.append(
            "model.price.input_per_mtok / output_per_mtok must be set: the $ cap is enforced from them."
        )
    cache_prices = (cfg.price.cached_input_per_mtok, cfg.price.cache_write_per_mtok)
    if any(p is not None and (not math.isfinite(p) or p < 0) for p in cache_prices):
        errs.append(
            "model.price.cached_input_per_mtok / cache_write_per_mtok must be finite and not negative."
        )
    if not (math.isfinite(cfg.cap_usd_per_pr) and 0 < cfg.cap_usd_per_pr <= 5):
        errs.append("budget.cap_usd_per_pr must be in (0, 5].")
    if not 0 < cfg.first_round_share <= 1:
        errs.append("budget.first_round_share must be in (0, 1].")
    return errs

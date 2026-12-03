"""Exact rate-change detection: today's freshly read rates against the last approved snapshot.

A rate cell is one bank product x the bank's own amount slab x tenor range, matched on the numeric range (not the label),
so a renamed label is not a change. Only sources READ TODAY are compared: a cached or failed source is reported as
unavailable, never as "no change".
"""

from dataclasses import dataclass

import pandas as pd
from src.domain.buckets import Bucket, amount_buckets

KEY = ["source_id", "amt_lo", "amt_hi", "d_lo", "d_hi"]
COLUMNS = [
    "bank", "product", "source_id", "amt_label", "tenor_label", "std_slabs", "amt_lo", "amt_hi", "d_lo", "d_hi",
    "old_rate", "new_rate", "change_bps", "kind", "old_effective", "new_effective", "large",
]  # fmt: skip


@dataclass
class SourceChange:
    source_id: str
    bank: str
    product: str
    outcome: str  # changed | no_change | first_read | effective_only
    n_changed: int = 0
    n_added: int = 0
    n_removed: int = 0
    old_effective: str = ""
    new_effective: str = ""


def _keyed(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    for c in ("amt_lo", "amt_hi", "d_lo", "d_hi"):
        d[c] = d[c].astype(float).round(6)
    return d.drop_duplicates(KEY, keep="last")


def std_slabs(lo: float, hi: float, buckets: list[Bucket]) -> str:
    """The standard display slabs a bank's own amount range touches, e.g. '₹5–10 Cr' or '₹20–25 Cr, ₹25–30 Cr'."""
    return ", ".join(b.label for b in buckets if lo < b.hi and hi > b.lo)


def _latest(values) -> str:
    return max((str(v) for v in values if str(v).strip() and str(v).lower() not in ("nan", "none")), default="")


def detect(run_rates: pd.DataFrame | None, baseline: pd.DataFrame | None, fresh_sources: list[str], large_bps: float = 50):
    """(changes table, [SourceChange]) for the sources read fresh in this run."""
    if run_rates is None or not fresh_sources:
        return pd.DataFrame(columns=COLUMNS), []
    buckets = amount_buckets()
    cur = _keyed(run_rates[run_rates.source_id.isin(fresh_sources) & (run_rates.status != "stale")])
    base = _keyed(baseline[baseline.source_id.isin(fresh_sources)]) if baseline is not None and len(baseline) else cur.iloc[0:0]
    cols = KEY + ["bank", "product", "amt_label", "tenor_label", "rate", "effective"]
    m = cur[cols].merge(base[cols], on=KEY, how="outer", suffixes=("_new", "_old"), indicator=True)
    for c in ("bank", "product", "amt_label", "tenor_label"):
        m[c] = m[f"{c}_new"].fillna(m[f"{c}_old"])
    m["kind"] = m["_merge"].map({"left_only": "added", "right_only": "removed", "both": "changed"})
    m = m.rename(columns={"rate_old": "old_rate", "rate_new": "new_rate", "effective_old": "old_effective", "effective_new": "new_effective"})

    summaries = []
    for sid in fresh_sources:
        mine = m[m.source_id == sid]
        if mine.empty:
            continue
        had_base = bool((mine.kind != "added").any())
        diff = mine[(mine.kind == "changed") & ((mine.new_rate - mine.old_rate).abs() > 1e-9)]
        added, removed = int((mine.kind == "added").sum()), int((mine.kind == "removed").sum())
        old_eff, new_eff = _latest(mine.old_effective), _latest(mine.new_effective)
        if not had_base:
            outcome = "first_read"
        elif len(diff) or added or removed:
            outcome = "changed"
        else:
            outcome = "effective_only" if old_eff and new_eff and old_eff != new_eff else "no_change"
        first = mine.iloc[0]
        summaries.append(SourceChange(sid, first.bank, first["product"], outcome, len(diff), added if had_base else 0, removed, old_eff, new_eff))

    # one row per changed cell (added / removed cells only when the source had a baseline - a first read is not a change)
    first_reads = {s.source_id for s in summaries if s.outcome == "first_read"}
    rows = m[~m.source_id.isin(first_reads)]
    rows = rows[(rows.kind != "changed") | ((rows.new_rate - rows.old_rate).abs() > 1e-9)].copy()
    if rows.empty:
        return pd.DataFrame(columns=COLUMNS), summaries
    rows["change_bps"] = ((rows.new_rate - rows.old_rate) * 100).round(1)
    rows["std_slabs"] = [std_slabs(lo, hi, buckets) for lo, hi in zip(rows.amt_lo, rows.amt_hi, strict=True)]
    rows["large"] = rows.change_bps.abs() >= large_bps
    rows = rows.sort_values(["kind", "change_bps"], key=lambda s: s.abs() if s.name == "change_bps" else s, ascending=[True, False])
    return rows[COLUMNS].reset_index(drop=True), summaries

"""The market analysis shown on the dashboard, computed with the dashboard's own engine (src/domain/market.py),
so the report and the screens always show the same numbers.

Only current rates are compared (carried-forward rates are excluded, as on the dashboard by default), so an older Sberbank
rate is never presented as today's rate.
"""

from dataclasses import dataclass, field

import pandas as pd
from src.config import settings as S
from src.domain import market as M
from src.domain.buckets import amount_buckets, bucket_for
from src.domain.parsing import fmt_day

SBER_BANK = "Sberbank"


@dataclass
class Market:
    """The headline picture for the summary and the e-mail (the interactive page uses `payload`)."""

    amount: float  # typical amount of the headline slab
    band: str
    tenor: int
    tenor_label: str
    sber_available: bool
    sber_effective: str = ""
    sber_last: dict | None = None  # Sberbank not read: its last verified rate, dated, never used in comparisons
    headline: dict = field(default_factory=dict)  # the dashboard's five headline numbers
    ranking: pd.DataFrame | None = None  # banks at the headline slab x tenor
    banks_compared: int = 0


def build(df: pd.DataFrame | None, amount: float, tenor: int, policy: str = "callable") -> Market | None:
    if df is None or df.empty:
        return None
    buckets = amount_buckets()
    b = bucket_for(buckets, amount) or buckets[0]
    r = M.scenarios(df, None, sorted(set(S.MARKET_TENORS) | {tenor}), S.DEFAULT_STATUSES, policy)
    rows, scen = r["rows"], r["scen"]
    sber_rows = df[(df.series == S.SBER) & df.status.isin(S.DEFAULT_STATUSES)]
    eff = max((str(v) for v in sber_rows.effective.dropna() if str(v).strip() and str(v) != "nan"), default="")
    mk = Market(b.rep, b.label, tenor, fmt_day(tenor), sber_available=len(sber_rows) > 0, sber_effective=eff)
    if scen.empty:
        return mk
    for c in ("sb_rate", "peer_median", "peer_max", "gap_median_bps", "bps_to_lead"):
        scen[c] = pd.to_numeric(scen[c], errors="coerce")
    mk.headline = M.headline(scen, b.rep, tenor)
    one = rows[(rows.amount == b.rep) & (rows.tenor_days == tenor) & rows.rate.notna()]
    mk.ranking = one.sort_values("rate", ascending=False)[["bank", "product", "rate", "gap_bps", "bucket_detail", "status", "effective"]].reset_index(drop=True)
    mk.banks_compared = int(rows.loc[rows.rate.notna(), "bank"].nunique())
    if not mk.sber_available:  # reference only: Sberbank's last verified rate, clearly dated
        old = M.scenarios(df, [b.rep], [tenor], S.STATUSES, policy)["rows"]
        old = old[(old.bank == SBER_BANK) & old.rate.notna()]
        if len(old):
            mk.sber_last = dict(rate=float(old.rate.iloc[0]), effective=str(old.effective.iloc[0]))
    return mk


def _r(v, nd=3):
    """JSON-safe number (None for missing)."""
    return None if v is None or pd.isna(v) else round(float(v), nd)


def payload(df: pd.DataFrame | None, policies=("callable", "noncallable")) -> dict | None:
    """Everything the interactive report needs, for every standard slab x period and both products - computed by the
    dashboard's engine, so a filter in the report shows exactly what the dashboard shows for the same choice."""
    if df is None or df.empty:
        return None
    buckets = amount_buckets()
    tenors = list(S.MARKET_TENORS)
    ai = {b.rep: i for i, b in enumerate(buckets)}
    ti = {t: j for j, t in enumerate(tenors)}
    out = dict(
        slabs=[b.label for b in buckets],
        reps=[b.rep for b in buckets],
        tenors=[fmt_day(t) for t in tenors],
        tenor_days=tenors,
        products={},
        tol=S.COMPETITIVE_TOLERANCE_PP,
    )
    for pol in policies:
        r = M.scenarios(df, None, tenors, S.DEFAULT_STATUSES, pol)
        rows, scen = r["rows"], r["scen"]
        banks = sorted(rows.bank.unique(), key=lambda b: (b != SBER_BANK, b))
        rate = {b: [[None] * len(tenors) for _ in buckets] for b in banks}
        detail, meta = {}, {}
        for x in rows.itertuples():
            i, j = ai.get(x.amount), ti.get(x.tenor_days)
            if i is None or j is None:
                continue
            rate[x.bank][i][j] = _r(x.rate)
            if isinstance(x.bucket_detail, str) and x.bucket_detail.strip():
                detail[f"{x.bank}|{i}|{j}"] = x.bucket_detail
        for b, g in rows.groupby("bank"):
            eff = max((str(v) for v in g.effective.dropna() if str(v).strip() and str(v) != "nan"), default="")
            meta[b] = dict(product=str(g["product"].iloc[0]), effective=eff, proxy=bool((g.status == "proxy").any()))
        sc = [[None] * len(tenors) for _ in buckets]
        for x in scen.itertuples():
            i, j = ai.get(x.amount), ti.get(x.tenor_days)
            if i is None or j is None:
                continue
            sc[i][j] = dict(
                sb=_r(x.sb_rate), med=_r(x.peer_median), max=_r(x.peer_max), best=(x.best_peer_bank or None) if isinstance(x.best_peer_bank, str) else None,
                rank=_r(x.sb_rank, 0), n=_r(x.ranked, 0), gap=_r(x.gap_median_bps, 1), lead=_r(x.bps_to_lead, 1), cost=_r(x.cost_to_lead_lakh, 2), pos=x.position,
            )  # fmt: skip
        out["products"][pol] = dict(banks=banks, meta=meta, rate=rate, detail=detail, scen=sc)

    sber = df[(df.series == S.SBER) & df.status.isin(S.DEFAULT_STATUSES)]
    out["sber_available"] = len(sber) > 0
    if not out["sber_available"]:  # reference only, clearly dated: Sberbank's last verified rates (never ranked)
        old = M.scenarios(df, None, tenors, S.STATUSES, "callable")["rows"]
        old = old[old.bank == SBER_BANK]
        grid = [[None] * len(tenors) for _ in buckets]
        for x in old.itertuples():
            if x.amount in ai and x.tenor_days in ti:
                grid[ai[x.amount]][ti[x.tenor_days]] = _r(x.rate)
        eff = max((str(v) for v in old.effective.dropna() if str(v).strip() and str(v) != "nan"), default="")
        out["sber_last"] = dict(rate=grid, effective=eff) if old.rate.notna().any() else None
    return out


def history(runs: list[tuple[str, pd.DataFrame]], policies=("callable", "noncallable")) -> list[dict]:
    """Trend: for each day's check, Sberbank's rate and rank, market median and best rate on every standard slab x period (all banks)."""
    buckets = amount_buckets()
    tenors = list(S.MARKET_TENORS)
    ai = {b.rep: i for i, b in enumerate(buckets)}
    ti = {t: j for j, t in enumerate(tenors)}
    out = []
    for created, df in runs:
        day = dict(date=created[:10], products={})
        for pol in policies:
            scen = M.scenarios(df, None, tenors, S.DEFAULT_STATUSES, pol)["scen"]
            g = {k: [[None] * len(tenors) for _ in buckets] for k in ("sb", "med", "max", "rank")}
            for x in scen.itertuples():
                i, j = ai.get(x.amount), ti.get(x.tenor_days)
                if i is not None and j is not None:
                    g["sb"][i][j], g["med"][i][j], g["max"][i][j], g["rank"][i][j] = _r(x.sb_rate), _r(x.peer_median), _r(x.peer_max), _r(x.sb_rank, 0)
            day["products"][pol] = g
        out.append(day)
    return out

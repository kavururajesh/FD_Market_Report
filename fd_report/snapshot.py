"""What the MVP's refresh produced, read-only: the latest check, the data the report analyses, the previous check it is
compared with, and the state of every bank source.

A check (run) is USABLE for the report when it passed validation:
  published       - approved and live in the dashboard
  pending_review  - validated, waiting for a person's approval (e.g. the HDFC / HSBC proxy tables)
  blocked only because Sberbank's own page could not be read - every other bank was read and validated; Sberbank is then
                  shown as "not read" and never compared on an older rate
Any other blocked run is not used for analysis; the report says so and uses the latest usable check instead.

Source states:
  read        - read from the bank's official page / PDF in this check
  cached      - the site could not be reached; the scraper reused its last good copy (not a fresh confirmation)
  failed      - nothing could be read; the last verified rates were carried forward
  not_checked - configured, but not part of this check
"""

from contextlib import closing
from dataclasses import dataclass, field

import pandas as pd
from src.memory.store import Store
from src.tools.sources import load_sources

STATE_LABEL = {
    "read": "Read today",
    "cached": "Site not reachable - last good copy reused",
    "failed": "Could not be read - last verified rates kept",
    "not_checked": "Not checked in this run",
}
BASIS = {
    "published": "approved and published",
    "pending_review": "validated, waiting for approval",
    "sber_only": "validated; Sberbank's page could not be read",
}


@dataclass
class SourceCheck:
    source_id: str
    bank: str
    product: str
    url: str
    state: str
    effective: str = ""
    rows: int = 0
    message: str = ""
    last_success: str = ""

    @property
    def label(self) -> str:
        return STATE_LABEL[self.state]


@dataclass
class Snapshot:
    run: dict | None  # the latest check (any status)
    run_rates: pd.DataFrame | None
    data_run: dict | None = None  # the check the market analysis uses
    data_rates: pd.DataFrame | None = None
    data_basis: str = ""  # published | pending_review | sber_only
    baseline: dict | None = None  # the previous check the changes are compared with
    baseline_rates: pd.DataFrame | None = None
    checks: list[SourceCheck] = field(default_factory=list)
    history: list[tuple[str, pd.DataFrame]] = field(default_factory=list)  # (created, rates): latest usable check per day, oldest first

    @property
    def run_id(self) -> str | None:
        return self.run["run_id"] if self.run else None

    @property
    def run_date(self) -> str:
        return (self.run or {}).get("created", "")[:10]

    @property
    def data_id(self) -> str | None:
        return self.data_run["run_id"] if self.data_run else None

    @property
    def baseline_id(self) -> str | None:
        return self.baseline["run_id"] if self.baseline else None

    @property
    def baseline_created(self) -> str:
        return (self.baseline or {}).get("created", "")

    def checked_on(self, day: str) -> bool:
        return self.run_date == day


def basis(run: dict | None) -> str | None:
    """Why a check is usable for the report, or None when it is not."""
    if not run:
        return None
    if run["status"] in ("published", "pending_review"):
        return run["status"]
    errors = ((run.get("qa") or {}).get("errors")) or []
    if run["status"] == "blocked" and errors and all(str(e).startswith("Sberbank") for e in errors):
        return "sber_only"
    return None


def _last_success(store: Store) -> dict[str, str]:
    """Latest check in which each source was read fresh from the bank (not from the cache)."""
    sql = (
        "SELECT s.source_id, MAX(r.created) AS at FROM source_results s JOIN runs r ON r.run_id = s.run_id "
        "WHERE s.ok = 1 AND s.method <> 'scraper_cache' AND r.mode = 'live' GROUP BY s.source_id"
    )
    with closing(store._conn()) as con:
        return {r["source_id"]: r["at"] for r in con.execute(sql)}


def _state(result: dict | None, carried: set[str]) -> str:
    if result is None:
        return "not_checked"
    if not result["ok"] or result["source_id"] in carried:
        return "failed"
    return "cached" if result["method"] == "scraper_cache" else "read"


def load(store: Store | None = None, run_id: str | None = None, sources=None, compare_with: str = "validated", history_days: int = 14) -> Snapshot:
    store = store or Store()
    runs = store.list_runs(200)
    runs = runs[runs["mode"] == "live"] if len(runs) else runs
    ids = list(runs["run_id"]) if len(runs) else []  # newest first
    if run_id is None and ids:
        run_id = ids[0]
    run = store.get_run(run_id) if run_id else None
    snap = Snapshot(run=run, run_rates=store.load_rates(run_id) if run else None)

    # the data to analyse: this check if usable, otherwise the latest usable one before it
    older = ids[ids.index(run_id) :] if run_id in ids else []
    for rid in older:
        r = run if rid == run_id else store.get_run(rid)
        if basis(r):
            snap.data_run, snap.data_basis = r, basis(r)
            snap.data_rates = snap.run_rates if rid == run_id else store.load_rates(rid)
            break

    # the previous check to compare with: an earlier DAY's usable check (or the last approved one)
    if snap.data_run:
        day = snap.data_run["created"][:10]
        for rid in ids[ids.index(snap.data_id) + 1 :]:
            r = store.get_run(rid)
            ok = r["status"] == "published" if compare_with == "approved" else bool(basis(r)) and r["created"][:10] < day
            if ok:
                snap.baseline, snap.baseline_rates = r, store.load_rates(rid)
                break

    # trend: the latest usable check of each day, up to `history_days` days, ending with the analysed check
    if snap.data_run:
        seen = {snap.data_run["created"][:10]}
        snap.history = [(snap.data_run["created"], snap.data_rates)]
        for rid in ids[ids.index(snap.data_id) + 1 :]:
            if len(snap.history) >= history_days:
                break
            r = store.get_run(rid)
            if r["created"][:10] not in seen and basis(r):
                seen.add(r["created"][:10])
                snap.history.append((r["created"], store.load_rates(rid)))
        snap.history.reverse()

    results = {r["source_id"]: r for r in (run or {}).get("sources", [])}
    carried = set(((run or {}).get("qa") or {}).get("carried") or [])
    success = _last_success(store)
    for s in sources if sources is not None else load_sources():
        if not s.enabled:
            continue
        res = results.get(s.id)
        state = _state(res, carried)
        detail = (res or {}).get("detail") or {}
        rates = snap.run_rates[snap.run_rates.source_id == s.id] if snap.run_rates is not None else pd.DataFrame()
        eff = max((str(v) for v in rates.get("effective", pd.Series(dtype=str)).dropna() if str(v).strip() and str(v) != "nan"), default="")
        msg = ""
        if state == "failed":
            msg = "; ".join(detail.get("errors") or [])[:240] or "carried forward from the last verified data"
        elif state == "cached":
            msg = next((w for w in detail.get("warnings") or [] if "last good read" in w), "")[:240]
        snap.checks.append(SourceCheck(s.id, s.bank, s.product, s.url, state, eff, int(len(rates)) if state == "read" else 0, msg, success.get(s.id, "")))
    return snap

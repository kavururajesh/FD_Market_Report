"""Builds the market report: today's check, rate changes, the dashboard's analysis, data quality - then renders HTML.

All sentences are written by fixed rules from computed numbers (no language model), so every figure is traceable.
"""

import json
import re
import textwrap
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd
from jinja2 import Environment, FileSystemLoader, select_autoescape

from fd_report import analysis, changes, charts
from fd_report.settings import Settings
from fd_report.snapshot import BASIS, Snapshot

TEMPLATES = Path(__file__).with_name("templates")
STATUS = {  # today's check -> (tone, headline)
    "published": ("ok", "Today's check is validated and approved"),
    "pending_review": ("ok", "Today's check is validated (waiting for formal approval)"),
    "sber_only": ("warn", "Today's check is validated - Sberbank's own page could not be read"),
    "blocked": ("bad", "Today's check could not be used"),
    "not_today": ("bad", "No Live check ran today"),
    "never": ("bad", "No Live check has run yet"),
}


@dataclass
class Report:
    day: str
    generated_at: str
    snap: Snapshot
    status: str
    tone: str
    status_title: str
    status_text: str
    kpis: list[tuple[str, str, str]] = field(default_factory=list)  # (value, label, tone) - today's check
    market_kpis: list[tuple[str, str, str, str]] = field(default_factory=list)  # (label, value, sub, tone) - as on the dashboard
    summary: list[str] = field(default_factory=list)
    changes: pd.DataFrame | None = None
    outcomes: dict[str, list] = field(default_factory=dict)
    market: analysis.Market | None = None
    data_note: str = ""
    change_summary: list[dict] = field(default_factory=list)  # one row per bank product: counts, range, largest move
    figures: dict[str, tuple[str, bytes]] = field(default_factory=dict)  # name -> (svg, png)
    large_bps: float = 50
    policy: str = "callable"
    payload: dict = field(default_factory=dict)  # data behind the interactive page

    @property
    def subject(self) -> str:
        n = 0 if self.changes is None else int((self.changes.kind == "changed").sum())
        what = "no rate changes" if n == 0 else f"{n} rate change{'s' if n != 1 else ''}"
        if self.status in ("blocked", "not_today", "never"):
            what = self.status_title.lower()
        return f"Corporate FD market report - {_nice_day(self.day)} - {what}"


def _nice_day(day: str) -> str:
    return datetime.strptime(day, "%Y-%m-%d").strftime("%d %b %Y").lstrip("0")


def _when(v) -> str:
    return str(v)[:16].replace("T", " ") if v else "–"


def _has(v) -> bool:
    """A real number (not None / NaN)."""
    return v is not None and not pd.isna(v)


def _pct(v) -> str:
    return "–" if not _has(v) else f"{float(v):.2f}%"


def _plain_reason(text: str) -> str:
    """A run's reason without the technical error detail (that stays in the data-quality table), never cut mid-word."""
    text = re.split(r" \((?:[A-Z]\w*Error|[A-Z]\w*Exception)[:)]", str(text))[0]
    return textwrap.shorten(text, 220, placeholder="…")


VERIFY_SHARE = 0.5  # half or more of a source's cells changed in one day: likely a new rate sheet - check it


def summarise(ch: pd.DataFrame, large_bps: float) -> list[dict]:
    """Per bank product: how many cells moved up / down, the range, the largest move, new / removed cells and whether to verify."""
    out = []
    if ch is None or ch.empty:
        return out
    for (bank, product), g in ch.groupby(["bank", "product"], sort=False):
        c = g[g.kind == "changed"]
        big = c.loc[c.change_bps.abs().idxmax()] if len(c) else None
        out.append(
            dict(
                bank=bank, product=product, changed=len(c), up=int((c.change_bps > 0).sum()), down=int((c.change_bps < 0).sum()),
                min_bps=float(c.change_bps.min()) if len(c) else None, max_bps=float(c.change_bps.max()) if len(c) else None,
                added=int((g.kind == "added").sum()), removed=int((g.kind == "removed").sum()),
                largest=(f"{big.amt_label}, {big.tenor_label}: {_pct(big.old_rate)} → {_pct(big.new_rate)} ({big.change_bps:+g} bps)" if big is not None else ""),
                verify=bool(len(c) and c.large.any()) or bool((g.kind != "changed").any()),
                effective=f"{_latest(g.old_effective)} → {_latest(g.new_effective)}",
            )
        )  # fmt: skip
    return sorted(out, key=lambda x: (-(x["changed"] + x["added"] + x["removed"])))


def _latest(values) -> str:
    return max((str(v) for v in values if str(v).strip() and str(v).lower() not in ("nan", "none")), default="–")


def _status(snap: Snapshot, day: str) -> str:
    if snap.run is None:
        return "never"
    if not snap.checked_on(day):
        return "not_today"
    return snap.data_basis if snap.data_run is snap.run else "blocked"


def build(snap: Snapshot, cfg: Settings, day: str | None = None) -> Report:
    day = day or datetime.now().strftime("%Y-%m-%d")
    status = _status(snap, day)
    tone, title = STATUS[status]
    rep = Report(day, datetime.now().strftime("%Y-%m-%d %H:%M"), snap, status, tone, title, "", large_bps=cfg.large_move_bps, policy=cfg.policy)

    checks = snap.checks
    fresh = [c.source_id for c in checks if c.state == "read"]
    unavailable = [c for c in checks if c.state in ("failed", "cached", "not_checked")]
    banks_all = sorted({c.bank for c in checks})
    banks_read = sorted({c.bank for c in checks if c.state == "read"})
    run = snap.run or {}

    # -- today's check
    at = run.get("created", "")[11:16]
    if status == "published":
        rep.status_text = f"Check {snap.run_id} at {at}: every bank validated and approved - the same rates RMs see in the dashboard."
    elif status == "pending_review":
        rep.status_text = (
            f"Check {snap.run_id} at {at} passed validation. It has warnings a person should confirm (for example HDFC / HSBC proxy tables); "
            f"approve it in the MVP with: python -m src.main approve {snap.run_id}"
        )
    elif status == "sber_only":
        rep.status_text = (
            f"Check {snap.run_id} at {at}: every other bank was read and validated. Sberbank's own page could not be reached from this network, "
            "so Sberbank is not ranked today - run the check on the office network to include it."
        )
    elif status == "blocked":
        why = "; ".join(_plain_reason(x) for x in (run.get("reasons") or [])[:2])
        rep.status_text = f"Check {snap.run_id}: {why or 'validation failed'}."
    elif status == "not_today":
        rep.status_text = f"The latest Live check is from {snap.run_date}. Run run_report.bat (or check the scheduled task and the network)."
    else:
        rep.status_text = "Run run_report.bat on a network that can reach the bank websites."
    if snap.data_run and snap.data_run is not snap.run:
        rep.data_note = f"The analysis below uses the latest usable check: {snap.data_id} ({_when(snap.data_run['created'])}, {BASIS[snap.data_basis]})."
    elif snap.data_run:
        rep.data_note = f"Analysis of today's check {snap.data_id} ({_when(snap.data_run['created'])}, {BASIS[snap.data_basis]})."

    # -- changes: only when today's check is the analysed one
    if snap.data_run is not None and snap.data_run is snap.run:
        rep.changes, summaries = changes.detect(snap.data_rates, snap.baseline_rates, fresh, cfg.large_move_bps)
    else:
        rep.changes, summaries = pd.DataFrame(columns=changes.COLUMNS), []
    by_outcome = {k: [s for s in summaries if s.outcome == k] for k in ("changed", "no_change", "effective_only", "first_read")}
    rep.outcomes = dict(by_outcome, unavailable=unavailable)
    changed = rep.changes[rep.changes.kind == "changed"] if len(rep.changes) else rep.changes
    n_changed = len(changed)
    rep.change_summary = summarise(rep.changes, cfg.large_move_bps)

    # -- the dashboard's analysis on the selected data
    rep.market = mk = analysis.build(snap.data_rates, cfg.headline_amount, cfg.headline_tenor, cfg.policy)

    # -- headline cards
    rep.kpis = [
        (str(len(banks_all)), "banks monitored", ""),
        (f"{len(fresh)} of {len(checks)}", "sources read today" if status not in ("not_today", "never") else "sources read (latest check)", "ok" if len(fresh) == len(checks) else "warn"),
        (str(n_changed), "rate changes vs previous day", "info" if n_changed else ""),
        (str(len(unavailable)), "sources unavailable", "bad" if unavailable else "ok"),
    ]  # fmt: skip
    if mk:
        h = mk.headline
        sub = f"{mk.band} · {mk.tenor_label}"
        if _has(h.get("sb_rate")):
            gap = h.get("gap_median_bps")
            rep.market_kpis = [
                ("Sberbank rate", _pct(h["sb_rate"]), f"{sub} · as of {mk.sber_effective or '–'}", "accent"),
                ("Rank", f"{int(h['rank'])}", f"out of {int(h['ranked'])} banks", ""),
                ("Gap to market median", f"{float(gap):+.0f} bps" if _has(gap) else "–", f"median {_pct(h.get('peer_median'))}", "up" if _has(gap) and gap > 0 else "down" if _has(gap) and gap < 0 else ""),
                ("Increase needed to be #1", f"{float(h['bps_to_lead']):g} bps" if _has(h.get("bps_to_lead")) else "–", f"best other bank: {h.get('best_peer') or '–'} {_pct(h.get('peer_max'))}", ""),
                ("Position", str(h.get("position") or "–"), f"#1 in {h.get('leads', 0)} of {h.get('comparable', 0)} cases, behind in {h.get('lagging', 0)}", ""),
            ]  # fmt: skip
        else:
            last = f"last verified {_pct(mk.sber_last['rate'])} on {mk.sber_last['effective']}" if mk.sber_last else "no current rate"
            rep.market_kpis = [
                ("Sberbank rate", "Not read", f"{sub} · {last}", "warn"),
                ("Best competitor", _pct(h.get("peer_max")), f"{h.get('best_peer') or '–'} · {sub}", ""),
                ("Market median", _pct(h.get("peer_median")), f"{int(h.get('ranked') or 0)} banks compared", ""),
            ]

    # -- executive summary
    s = rep.summary
    if status not in ("not_today", "never"):
        s.append(f"Live check of {len(checks)} official sources at {len(banks_all)} banks: {len(fresh)} read today, {len(unavailable)} unavailable.")
    if snap.data_run is not None and snap.data_run is snap.run:
        if snap.baseline is None:
            s.append("First usable check - there is no earlier day to compare with; changes will be reported from the next day.")
        elif n_changed == 0 and not any(x.n_added or x.n_removed for x in by_outcome["changed"]):
            s.append(f"No rate changes detected: every rate read today matches the previous check ({_when(snap.baseline_created)}).")
        else:
            up, down = int((changed.change_bps > 0).sum()), int((changed.change_bps < 0).sum())
            banks = changed.bank.nunique() if n_changed else rep.changes.bank.nunique()
            line = f"{n_changed} rate change{'s' if n_changed != 1 else ''} at {banks} bank{'s' if banks != 1 else ''} since the previous check ({_when(snap.baseline_created)}; {up} up, {down} down)."
            if n_changed:
                top = changed.iloc[0]
                line += f" Largest: {top.bank} {top['product']}, {top.amt_label}, {top.tenor_label}: {_pct(top.old_rate)} → {_pct(top.new_rate)} ({top.change_bps:+g} bps)."
            s.append(line)
            other = int((rep.changes.kind != "changed").sum())
            if other:
                s.append(f"{other} rate cell{'s' if other != 1 else ''} newly published or no longer published - check the bank's page (section 1).")
            big = int(changed.large.sum()) if n_changed else 0
            if big:
                s.append(f"{big} change{'s' if big != 1 else ''} of {cfg.large_move_bps:g} bps or more - check against the bank's page before quoting.")
    if mk:
        h = mk.headline
        if _has(h.get("sb_rate")):
            gap = h.get("gap_median_bps")
            s.append(
                f"At {mk.band}, {mk.tenor_label}: Sberbank pays {_pct(h['sb_rate'])} and ranks {int(h['rank'])} of {int(h['ranked'])}; market median {_pct(h['peer_median'])}"
                + (f" ({float(gap):+.0f} bps)" if _has(gap) else "")
                + f"; best competitor {h['best_peer']} at {_pct(h['peer_max'])}."
            )
        elif mk.sber_available:
            s.append(f"At {mk.band}, {mk.tenor_label} there is no single comparable Sberbank rate, so no rank is given for this cell - see the heatmap.")
        else:
            last = (
                f" Its last verified rate ({_pct(mk.sber_last['rate'])}, as of {mk.sber_last['effective']}) is shown for reference only."
                if mk.sber_last
                else ""
            )
            s.append(f"Sberbank's own page was not read, so Sberbank is not ranked - an older rate is never shown as current.{last}")
            if _has(h.get("peer_max")):
                s.append(
                    f"At {mk.band}, {mk.tenor_label} the best competitor rate is {_pct(h['peer_max'])} ({h['best_peer']}); market median {_pct(h['peer_median'])}."
                )
    if unavailable and status not in ("not_today", "never"):
        names = ", ".join(f"{c.bank} {c.product}" for c in unavailable[:6]) + ("…" if len(unavailable) > 6 else "")
        s.append(f"Unavailable today (last verified rates kept, not counted as 'no change'): {names}.")
        missing = sorted(set(banks_all) - set(banks_read))
        if missing:
            s.append(f"Banks with no fresh read today: {', '.join(missing)}.")

    # -- figures
    f = {  # static charts for the e-mail body only (the HTML page draws its own interactive charts)
        "changes": charts.changes(rep.changes) if len(rep.changes) else None,
        "ranking": charts.ranking(mk.ranking, mk.sber_last) if mk else None,
    }
    rep.figures = {k: v for k, v in f.items() if v}
    rep.payload = _payload(rep, cfg)
    return rep


def _d(v) -> str:
    """A date for display ('–' when missing)."""
    return "–" if v is None or (isinstance(v, float) and pd.isna(v)) or str(v).strip().lower() in ("", "nan", "none") else str(v)


def _payload(rep: Report, cfg: Settings) -> dict:
    """The interactive page's data: market grid (both products), changes, sources and the default filters."""
    from src.config import settings as S
    from src.domain.buckets import amount_buckets, bucket_for

    market = analysis.payload(rep.snap.data_rates)
    trend = analysis.history(rep.snap.history) if market else []
    reps = [b.rep for b in amount_buckets()]
    slab = reps.index(bucket_for(amount_buckets(), cfg.headline_amount).rep)
    tenor = min(range(len(S.MARKET_TENORS)), key=lambda j: abs(S.MARKET_TENORS[j] - cfg.headline_tenor))
    ch = rep.changes if rep.changes is not None else pd.DataFrame()
    rows = [
        dict(bank=c.bank, product=c.product, slab=c.amt_label, std=c.std_slabs, tenor=c.tenor_label, old=analysis._r(c.old_rate), new=analysis._r(c.new_rate),
             bps=analysis._r(c.change_bps, 1), kind=c.kind, large=bool(c.large), eff=f"{_d(c.old_effective)} → {_d(c.new_effective)}")
        for c in ch.itertuples()
    ]  # fmt: skip
    sources = [
        dict(bank=c.bank, product=c.product, state=c.state, label=c.label, rows=c.rows, eff=c.effective, last=_when(c.last_success), msg=c.message, url=c.url)
        for c in rep.snap.checks
    ]  # fmt: skip
    return dict(
        market=market, trend=trend, changes=rows, change_summary=rep.change_summary, sources=sources, large=cfg.large_move_bps,
        baseline=_when(rep.snap.baseline_created) if rep.snap.baseline else "", defaults=dict(slab=slab, tenor=tenor, product=cfg.policy),
        status=rep.status, has_baseline=rep.snap.baseline is not None,
    )  # fmt: skip


def _env() -> Environment:
    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html", "j2"]), trim_blocks=True, lstrip_blocks=True)
    env.filters["pct"] = _pct
    env.filters["bps"] = lambda v: "–" if not _has(v) else f"{float(v):+.0f}"
    env.filters["num"] = lambda v, fmt="{:g}": "–" if not _has(v) else fmt.format(float(v))
    env.filters["when"] = _when
    env.globals["nice_day"] = _nice_day
    return env


def render_html(rep: Report) -> str:
    """The full, self-contained report (inline CSS and SVG charts - opens in any browser, no internet needed)."""
    data = json.dumps(rep.payload, ensure_ascii=False, separators=(",", ":")).replace("</", r"<\/")  # safe inside <script>
    return _env().get_template("report.html.j2").render(r=rep, data=data)


def render_email(rep: Report, cid: dict[str, str]) -> str:
    """The e-mail body: summary, changes and two charts (referenced by content id)."""
    return _env().get_template("email.html.j2").render(r=rep, cid=cid)

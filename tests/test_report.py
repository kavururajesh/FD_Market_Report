"""Market report: change detection, no-change vs unavailable, Sberbank freshness, repeat-run safety and e-mail rules.
Runs are written straight into a temporary database, so no bank website or network is needed."""

import smtplib
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta

import pandas as pd
import pytest
from src.config import settings as S
from src.domain.schema import COLUMNS

from fd_report import changes, report, runner, snapshot
from fd_report.mailer import Mailer, build_message
from fd_report.settings import EmailSettings, Settings


@dataclass
class Src:  # the fields of a source the report uses
    id: str
    bank: str
    product: str
    url: str = "https://example.invalid/rates"
    enabled: bool = True


SOURCES = [Src("sber_corporate", "Sberbank", "corporate"), Src("axis_callable", "Axis", "callable"), Src("icici_callable", "ICICI", "callable")]
SERIES = {"sber_corporate": S.SBER, "axis_callable": "Axis callable", "icici_callable": "ICICI callable"}
SLABS = [(0, 5, "Up to ₹5 Cr"), (5, 25, "₹5 Cr to ₹25 Cr"), (25, 1e9, "Above ₹25 Cr")]
TENORS = [(7, 90, "7-89 days"), (90, 366, "90 days - 1 year"), (366, 3651, "1-10 years")]
BASE = {"sber_corporate": 7.0, "axis_callable": 6.5, "icici_callable": 6.25}


def rates(overrides=None, stale=(), effective="2026-12-01"):
    rows = []
    for sid, base in BASE.items():
        src = next(s for s in SOURCES if s.id == sid)
        for i, (lo, hi, al) in enumerate(SLABS):
            for j, (dlo, dhi, tl) in enumerate(TENORS):
                r = (overrides or {}).get((sid, i, j), base + 0.25 * i + 0.1 * j)
                rows.append(dict(source_id=sid, bank=src.bank, product=src.product, series=SERIES[sid], status="stale" if sid in stale else "current",
                                 effective="2026-10-21" if sid in stale else effective, amt_label=al, tenor_label=tl,
                                 amt_lo=lo, amt_hi=hi, d_lo=dlo, d_hi=dhi, rate=r))  # fmt: skip
    return pd.DataFrame(rows)[COLUMNS]


def save(store, run_id, status, df, created, failed=(), cached=(), errors=()):
    res = [dict(source_id=s.id, ok=s.id not in failed, method="failed" if s.id in failed else "scraper_cache" if s.id in cached else "scraper",
                detail={"errors": ["site not reachable"] if s.id in failed else [], "warnings": ["using the last good read from 2026-11-30"] if s.id in cached else []})
           for s in SOURCES]  # fmt: skip
    store.save_run(run_id, status, "live", df, res, qa={"carried": list(failed), "errors": list(errors)})
    with closing(store._conn()) as con, con:
        con.execute("UPDATE runs SET created=? WHERE run_id=?", (created, run_id))


def iso(days_ago=0, hour=7):
    return (datetime.now() - timedelta(days=days_ago)).replace(hour=hour, minute=30, second=0).isoformat(timespec="seconds")


TODAY = datetime.now().strftime("%Y-%m-%d")


def cfg(tmp_path, **email):
    return Settings(output_dir=tmp_path / "reports", refresh_first=False, email=EmailSettings(**email))


def test_exact_change_is_reported_with_old_new_and_bps(store, tmp_path):
    save(store, "r1", "published", rates(), iso(1))
    save(store, "r2", "pending_review", rates({("axis_callable", 1, 2): 7.35}, effective="2026-12-02"), iso(0))
    snap = snapshot.load(store, sources=SOURCES)
    assert snap.run_id == "r2" and snap.baseline_id == "r1" and snap.data_id == "r2"
    rep = report.build(snap, cfg(tmp_path), TODAY)
    ch = rep.changes[rep.changes.kind == "changed"]
    assert len(ch) == 1
    c = ch.iloc[0]
    old = 6.5 + 0.25 + 0.2
    assert (c.bank, c.amt_label, c.tenor_label) == ("Axis", "₹5 Cr to ₹25 Cr", "1-10 years")
    assert c.old_rate == pytest.approx(old) and c.new_rate == 7.35 and c.change_bps == pytest.approx(round((7.35 - old) * 100, 1))
    assert "₹5–10 Cr" in c.std_slabs and "₹20–25 Cr" in c.std_slabs and "₹25–30 Cr" not in c.std_slabs  # the standard slabs it touches
    assert {s.source_id for s in rep.outcomes["changed"]} == {"axis_callable"}
    assert {s.source_id for s in rep.outcomes["effective_only"]} == {"sber_corporate", "icici_callable"}  # new date, same rates
    assert rep.status == "pending_review" and "approve r2" in rep.status_text
    html = report.render_html(rep)
    assert "What changed since the previous check" in html
    row = next(r for r in rep.payload["changes"] if r["kind"] == "changed")
    assert row["new"] == 7.35 and row["bank"] == "Axis" and row["bps"] == c.change_bps


def test_no_change_is_a_clear_result(store, tmp_path):
    save(store, "r1", "published", rates(), iso(1))
    save(store, "r2", "published", rates(), iso(0))
    rep = report.build(snapshot.load(store, sources=SOURCES), cfg(tmp_path), TODAY)
    assert rep.changes.empty and len(rep.outcomes["no_change"]) == 3
    assert any("No rate changes detected" in s for s in rep.summary)
    assert rep.payload["changes"] == [] and rep.payload["has_baseline"] and "no rate changes" in rep.subject


def test_failed_or_cached_source_is_unavailable_not_unchanged(store, tmp_path):
    save(store, "r1", "published", rates(), iso(1))
    save(store, "r2", "published", rates(stale=("sber_corporate",)), iso(0), failed=("sber_corporate",), cached=("icici_callable",))
    rep = report.build(snapshot.load(store, sources=SOURCES), cfg(tmp_path), TODAY)
    states = {c.source_id: c.state for c in rep.snap.checks}
    assert states == {"sber_corporate": "failed", "axis_callable": "read", "icici_callable": "cached"}
    assert {c.source_id for c in rep.outcomes["unavailable"]} == {"sber_corporate", "icici_callable"}
    assert [s.source_id for s in rep.outcomes["no_change"]] == ["axis_callable"]  # only what was actually read
    assert rep.snap.checks[1].last_success.startswith(TODAY)


def test_stale_sberbank_rate_is_never_ranked_as_current(store, tmp_path):
    save(store, "r1", "published", rates(stale=("sber_corporate",)), iso(0), failed=("sber_corporate",))
    rep = report.build(snapshot.load(store, sources=SOURCES), cfg(tmp_path), TODAY)
    mk = rep.market
    assert not mk.sber_available and "Sberbank" not in set(mk.ranking.bank)
    assert mk.sber_last and mk.sber_last["effective"] == "2026-10-21"  # shown for reference, with its date
    assert rep.payload["market"]["sber_available"] is False and rep.payload["market"]["sber_last"]  # page shows "not read", dated
    assert any("never shown as current" in s for s in rep.summary)


def test_sberbank_position_when_read(store, tmp_path):
    save(store, "r1", "published", rates(), iso(0))
    mk = report.build(snapshot.load(store, sources=SOURCES), cfg(tmp_path), TODAY).market
    assert mk.sber_available and mk.headline["rank"] == 1
    assert list(mk.ranking.bank)[0] == "Sberbank"


def test_no_check_today_is_flagged(store, tmp_path):
    save(store, "r1", "published", rates(), iso(2))
    rep = report.build(snapshot.load(store, sources=SOURCES), cfg(tmp_path), TODAY)
    assert rep.status == "not_today" and rep.tone == "bad" and rep.changes.empty


def test_first_read_is_not_a_change():
    ch, summ = changes.detect(rates(), None, ["axis_callable"])
    assert ch.empty and [s.outcome for s in summ] == ["first_read"]


def test_removed_cell_is_reported():
    cur = rates()
    cur = cur[~((cur.source_id == "axis_callable") & (cur.amt_lo == 25) & (cur.d_lo == 7))]
    ch, summ = changes.detect(cur, rates(), ["axis_callable"])
    assert list(ch.kind) == ["removed"] and summ[0].outcome == "changed" and summ[0].n_removed == 1


def test_repeat_run_reuses_the_report_and_draft(store, tmp_path):
    save(store, "r1", "published", rates(), iso(1))
    save(store, "r2", "published", rates({("icici_callable", 0, 0): 6.0}), iso(0))
    c = cfg(tmp_path)
    a = runner.generate(c, refresh=False, store=store, sources=SOURCES, open_report=False)
    b = runner.generate(c, refresh=False, store=store, sources=SOURCES, open_report=False)
    assert a["changes"] == 1 and b.get("reused") and a["report"] == b["report"]
    assert len(list((tmp_path / "reports").rglob("FD_Market_Report_*.html"))) == 1
    assert len(list((tmp_path / "reports" / "outbox").glob("*.eml"))) == 1
    assert (tmp_path / "reports" / "latest.html").exists() and list((tmp_path / "reports" / "snapshots").glob("r2_*.csv.gz"))
    eml = (tmp_path / "reports" / "outbox" / f"{TODAY}_r2.eml").read_bytes()
    assert b"X-Unsent: 1" in eml and b"FD_Market_Report_" in eml  # opens as an editable draft, full report attached


def test_lock_stops_a_second_run(tmp_path):
    out = tmp_path / "reports"
    with runner.lock(out), pytest.raises(RuntimeError, match="in progress"), runner.lock(out):
        pass


class FakeSMTP:
    sent, fail = [], 0

    def __init__(self, host, port, timeout=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, context=None):
        assert context is not None and context.check_hostname  # certificate verification stays on

    def login(self, user, pw):
        pass

    def send_message(self, msg):
        if FakeSMTP.fail:
            FakeSMTP.fail -= 1
            raise smtplib.SMTPServerDisconnected("down")
        FakeSMTP.sent.append(msg["Subject"])


APPROVED = dict(
    mode="smtp", approved_by="Business owner", sender="fd@example.invalid", to=["rm@example.invalid"], smtp_host="smtp.example.invalid", retry_wait_seconds=0
)


def _rep(store, tmp_path):
    save(store, "r1", "published", rates(), iso(0))
    return report.build(snapshot.load(store, sources=SOURCES), cfg(tmp_path), TODAY)


def test_email_is_not_sent_without_approval(store, tmp_path, monkeypatch):
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent = []
    rep = _rep(store, tmp_path)
    m = Mailer(EmailSettings(**dict(APPROVED, approved_by="")), tmp_path)
    assert m.send(build_message(rep, m.cfg, None), "k").startswith("skipped") and FakeSMTP.sent == []
    assert Mailer(EmailSettings(), tmp_path).send(build_message(rep, EmailSettings(), None), "k").startswith("skipped")  # default = draft only


def test_email_is_sent_once_and_retried_on_failure(store, tmp_path, monkeypatch):
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent, FakeSMTP.fail = [], 1
    rep = _rep(store, tmp_path)
    m = Mailer(EmailSettings(**APPROVED), tmp_path)
    assert m.send(build_message(rep, m.cfg, None), "day1") == "sent" and len(FakeSMTP.sent) == 1  # first attempt failed, second sent
    assert m.send(build_message(rep, m.cfg, None), "day1") == "skipped: already sent" and len(FakeSMTP.sent) == 1
    log = (tmp_path / "delivery_log.jsonl").read_text(encoding="utf-8")
    assert '"status": "failed"' in log and '"status": "sent"' in log


def test_email_body_has_charts_inline(store, tmp_path):
    save(store, "r1", "published", rates(), iso(1))
    save(store, "r2", "published", rates({("axis_callable", 0, 1): 5.0}), iso(0))
    rep = report.build(snapshot.load(store, sources=SOURCES), cfg(tmp_path), TODAY)
    msg = build_message(rep, EmailSettings(to=["a@example.invalid"]), None)
    kinds = [p.get_content_type() for p in msg.walk()]
    assert "text/plain" in kinds and "text/html" in kinds and kinds.count("image/png") == 2
    assert "cid:" in msg.get_body(("html",)).get_content()


SBER_ERR = ["Sberbank corporate: could not be read - shared workbook values shown instead, marked stale"]


def test_blocked_only_by_sberbank_is_still_analysed_and_compared(store, tmp_path):
    """Office-network outage of Sberbank's page: every other bank is validated, so the report still shows the market and the changes."""
    save(store, "r1", "blocked", rates(stale=("sber_corporate",)), iso(1), failed=("sber_corporate",), errors=SBER_ERR)
    save(store, "r2", "blocked", rates({("axis_callable", 0, 0): 5.0}, stale=("sber_corporate",)), iso(0), failed=("sber_corporate",), errors=SBER_ERR)
    snap = snapshot.load(store, sources=SOURCES)
    assert snap.data_basis == "sber_only" and snap.data_id == "r2" and snap.baseline_id == "r1"
    rep = report.build(snap, cfg(tmp_path), TODAY)
    assert rep.status == "sber_only" and rep.tone == "warn"
    assert list(rep.changes[rep.changes.kind == "changed"].bank) == ["Axis"]
    assert not rep.market.sber_available and rep.market_kpis[0][1] == "Not read"  # Sberbank never ranked on an older rate


def test_other_blocked_check_falls_back_to_the_latest_usable_one(store, tmp_path):
    save(store, "r1", "published", rates(), iso(1))
    save(store, "r2", "blocked", rates(), iso(0), errors=["only 3 rates found (expected at least 200)"])
    snap = snapshot.load(store, sources=SOURCES)
    assert snap.run_id == "r2" and snap.data_id == "r1"
    rep = report.build(snap, cfg(tmp_path), TODAY)
    assert rep.status == "blocked" and rep.changes.empty and "latest usable check: r1" in rep.data_note
    assert rep.market is not None  # the market picture still comes from the last usable check


def test_changes_are_against_the_previous_day_not_an_earlier_run_today(store, tmp_path):
    save(store, "r0", "published", rates(), iso(1))
    save(store, "r1", "published", rates({("icici_callable", 1, 1): 9.0}), iso(0, hour=7))
    save(store, "r2", "pending_review", rates({("icici_callable", 1, 1): 9.0}), iso(0, hour=9))
    snap = snapshot.load(store, sources=SOURCES)
    assert snap.data_id == "r2" and snap.baseline_id == "r0"  # the morning run today is not the comparison point
    rep = report.build(snap, cfg(tmp_path), TODAY)
    assert int((rep.changes.kind == "changed").sum()) == 1


def test_report_has_the_dashboards_analysis(store, tmp_path):
    save(store, "r1", "published", rates(), iso(0))
    rep = report.build(snapshot.load(store, sources=SOURCES), cfg(tmp_path), TODAY)
    assert [k[0] for k in rep.market_kpis] == ["Sberbank rate", "Rank", "Gap to market median", "Increase needed to be #1", "Position"]
    assert "ranking" in rep.figures  # static chart for the e-mail
    html = report.render_html(rep)
    for part in ("At a glance", "Banks compared", "Across periods", "Where Sberbank stands", "What changed", "Data status", 'id="fSlab"', 'id="fTenor"'):
        assert part in html


def test_page_data_matches_the_dashboard_engine_for_both_products(store, tmp_path):
    import json

    save(store, "r1", "published", rates(), iso(0))
    rep = report.build(snapshot.load(store, sources=SOURCES), cfg(tmp_path), TODAY)
    html = report.render_html(rep)
    data = json.loads(html.split('<script type="application/json" id="data">')[1].split("</script>")[0])
    m = data["market"]
    assert len(m["slabs"]) == 12 and set(m["products"]) == {"callable", "noncallable"} and m["sber_available"]
    i, j = data["defaults"]["slab"], data["defaults"]["tenor"]
    cell = m["products"]["callable"]["scen"][i][j]
    assert cell["sb"] == rep.market.headline["sb_rate"] and cell["rank"] == rep.market.headline["rank"]  # same numbers as the dashboard engine


def test_trend_has_one_check_per_day_ending_today(store, tmp_path):
    save(store, "r0", "published", rates(), iso(2))
    save(store, "r1", "published", rates(), iso(1, hour=7))
    save(store, "r1b", "published", rates({("sber_corporate", 2, 1): 7.9}), iso(1, hour=9))  # the later check of that day counts
    save(store, "r2", "published", rates(), iso(0))
    snap = snapshot.load(store, sources=SOURCES)
    assert [c[:10] for c, _ in snap.history] == sorted({c[:10] for c in (iso(2), iso(1), iso(0))})
    rep = report.build(snap, cfg(tmp_path), TODAY)
    trend = rep.payload["trend"]
    assert len(trend) == 3 and set(trend[0]["products"]) == {"callable", "noncallable"}
    assert trend[1]["products"]["callable"]["sb"][7][5] == 7.9  # 1 day ago, ₹25–30 Cr, 180 days: the later check's rate (90 days sits on two test ranges)

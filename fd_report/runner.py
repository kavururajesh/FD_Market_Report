"""One report run: get new data (the MVP's own Live refresh) -> archive the check -> HTML report -> e-mail draft (and approved
sending) -> open the report.

Safe to repeat: a lock stops two runs at once; one report per (day, check) - a second call reuses it unless forced; an e-mail
is sent at most once per report.
"""

import json
import logging
import os
import subprocess
import sys
import time
import webbrowser
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from fd_report import report as R
from fd_report import snapshot
from fd_report.mailer import Mailer, build_message
from fd_report.settings import Settings

log = logging.getLogger("fd_report")
LOCK_MAX_AGE_S = 3 * 3600  # a lock older than this is left over from a crashed run


@contextmanager
def lock(out_dir: Path):
    path = out_dir / ".lock"
    out_dir.mkdir(parents=True, exist_ok=True)
    if path.exists() and time.time() - path.stat().st_mtime < LOCK_MAX_AGE_S:
        raise RuntimeError(f"another report run is in progress (lock {path}); try again later")
    path.write_text(f"{os.getpid()} {datetime.now().isoformat(timespec='seconds')}", encoding="utf-8")
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def run_refresh(cfg: Settings, sleep=time.sleep) -> int:
    """The MVP's Live refresh in its own process. 0 = validated (published or waiting for approval), 2 = blocked, other = crash.
    A blocked check is not retried (the same network gives the same result); a crash or timeout is retried."""
    code = -1
    for attempt in range(1, cfg.refresh_retries + 2):
        log.info("getting new data from the bank websites (attempt %d) - this takes a few minutes", attempt)
        try:
            p = subprocess.run(
                [sys.executable, "-m", "src.main", "refresh"],
                cwd=str(cfg.mvp_path),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=cfg.refresh_timeout_min * 60,
            )
            code = p.returncode
            log.info("refresh finished (exit %s)\n%s", code, "\n".join((p.stdout or "").strip().splitlines()[-8:]))
        except subprocess.TimeoutExpired:
            code = -1
            log.error("refresh timed out after %s minutes", cfg.refresh_timeout_min)
        if code in (0, 2) or attempt > cfg.refresh_retries:
            break
        log.warning("refresh ended with %s - retrying in %s min", code, cfg.refresh_retry_wait_min)
        sleep(cfg.refresh_retry_wait_min * 60)
    return code


def _state(out_dir: Path) -> dict:
    f = out_dir / "state.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def _save_state(out_dir: Path, state: dict):
    (out_dir / "state.json").write_text(json.dumps(state, indent=1), encoding="utf-8")


def archive(snap: snapshot.Snapshot, out_dir: Path):
    """Keeps a compact copy of every checked run (the MVP keeps a limited history), for trends and audit."""
    if snap.run_rates is None or snap.run_id is None:
        return
    f = out_dir / "snapshots" / f"{snap.run_id}_{snap.run['status']}.csv.gz"
    if not f.exists():
        f.parent.mkdir(parents=True, exist_ok=True)
        snap.run_rates.to_csv(f, index=False, compression="gzip")


def generate(
    cfg: Settings,
    refresh: bool | None = None,
    send: bool = False,
    force: bool = False,
    run_id: str | None = None,
    store=None,
    day: str | None = None,
    sources=None,
    open_report: bool | None = None,
) -> dict:
    """One report run. Returns what was done (paths, status, e-mail outcome)."""
    out = cfg.output_dir
    with lock(out):
        refresh_code = None
        if refresh if refresh is not None else cfg.refresh_first:
            refresh_code = run_refresh(cfg)
        snap = snapshot.load(store, run_id, sources, cfg.compare_with)
        day = day or datetime.now().strftime("%Y-%m-%d")
        key = f"{day}_{snap.run_id or 'no-run'}"
        state = _state(out)
        done = state.get(key)
        if done and not force and Path(done["report"]).exists():
            log.info("today's report for this check already exists: %s", done["report"])
            result = dict(done, reused=True)
        else:
            archive(snap, out)
            rep = R.build(snap, cfg, day)
            folder = out / day[:4] / day[5:7]
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"FD_Market_Report_{day}_{datetime.now():%H%M}.html"
            html = R.render_html(rep)
            path.write_text(html, encoding="utf-8")
            (out / "latest.html").write_text(html, encoding="utf-8")
            draft = Mailer(cfg.email, out).draft(build_message(rep, cfg.email, path), key)
            n = 0 if rep.changes is None else int((rep.changes.kind == "changed").sum())
            result = dict(
                key=key, report=str(path), draft=str(draft), status=rep.status, run_id=snap.run_id, changes=n,
                unavailable=len(rep.outcomes.get("unavailable", [])), subject=rep.subject, generated=rep.generated_at,
            )  # fmt: skip
            state[key] = result
            _save_state(out, state)
            log.info("report written: %s (%s, %d changes)", path, rep.status, n)
        if send:
            mailer = Mailer(cfg.email, out)
            if mailer.already_sent(key):
                result["email"] = "skipped: already sent"
            else:
                rep = R.build(snap, cfg, day)
                result["email"] = mailer.send(build_message(rep, cfg.email, Path(result["report"])), key)
            log.info("e-mail: %s", result["email"])
        result["refresh_exit"] = refresh_code
    if open_report if open_report is not None else cfg.open_report:
        webbrowser.open(Path(result["report"]).resolve().as_uri())
    return result

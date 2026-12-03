"""Command line:  python -m fd_report [--no-refresh] [--send] [--force] [--no-open] [--run-id RUN] [--day YYYY-MM-DD]

With no options: get new data from the bank websites, build today's report and e-mail draft, and open the report."""

import argparse
import logging
import sys

from fd_report import runner
from fd_report.settings import load


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m fd_report", description="Corporate FD market report - one command, end to end")
    ap.add_argument("--no-refresh", action="store_true", help="do not get new data; report on the latest existing check")
    ap.add_argument("--send", action="store_true", help="also send by e-mail (only when sending is approved in report_config.yaml)")
    ap.add_argument("--force", action="store_true", help="build the report again even if today's report for this check exists")
    ap.add_argument("--no-open", action="store_true", help="do not open the report in the browser")
    ap.add_argument("--run-id", help="report on this check instead of the latest one")
    ap.add_argument("--day", help="report date YYYY-MM-DD (default today) - to re-create a past day's report")
    a = ap.parse_args(argv)

    cfg = load()
    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(message)s",
        datefmt="%H:%M:%S",
        handlers=[logging.FileHandler(cfg.output_dir / "report.log", encoding="utf-8"), logging.StreamHandler(sys.stdout)],
    )
    logging.getLogger("matplotlib").setLevel(logging.WARNING)
    try:
        res = runner.generate(
            cfg, refresh=False if a.no_refresh else None, send=a.send, force=a.force, run_id=a.run_id, day=a.day, open_report=False if a.no_open else None
        )
    except Exception as e:  # a scheduler sees a non-zero exit; the reason is in reports/report.log
        logging.getLogger("fd_report").exception("report run failed: %s", e)
        return 1
    print(
        f"\nReport      : {res['report']}\nE-mail draft: {res['draft']}\nStatus      : {res['status']} | rate changes: {res['changes']} | unavailable sources: {res['unavailable']}"
    )
    if "email" in res:
        print(f"E-mail      : {res['email']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

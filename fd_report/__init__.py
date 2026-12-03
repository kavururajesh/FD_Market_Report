"""Corporate FD Market Report - a separate project next to the MVP.

One command gets new data (the MVP's Live refresh), compares it with the previous day, and writes one complete HTML report
with the same analysis as the dashboard, plus a ready-to-send e-mail draft. It never changes the MVP's code.
Run:  run_report.bat        (settings: report_config.yaml)
"""

from fd_report.settings import attach_mvp

attach_mvp()  # makes the MVP's analytics (src.*) importable for every module of this package

# Corporate FD Market Report

A separate project next to the MVP (`..\FD_Rate_Analysis_MVP`). One command gets new data from every bank's official page,
compares it with the previous day, and writes one complete HTML report with the same analysis as the dashboard, plus a
ready-to-send e-mail draft. No MVP code is changed.

## Run it
```
run_report.bat                  get new data + report + e-mail draft, then open the report
run_report.bat --no-refresh     report on the latest data without a new refresh (seconds)
schedule_report.bat 07:30       run it every morning (the PC must be on and online)
```
Output in `reports\`: `latest.html`, the dated report in `reports\YYYY\MM\`, the e-mail draft in `reports\outbox\`
(double-click: opens in Outlook), `report.log`.

## What the report contains
One interactive page in Sberbank colours (works offline, attach it to an e-mail). A filter bar - **deposit amount, period, product,
banks to compare** - drives every view:
- **At a glance** - Sberbank's rate, rank, gap to the market median, increase (and cost) to be #1, in one sentence
- **Banks compared** - every bank's exact rate for the chosen slab and period (hover for effective date and sub-ranges)
- **Across periods** and **Sberbank by deposit size** - Sberbank vs the market median and the best other bank
- **Recent days** - Sberbank, market median and best other bank at each day's check (last 14 days)
- **Where Sberbank stands** - heatmap of the 12 slabs × periods; click a cell to select it
- **What changed since the previous check** - one row per bank, the largest moves as a chart, then every changed cell
  (filter by bank, type, large moves)
- **Data status** - every source, read today or not, with its effective date and link

## Rules
- A bank that could not be read is shown as unavailable - never as "no change".
- Sberbank is never ranked on an older rate; if its page was not read, its last verified rate is shown dated, for reference.
- Automatic e-mail stays off until `email.approved_by`, recipients and an SMTP server are set in `report_config.yaml`.

Settings: `report_config.yaml`. Tests: `python -m pytest tests`. Full documentation: the MVP's
`docs\FD_Rate_Intelligence_Technical_Guide.docx`, section 9.

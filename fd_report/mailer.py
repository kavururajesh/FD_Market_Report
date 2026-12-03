"""E-mail for the daily report.

draft (default): writes a ready-to-send .eml file - double-click opens it in Outlook as a new message, so a person reviews and
                 sends it. Nothing leaves the machine.
smtp           : sends automatically, only when email.approved_by, recipients and the SMTP server are configured.
                 TLS certificate verification is always on. Every attempt is logged; a report is never sent twice.
"""

import json
import smtplib
import ssl
import time
from datetime import datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

from fd_report.report import Report, render_email
from fd_report.settings import EmailSettings

INLINE = ("changes", "ranking")  # charts shown in the e-mail body (the rest are in the attached report)


def build_message(rep: Report, cfg: EmailSettings, report_file: Path | None) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = rep.subject
    msg["From"] = cfg.sender or "fd-intelligence@localhost"
    if cfg.to:
        msg["To"] = ", ".join(cfg.to)
    if cfg.cc:
        msg["Cc"] = ", ".join(cfg.cc)
    msg["Date"] = formatdate(localtime=True)
    msg["X-Unsent"] = "1"  # Outlook opens a .eml with this header as an editable draft
    cid = {k: make_msgid(domain="fd-report")[1:-1] for k in INLINE if k in rep.figures}
    msg.set_content(_plain(rep))
    msg.add_alternative(render_email(rep, cid), subtype="html")
    html_part = msg.get_payload()[-1]
    for name, c in cid.items():
        html_part.add_related(rep.figures[name][1], maintype="image", subtype="png", cid=f"<{c}>", filename=f"{name}.png")
    if report_file and cfg.attach_full_report:
        msg.add_attachment(report_file.read_bytes(), maintype="text", subtype="html", filename=report_file.name)
    return msg


def _plain(rep: Report) -> str:
    lines = [rep.subject, "", f"{rep.status_title}. {rep.status_text}", ""] + [f"- {s}" for s in rep.summary]
    return "\n".join(lines + ["", "The full report is attached (open it in a browser)."])


class Mailer:
    def __init__(self, cfg: EmailSettings, out_dir: Path):
        self.cfg = cfg
        self.outbox = out_dir / "outbox"
        self.log_file = out_dir / "delivery_log.jsonl"

    # -------------------------------------------------- log (one JSON line per attempt)
    def _log(self, **event):
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        with self.log_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(dict(at=datetime.now().isoformat(timespec="seconds"), **event)) + "\n")

    def _events(self) -> list[dict]:
        if not self.log_file.exists():
            return []
        return [json.loads(x) for x in self.log_file.read_text(encoding="utf-8").splitlines() if x.strip()]

    def already_sent(self, key: str) -> bool:
        return any(e.get("key") == key and e.get("status") == "sent" for e in self._events())

    # -------------------------------------------------- draft for manual sharing
    def draft(self, msg: EmailMessage, key: str) -> Path:
        self.outbox.mkdir(parents=True, exist_ok=True)
        path = self.outbox / f"{key}.eml"
        path.write_bytes(bytes(msg))
        self._log(key=key, status="drafted", file=str(path))
        return path

    # -------------------------------------------------- automatic sending (approved only)
    def send(self, msg: EmailMessage, key: str, sleep=time.sleep) -> str:
        """'sent' | 'skipped: …' | 'failed: …'. Retries on errors; a key that was sent before is never sent again."""
        problems = self.cfg.send_problems()
        if problems:
            self._log(key=key, status="not_sent", reason="; ".join(problems))
            return "skipped: " + "; ".join(problems)
        if self.already_sent(key):
            return "skipped: already sent"
        del msg["X-Unsent"]
        last = ""
        for attempt in range(1, max(1, self.cfg.retries) + 1):
            try:
                with smtplib.SMTP(self.cfg.smtp_host, self.cfg.smtp_port, timeout=60) as smtp:
                    if self.cfg.use_starttls:
                        smtp.starttls(context=ssl.create_default_context())
                    if self.cfg.smtp_user:
                        smtp.login(self.cfg.smtp_user, self.cfg.password)
                    smtp.send_message(msg)
                self._log(key=key, status="sent", attempt=attempt, to=self.cfg.to, cc=self.cfg.cc)
                return "sent"
            except (smtplib.SMTPException, OSError) as e:
                last = f"{type(e).__name__}: {str(e)[:200]}"
                self._log(key=key, status="failed", attempt=attempt, error=last)
                if attempt < self.cfg.retries:
                    sleep(self.cfg.retry_wait_seconds)
        return "failed: " + last

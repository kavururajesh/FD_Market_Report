"""Settings of the market report, read from report_config.yaml next to this folder (secrets only from the environment).

The report is a separate project: it uses the MVP (its data store, analytics engine and Live refresh) from the folder named
in `mvp_path`, and never changes the MVP's code.
"""

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

HOME = Path(__file__).resolve().parents[1]  # the FD_Market_Report folder
CONFIG_FILE = HOME / "report_config.yaml"


@dataclass
class EmailSettings:
    mode: str = "draft"
    approved_by: str = ""
    sender: str = ""
    to: list[str] = field(default_factory=list)
    cc: list[str] = field(default_factory=list)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    use_starttls: bool = True
    retries: int = 3
    retry_wait_seconds: int = 60
    attach_full_report: bool = True

    @property
    def password(self) -> str:
        return os.environ.get("REPORT_SMTP_PASSWORD", "")

    def send_problems(self) -> list[str]:
        """Why automatic sending is not allowed yet (empty list = allowed)."""
        out = []
        if self.mode != "smtp":
            out.append("email.mode is 'draft' (manual sharing)")
        if not self.approved_by.strip():
            out.append("email.approved_by is empty - automatic sending needs a named business approval")
        if not self.to:
            out.append("no recipients in email.to")
        if not self.sender or not self.smtp_host:
            out.append("email.sender and email.smtp_host must be set")
        return out


@dataclass
class Settings:
    mvp_path: Path = HOME.parent / "FD_Rate_Analysis_MVP"
    refresh_first: bool = True
    refresh_retries: int = 1
    refresh_retry_wait_min: float = 2
    refresh_timeout_min: float = 45
    output_dir: Path = HOME / "reports"
    open_report: bool = True
    headline_amount: float = 10
    headline_tenor: int = 365
    policy: str = "callable"
    large_move_bps: float = 50
    compare_with: str = "validated"  # validated = previous day's validated check; approved = last published run only
    email: EmailSettings = field(default_factory=EmailSettings)


def _path(p, default: Path) -> Path:
    q = Path(p) if p else default
    return q if q.is_absolute() else (HOME / q).resolve()


def load(path: Path | None = None) -> Settings:
    raw = yaml.safe_load(Path(path or CONFIG_FILE).read_text(encoding="utf-8")) or {}
    ref, rep, em = (raw.get(k) or {} for k in ("refresh", "report", "email"))
    return Settings(
        mvp_path=_path(raw.get("mvp_path"), Settings.mvp_path),
        refresh_first=bool(ref.get("run_before_report", True)),
        refresh_retries=int(ref.get("retries", 1)),
        refresh_retry_wait_min=float(ref.get("retry_wait_minutes", 2)),
        refresh_timeout_min=float(ref.get("timeout_minutes", 45)),
        output_dir=_path(rep.get("output_dir"), HOME / "reports"),
        open_report=bool(rep.get("open_when_done", True)),
        headline_amount=float(rep.get("headline_amount_cr", 10)),
        headline_tenor=int(rep.get("headline_tenor_days", 365)),
        policy=str(rep.get("policy", "callable")),
        large_move_bps=float(rep.get("large_move_bps", 50)),
        compare_with=str(rep.get("compare_with", "validated")),
        email=EmailSettings(**{k: v for k, v in em.items() if k in EmailSettings.__dataclass_fields__}),
    )


def attach_mvp(cfg: Settings | None = None) -> Path:
    """Makes the MVP's code importable (src.*). Fails clearly when mvp_path is wrong."""
    root = (cfg or load()).mvp_path
    if not (root / "src" / "main.py").exists():
        raise SystemExit(f"MVP not found at {root} - set mvp_path in {CONFIG_FILE}")
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    return root

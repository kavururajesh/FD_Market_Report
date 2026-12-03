"""Static charts for the report (matplotlib). Each chart is returned as inline SVG (sharp in the HTML report) and PNG
(for the e-mail body, where most mail clients do not show SVG). Numbers come straight from the analysis - nothing is computed here."""

import io

import matplotlib

matplotlib.use("Agg")  # no screen needed (scheduled runs)
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

GREEN, DARK, MINT, AMBER, RED, GREY, GRID = "#21A038", "#0E2F22", "#7ED39A", "#F2A93B", "#C8463D", "#8A978F", "#E3ECE6"
plt.rcParams.update(
    {
        "font.family": ["Segoe UI", "DejaVu Sans"],  # Windows font first; DejaVu Sans as fallback (both have the ₹ sign)
        "font.size": 9,
        "axes.edgecolor": GRID,
        "axes.labelcolor": "#3D4A43",
        "xtick.color": "#3D4A43",
        "ytick.color": "#3D4A43",
        "axes.spines.top": False,
        "axes.spines.right": False,
        "svg.fonttype": "none",  # text stays text in the SVG
    }
)


def _out(fig) -> tuple[str, bytes]:
    svg, png = io.StringIO(), io.BytesIO()
    fig.savefig(svg, format="svg", bbox_inches="tight")
    fig.savefig(png, format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)
    text = svg.getvalue()
    return text[text.find("<svg") :], png.getvalue()


def changes(df: pd.DataFrame, top: int = 12):
    """Horizontal bars: change in bps per changed rate cell (largest first)."""
    d = df[df.kind == "changed"].head(top)
    if d.empty:
        return None
    labels = [f"{b} · {a} · {t}" for b, a, t in zip(d.bank, d.amt_label, d.tenor_label, strict=True)]  # the bank's own slab: short and exact
    fig, ax = plt.subplots(figsize=(7.4, 0.36 * len(d) + 0.8))
    vals = d.change_bps.to_numpy(float)
    ax.barh(range(len(d)), vals, color=[GREEN if v > 0 else RED for v in vals], height=0.6)
    ax.set_yticks(range(len(d)), labels)
    ax.invert_yaxis()
    ax.axvline(0, color=DARK, lw=0.8)
    ax.grid(axis="x", color=GRID, lw=0.6)
    ax.set_xlabel("Change (basis points)")
    for i, v in enumerate(vals):
        ax.text(v, i, f" {v:+g} ", va="center", ha="left" if v > 0 else "right", fontsize=8.5, color=DARK)
    return _out(fig)


def ranking(rank: pd.DataFrame, sber_last: dict | None, sber_name: str = "Sberbank"):
    """Bars: every bank's rate at the headline amount and tenor; Sberbank highlighted. A not-confirmed Sberbank rate is drawn hatched."""
    if rank is None or rank.empty:
        return None
    d = rank[["bank", "rate"]].copy()
    hatch = []
    if sber_last:
        d = pd.concat([d, pd.DataFrame([{"bank": f"{sber_name} (last verified {sber_last['effective']})", "rate": sber_last["rate"]}])])
    d = d.sort_values("rate", ascending=True).reset_index(drop=True)
    colors = []
    for b in d.bank:
        stale = b.startswith(f"{sber_name} (last")
        hatch.append("////" if stale else "")
        colors.append("white" if stale else GREEN if b == sber_name else MINT)
    fig, ax = plt.subplots(figsize=(7.4, 0.3 * len(d) + 0.7))
    bars = ax.barh(range(len(d)), d.rate, color=colors, edgecolor=[GREY if h else c for h, c in zip(hatch, colors, strict=True)], height=0.62)
    for bar, h in zip(bars, hatch, strict=True):
        bar.set_hatch(h)
    ax.set_yticks(range(len(d)), d.bank)
    lo = max(0.0, float(d.rate.min()) - 1)
    ax.set_xlim(lo, float(d.rate.max()) + 0.6)
    ax.grid(axis="x", color=GRID, lw=0.6)
    ax.set_xlabel("Interest rate (% p.a.)")
    for i, v in enumerate(d.rate):
        ax.text(v, i, f" {v:.2f}%", va="center", fontsize=8.5, color=DARK)
    return _out(fig)

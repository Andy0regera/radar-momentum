"""Gráficos de velas para Telegram (entrada, stop, objetivos, VWAP). Devuelve PNG en bytes."""
import io
from datetime import datetime

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import Rectangle  # noqa: E402

BG, FG, GRID = "#0f1115", "#c9d1d9", "#22262e"
UP, DOWN = "#26a69a", "#ef5350"


def _vwap_series(bars, tz):
    out, pv, vol, day = [], 0.0, 0.0, None
    for b in bars:
        d = datetime.fromtimestamp(b["t"], tz).date()
        if d != day:
            pv = vol = 0.0
            day = d
        pv += (b["h"] + b["l"] + b["c"]) / 3 * b["v"]
        vol += b["v"]
        out.append(pv / vol if vol else None)
    return out


def render(bars, tz, title, levels=(), show_vwap=True, n=72):
    """levels: lista de (precio, etiqueta, color). Devuelve bytes PNG o None."""
    if not bars or len(bars) < 5:
        return None
    vw_all = _vwap_series(bars, tz) if show_vwap else None
    bars = bars[-n:]
    vw = vw_all[-n:] if vw_all else None
    fig, ax = plt.subplots(figsize=(8, 4.6), dpi=110)
    fig.patch.set_facecolor(BG)
    ax.set_facecolor(BG)
    w = 0.6
    for i, b in enumerate(bars):
        col = UP if b["c"] >= b["o"] else DOWN
        ax.vlines(i, b["l"], b["h"], color=col, linewidth=1)
        lo, hi = sorted((b["o"], b["c"]))
        ax.add_patch(Rectangle((i - w / 2, lo), w, max(hi - lo, (b["h"] - b["l"]) * 0.02 or 1e-12),
                               color=col))
    if vw and any(v is not None for v in vw):
        ax.plot(range(len(bars)), vw, color="#f2c94c", linewidth=1.2, label="VWAP")
    lows = [b["l"] for b in bars]
    highs = [b["h"] for b in bars]
    ymin, ymax = min(lows), max(highs)
    for price, label, color in levels:
        if price is None:
            continue
        ax.axhline(price, color=color, linewidth=1.1, linestyle="--", alpha=0.9)
        ax.text(len(bars) + 0.5, price, f"{label} {fmt(price)}", color=color, va="center", fontsize=8,
                bbox=dict(facecolor=BG, edgecolor=color, boxstyle="round,pad=0.25", linewidth=0.6))
        ymin, ymax = min(ymin, price), max(ymax, price)
    pad = (ymax - ymin) * 0.06 or ymax * 0.01
    ax.set_ylim(ymin - pad, ymax + pad)
    ax.set_xlim(-1, len(bars) + 12)
    step = max(1, len(bars) // 6)
    ticks = list(range(0, len(bars), step))
    ax.set_xticks(ticks)
    ax.set_xticklabels([datetime.fromtimestamp(bars[i]["t"], tz).strftime("%H:%M") for i in ticks])
    ax.tick_params(colors=FG, labelsize=8)
    for s in ax.spines.values():
        s.set_color(GRID)
    ax.grid(color=GRID, linewidth=0.5)
    ax.set_title(title, color=FG, fontsize=11, loc="left")
    if vw:
        ax.legend(loc="upper left", fontsize=8, facecolor=BG, edgecolor=GRID, labelcolor=FG)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", facecolor=BG)
    plt.close(fig)
    return buf.getvalue()


def fmt(p):
    if p >= 100:
        return f"{p:,.2f}"
    if p >= 1:
        return f"{p:.2f}"
    if p >= 0.01:
        return f"{p:.4f}"
    return f"{p:.8f}".rstrip("0")

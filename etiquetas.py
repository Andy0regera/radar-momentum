"""Etiquetas de medición (31-dic): solo se guardan en el diario de señales para comparar resultados en /stats.

NO cambian alertas, filtros ni veredictos. Si una fuente falla, la etiqueta queda vacía y el radar sigue igual.

- noticia   : cuántos titulares de las últimas 48 h encontró Google News para la señal (y la causa que dio Claude).
- balances  : acciones, si hay resultados trimestrales ayer, hoy o mañana (yfinance).
- short     : acciones, % del float vendido en corto y días para cubrir (yfinance, dato quincenal de la bolsa).
- funding   : crypto, funding por hora y open interest del perpetuo en Hyperliquid (gratis, sin clave).
"""
import logging
import time
from datetime import datetime, timedelta

import requests

log = logging.getLogger("radar.etiquetas")

HL_INFO = "https://api.hyperliquid.xyz/info"
STOCK_TTL = 6 * 3600     # balances y short interest cambian poco: una consulta por ticker cada 6 h
HL_TTL = 600             # funding de todo Hyperliquid: una consulta cada 10 min
_cache = {}              # solo en memoria (no engorda el estado guardado)

# Umbrales para agrupar en /stats (solo medición)
SHORT_ALTO = 15.0             # % del float vendido en corto
FUNDING_ALTO = 0.0000250      # por hora = 2x el funding base de Hyperliquid (0,00125 %/h)


def _cached(key, ttl, fn):
    hit = _cache.get(key)
    now = time.time()
    if hit and now - hit[0] < ttl:
        return hit[1]
    try:
        val = fn()
    except Exception as e:
        log.info("etiqueta %s no disponible (%s)", key, type(e).__name__)
        val = None
    _cache[key] = (now, val)
    return val


def _yf_stock(sym, tz):
    import yfinance as yf
    t = yf.Ticker(sym)
    out = {}
    info = {}
    try:
        info = t.info or {}
    except Exception:
        info = {}
    spf = info.get("shortPercentOfFloat")
    if isinstance(spf, (int, float)):
        out["short_pct"] = round(spf * 100 if spf <= 1.5 else spf, 1)
    sr = info.get("shortRatio")
    if isinstance(sr, (int, float)):
        out["dias_cubrir"] = round(sr, 1)
    days = set()
    for k in ("earningsTimestamp", "earningsTimestampStart", "earningsTimestampEnd"):
        v = info.get(k)
        if isinstance(v, (int, float)) and v > 0:
            days.add(datetime.fromtimestamp(v, tz).date())
    try:
        cal = t.calendar
        eds = cal.get("Earnings Date") if isinstance(cal, dict) else None
        for d in eds or []:
            days.add(d.date() if hasattr(d, "date") and callable(d.date) else d)
    except Exception:
        pass
    out["_balances"] = sorted(days)
    return out


def _hl_ctx():
    r = requests.post(HL_INFO, json={"type": "metaAndAssetCtxs"}, timeout=15,
                      headers={"User-Agent": "Mozilla/5.0 (radar-momentum/0.2)"})
    r.raise_for_status()
    meta, ctxs = r.json()
    out = {}
    for u, c in zip(meta.get("universe", []), ctxs):
        try:
            px = float(c.get("markPx") or 0)
            out[str(u["name"])] = {"funding": float(c["funding"]), "oi_usd": round(float(c["openInterest"]) * px)}
        except (KeyError, TypeError, ValueError):
            continue
    return out


def balance_tag(days, today):
    """'hoy', 'ayer', 'mañana' o 'no' (None si no hay ninguna fecha conocida)."""
    if not days:
        return None
    rel = {today: "hoy", today - timedelta(days=1): "ayer", today + timedelta(days=1): "mañana"}
    for d in days:
        if d in rel:
            return rel[d]
    return "no"


def tags(w, tz, now=None, news=None):
    """Devuelve el dict de etiquetas para una señal. Nunca lanza errores."""
    now = now or time.time()
    e = {}
    try:
        if news is not None:
            e["titulares"] = len(news)
        if w.get("causa"):
            e["causa"] = w["causa"]
        if w["market"] == "stock":
            d = _cached(("stock", w["sym"]), STOCK_TTL, lambda: _yf_stock(w["sym"], tz))
            if d:
                b = balance_tag(d.get("_balances"), datetime.fromtimestamp(now, tz).date())
                if b:
                    e["balances"] = b
                for k in ("short_pct", "dias_cubrir"):
                    if d.get(k) is not None:
                        e[k] = d[k]
        else:
            hl = _cached(("hl",), HL_TTL, _hl_ctx) or {}
            c = hl.get(w["sym"]) or hl.get("k" + w["sym"])   # Hyperliquid usa kPEPE, kBONK... (x1000)
            if c:
                e["funding"] = c["funding"]
                e["oi_usd"] = c["oi_usd"]
    except Exception as ex:
        log.info("etiquetas de %s no disponibles (%s)", w.get("sym"), type(ex).__name__)
    return e


# ============================ AGRUPAR PARA /stats ============================
def groups(js, market):
    """[(título, [(nombre, señales)])] con las señales que tienen la etiqueta."""
    G = []
    con = [j for j in js if (j.get("etq") or {}).get("titulares") is not None]
    if con:
        G.append(("Noticia (Google News 48 h)", [
            ("Con noticia", [j for j in con if j["etq"]["titulares"] > 0]),
            ("Sin noticia", [j for j in con if j["etq"]["titulares"] == 0])]))
    ca = [j for j in js if (j.get("etq") or {}).get("causa")]
    if ca:
        names = sorted({j["etq"]["causa"] for j in ca})
        G.append(("Causa según Claude", [(n, [j for j in ca if j["etq"]["causa"] == n]) for n in names]))
    if market == "stock":
        ba = [j for j in js if (j.get("etq") or {}).get("balances")]
        if ba:
            G.append(("Balances", [
                ("Ayer, hoy o mañana", [j for j in ba if j["etq"]["balances"] != "no"]),
                ("Sin balances cerca", [j for j in ba if j["etq"]["balances"] == "no"])]))
        sh = [j for j in js if (j.get("etq") or {}).get("short_pct") is not None]
        if sh:
            G.append(("Short interest", [
                (f"≥ {SHORT_ALTO:.0f} % del float", [j for j in sh if j["etq"]["short_pct"] >= SHORT_ALTO]),
                (f"< {SHORT_ALTO:.0f} % del float", [j for j in sh if j["etq"]["short_pct"] < SHORT_ALTO])]))
    else:
        fu = [j for j in js if (j.get("etq") or {}).get("funding") is not None]
        if fu:
            G.append(("Funding (Hyperliquid)", [
                ("Alto", [j for j in fu if j["etq"]["funding"] >= FUNDING_ALTO]),
                ("Normal", [j for j in fu if 0 <= j["etq"]["funding"] < FUNDING_ALTO]),
                ("Negativo", [j for j in fu if j["etq"]["funding"] < 0])]))
    return [(t, [(n, x) for n, x in rows if x]) for t, rows in G]

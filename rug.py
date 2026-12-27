"""Rug Gate: revisión de seguridad para altcoins pequeñas antes de enviar una señal (27-dic).

Fuentes gratis y sin clave:
  - CoinGecko /coins/{id}: dirección del contrato por red.
  - GoPlus Security: contrato trampa (honeypot, impuesto de venta, no deja vender todo),
    concentración de holders y liquidez en exchanges descentralizados (redes EVM).
  - DexScreener: liquidez de los pares (Solana y respaldo para EVM).

Solo se aplica a monedas con capitalización menor a RUG_MCAP_MAX. Si una fuente falla o no hay
contrato (moneda con red propia, como NEAR), NO bloquea: la señal sigue y se anota "sin revisar".
"""
import logging
import os
import time

import requests

log = logging.getLogger("radar")

RUG_MCAP_MAX = 300e6          # solo monedas pequeñas (< $300M de capitalización)
RUG_TOP10_MAX = 0.50          # top 10 billeteras (sin contratos ni bloqueadas) con más del 50% = concentración
RUG_SELL_TAX_MAX = 0.10       # impuesto de venta > 10% = trampa
RUG_LIQ_MIN = 100_000         # liquidez en DEX menor a $100k...
RUG_VOL_MIN = 2_000_000       # ...y volumen total 24 h menor a $2M = liquidez baja
RUG_CACHE_S = 12 * 3600

# red de CoinGecko -> id de red en GoPlus / DexScreener
CHAINS = {
    "ethereum": ("1", "ethereum"), "binance-smart-chain": ("56", "bsc"), "polygon-pos": ("137", "polygon"),
    "arbitrum-one": ("42161", "arbitrum"), "base": ("8453", "base"), "optimistic-ethereum": ("10", "optimism"),
    "avalanche": ("43114", "avalanche"), "solana": (None, "solana"),
}


def _get(url, params=None):
    try:
        headers = {"accept": "application/json"}
        if "coingecko" in url and os.getenv("COINGECKO_API_KEY"):
            headers["x-cg-demo-api-key"] = os.getenv("COINGECKO_API_KEY")
        r = requests.get(url, params=params, headers=headers, timeout=15)
        if r.status_code != 200:
            return None
        return r.json()
    except Exception:
        return None


def _f(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def contract_of(cg_id, get=_get):
    d = get(f"https://api.coingecko.com/api/v3/coins/{cg_id}",
            {"localization": "false", "tickers": "false", "market_data": "false",
             "community_data": "false", "developer_data": "false"})
    if not d:
        return "ERR"                          # CoinGecko no respondió: no se sabe si hay contrato
    plats = {k: v for k, v in (d.get("platforms") or {}).items() if k in CHAINS and v}
    for chain in CHAINS:                      # orden de preferencia
        if chain in plats:
            return chain, plats[chain].strip()
    return None


def dex_liquidity(chain_slug, addr, get=_get):
    d = get(f"https://api.dexscreener.com/tokens/v1/{chain_slug}/{addr}")
    if not isinstance(d, list):
        return None
    return sum(_f((p.get("liquidity") or {}).get("usd")) for p in d)


def evaluate(info, vol24):
    """info = dict de GoPlus (o {} si no hay), liq = liquidez DEX. Devuelve (motivo o None, texto)."""
    sec, liq = info.get("sec") or {}, info.get("liq")
    if sec:
        if sec.get("is_honeypot") == "1" or sec.get("cannot_sell_all") == "1" \
                or _f(sec.get("sell_tax")) > RUG_SELL_TAX_MAX:
            return "contrato trampa", f"contrato trampa (honeypot/impuesto venta {_f(sec.get('sell_tax')) * 100:.0f}%)"
        top = sum(_f(h.get("percent")) for h in (sec.get("holders") or [])[:10]
                  if str(h.get("is_contract")) != "1" and str(h.get("is_locked")) != "1")
        if top > RUG_TOP10_MAX:
            return "concentración", f"top 10 billeteras tienen {top * 100:.0f}%"
    if liq is not None and liq < RUG_LIQ_MIN and (vol24 or 0) < RUG_VOL_MIN:
        return "liquidez baja", f"liquidez DEX ${liq:,.0f} y volumen 24h ${vol24 or 0:,.0f}"
    parts = []
    if sec:
        top = sum(_f(h.get("percent")) for h in (sec.get("holders") or [])[:10]
                  if str(h.get("is_contract")) != "1" and str(h.get("is_locked")) != "1")
        parts.append(f"contrato limpio · top 10 {top * 100:.0f}%")
    if liq is not None:
        parts.append(f"liquidez DEX ${liq:,.0f}")
    return None, " · ".join(parts) or "sin datos"


def check(w, st, now=None, get=_get):
    """Devuelve (motivo_bloqueo o None, texto para la alerta o None si no aplica)."""
    now = now or time.time()
    cg = w.get("cg") or {}
    if w.get("market") != "crypto" or w.get("sym") == "BTC" or not cg.get("id"):
        return None, None
    if (cg.get("mcap") or 0) >= RUG_MCAP_MAX:
        return None, None
    cache = st.setdefault("rug", {})
    hit = cache.get(cg["id"])
    if not hit or now - hit.get("t", 0) > RUG_CACHE_S:
        info = {}
        ct = contract_of(cg["id"], get)
        if ct == "ERR":
            return None, "🛡️ Rug Gate: sin revisar (fuente no respondió)"   # no se guarda: reintenta luego
        if ct:
            chain, addr = ct
            gp_id, slug = CHAINS[chain]
            if gp_id:
                d = get(f"https://api.gopluslabs.io/api/v1/token_security/{gp_id}",
                        {"contract_addresses": addr.lower()})
                res = (d or {}).get("result") or {}
                sec = res.get(addr.lower()) or next(iter(res.values()), None) if res else None
                if sec:
                    info["sec"] = {k: sec.get(k) for k in ("is_honeypot", "cannot_sell_all", "sell_tax", "holders")}
                    info["sec"]["holders"] = [{"percent": h.get("percent"), "is_contract": h.get("is_contract"),
                                               "is_locked": h.get("is_locked")} for h in (sec.get("holders") or [])[:10]]
            info["liq"] = dex_liquidity(slug, addr, get)
        hit = {"t": int(now), "info": info, "has_contract": bool(ct)}
        cache[cg["id"]] = hit
        for k in [k for k, v in cache.items() if now - v.get("t", 0) > 3 * RUG_CACHE_S]:
            del cache[k]
    if not hit["has_contract"]:
        return None, "🛡️ Rug Gate: sin contrato (red propia), no aplica"
    if not hit["info"].get("sec") and hit["info"].get("liq") is None:
        return None, "🛡️ Rug Gate: sin revisar (fuente no respondió)"
    reason, txt = evaluate(hit["info"], cg.get("vol"))
    return reason, f"🛡️ Rug Gate: {'🚫 ' if reason else '✅ '}{txt}"

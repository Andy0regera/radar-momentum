"""
Flujo de dinero de BTC + sentimiento (el indicador "BTC Flujo de Dinero" de TradingView, dentro del radar).

Qué hace (cada vela de 15 min cerrada, en el bot de CRYPTO):
  🟢/🔴 Señal NY  : retroceso a la EMA21 en tendencia (15m y 1H a favor), 4/4 de flujo, solo 7:00-11:00 NY,
                    stop bajo/sobre el mínimo/máximo de 5 velas + 0.3 ATR, objetivo 3R.
                    (Misma lógica que el backtest de TradingView: 35 operaciones, 40% acierto, PF 1.53.)
  🐋 Ballena      : vela de 15 min con 2x o más el volumen normal, con dirección y lectura.
  🟦 Largo plazo  : descuento + sobreventa + acumulación / compra de EE.UU. + miedo en el mercado.
  🟥 Techo        : euforia + precio muy sobre la media de 200 días + RSI alto + distribución / venta de EE.UU.
  Además deja el "sesgo de BTC" para que el radar bloquee entradas en altcoins cuando sale dinero de BTC,
  y lleva tu acumulación a largo plazo (/acumular, /vendilp, /acumulado) sin stops.
  Cada aviso lleva el sentimiento (Fear & Greed) y el veredicto de Claude, y queda en un diario
  para medir en /stats si de verdad funciona.

Fuentes (todas responden desde servidores de EE.UU.; Binance/Bybit bloquean GitHub Actions):
  Coinbase velas 15m/1h/1d · Hyperliquid (Open Interest, funding, precio offshore) · alternative.me (Fear & Greed)

El flujo se aproxima con la forma de cada vela (igual que en TradingView): volumen × posición del cierre en el rango.
No es consejo financiero.
"""
import json
import logging
import time
from datetime import datetime

import requests

log = logging.getLogger("radar.flow")

UA = {"User-Agent": "radar-momentum"}
CB_CANDLES = "https://api.exchange.coinbase.com/products/BTC-USD/candles"
HL_INFO = "https://api.hyperliquid.xyz/info"
FNG_URL = "https://api.alternative.me/fng/?limit=2"

# --- parámetros (los mismos del backtest de TradingView) ---
FLOW_LEN = 20          # velas de 15m para medir el flujo (5 h)
EMA_FAST, EMA_MID, EMA_SLOW = 21, 50, 200
VOL_LEN, WHALE_MULT = 20, 2.0
MIN_SCORE = 4          # de 4 (si no hay OI, 3 de 3)
SL_LOOK, ATR_LEN, ATR_BUF, RR, MAX_RISK_ATR = 5, 14, 0.3, 3.0, 3.0
SESSION = (7, 11)      # hora NY: velas que abren de 7:00 a 10:45
SIGNAL_COOLDOWN = 150 * 60
WHALE_COOLDOWN = 2 * 3600
PREM_SMOOTH = 6        # muestras (cada ~5 min) para suavizar el Coinbase Premium
HIST_MAX_S = 30 * 3600
# largo plazo (velas diarias)
LT_DD, LT_RSI, LT_FLOW_D, LT_FEAR = 25.0, 35, 10, 25
LT_MIN = 4             # de 5, y al menos una de: acumulación / compra de EE.UU.
LT_REARM_S = 3 * 86400
# zona de VENTA a largo plazo (techo del mercado alcista): vender por partes
LT_TOP_FEAR, LT_TOP_MAYER, LT_TOP_RSI = 75, 1.5, 70
LT_TOP_MIN = 3         # de 5, y al menos una de: distribución / EE.UU. vendiendo
# alerta de sentimiento extremo (Fear & Greed, 28-dic): para compras de largo plazo, no trading
# señal de PRUEBA (28-dic): ventana 3 AM-4 PM NY y stop bajo el swing de 1H; se mide aparte con el costo real
TEST_SESSION = (3, 16)
TEST_COST_PCT = 0.105      # spread de BTCUSD en E8 (captura del 28-dic), ida y vuelta
TEST_MAX_RISK_ATR = 8.0
FNG_REARM_S = 3 * 86400    # si sale y vuelve a entrar antes de 3 días, no se repite
FNG_REMIND_S = 3 * 86400   # recordatorio suave si sigue en la zona
JOURNAL_MAX = 300
DISCLAIMER = "<i>Señal automática, no es consejo financiero.</i>"


# ============================ DATOS ============================
def _cb(gran):
    r = requests.get(CB_CANDLES, params={"granularity": gran}, timeout=15, headers=UA)
    r.raise_for_status()
    rows = sorted(r.json(), key=lambda x: x[0])   # [t, low, high, open, close, vol]
    return [{"t": int(x[0]), "o": float(x[3]), "h": float(x[2]), "l": float(x[1]),
             "c": float(x[4]), "v": float(x[5])} for x in rows]


def _hl(body):
    r = requests.post(HL_INFO, json=body, timeout=15, headers=UA)
    r.raise_for_status()
    return r.json()


def hl_btc():
    meta, ctxs = _hl({"type": "metaAndAssetCtxs"})
    i = next(k for k, u in enumerate(meta["universe"]) if u["name"] == "BTC")
    c = ctxs[i]
    return {"oi": float(c["openInterest"]), "funding": float(c["funding"]),
            "oracle": float(c["oraclePx"]), "mark": float(c["markPx"])}


def hl_daily(days=12):
    rows = _hl({"type": "candleSnapshot", "req": {"coin": "BTC", "interval": "1d",
                                                  "startTime": int((time.time() - days * 86400) * 1000)}})
    return [{"t": int(x["t"]) // 1000, "c": float(x["c"])} for x in rows]


def fear_greed(fs, now):
    """Fear & Greed (0 = miedo extremo, 100 = euforia). Se consulta como mucho cada hora."""
    c = fs.get("fng")
    if c and now - c.get("ts", 0) < 3600:
        return c
    try:
        d = requests.get(FNG_URL, timeout=15, headers=UA).json()["data"]
        c = {"value": int(d[0]["value"]), "label": d[0]["value_classification"],
             "prev": int(d[1]["value"]) if len(d) > 1 else None, "ts": int(now)}
        fs["fng"] = c
    except Exception as e:
        log.info("Fear & Greed no disponible (%s)", type(e).__name__)
    return fs.get("fng")


FNG_ES = {"Extreme Fear": "miedo extremo", "Fear": "miedo", "Neutral": "neutral",
          "Greed": "codicia", "Extreme Greed": "euforia"}


# ============================ CÁLCULOS ============================
def ema(vals, n):
    """EMA como en TradingView (arranca con la media simple). Lista alineada al final."""
    if len(vals) < n:
        return []
    k = 2 / (n + 1)
    out = [sum(vals[:n]) / n]
    for v in vals[n:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def rma(vals, n):
    if len(vals) < n:
        return []
    out = [sum(vals[:n]) / n]
    for v in vals[n:]:
        out.append((out[-1] * (n - 1) + v) / n)
    return out


def atr(bars, n=ATR_LEN):
    tr = [bars[0]["h"] - bars[0]["l"]] + [max(b["h"] - b["l"], abs(b["h"] - p["c"]), abs(b["l"] - p["c"]))
                                          for p, b in zip(bars, bars[1:])]
    r = rma(tr, n)
    return r[-1] if r else 0.0


def rsi(closes, n=14):
    ch = [b - a for a, b in zip(closes, closes[1:])]
    up, dn = rma([max(c, 0) for c in ch], n), rma([max(-c, 0) for c in ch], n)
    if not up or not dn:
        return None
    return 100.0 if dn[-1] == 0 else 100 - 100 / (1 + up[-1] / dn[-1])


def delta(b):
    rng = b["h"] - b["l"]
    return b["v"] * ((b["c"] - b["l"]) - (b["h"] - b["c"])) / rng if rng > 0 else 0.0


def pfmt(p):
    return f"{p:,.0f}" if p is not None else "—"


def _push(lst, item, now):
    lst.append(item)
    while lst and now - lst[0][0] > HIST_MAX_S:
        lst.pop(0)


def _closed(bars, sec, now):
    return [b for b in bars if b["t"] + sec <= now]


def snapshot(fs, now, tz):
    """Baja todos los datos y calcula el panel. Devuelve dict o None si faltan velas."""
    m15 = _closed(_cb(900), 900, now)
    h1 = _closed(_cb(3600), 3600, now)
    d1 = _closed(_cb(86400), 86400, now)
    if len(m15) < EMA_SLOW + 5 or len(h1) < EMA_SLOW + 2:
        return None
    hl = None
    try:
        hl = hl_btc()
    except Exception as e:
        log.info("Hyperliquid no disponible (%s)", type(e).__name__)

    closes = [b["c"] for b in m15]
    last = m15[-1]
    e21, e50, e200 = ema(closes, EMA_FAST)[-1], ema(closes, EMA_MID)[-1], ema(closes, EMA_SLOW)[-1]
    deltas = [delta(b) for b in m15]
    flow, flow_prev = sum(deltas[-FLOW_LEN:]), sum(deltas[-FLOW_LEN - 1:-1])
    vols = [b["v"] for b in m15]
    vol_avg = sum(vols[-VOL_LEN:]) / VOL_LEN
    vol_ratio = last["v"] / vol_avg if vol_avg else 0.0

    # Coinbase Premium (EE.UU. vs. precio offshore de Hyperliquid) y Open Interest: historial propio
    prem_hist, oi_hist = fs.setdefault("prem", []), fs.setdefault("oi", [])
    if hl:
        _push(prem_hist, [int(now), (last["c"] / hl["oracle"] - 1) * 100], now)
        _push(oi_hist, [int(now), hl["oi"]], now)
    prem = [p for _, p in prem_hist[-PREM_SMOOTH:]]
    prem_sm = sum(prem) / len(prem) if prem else None
    oi_chg = None
    ago = [x for x in oi_hist if now - x[0] >= FLOW_LEN * 900 - 600]
    if hl and ago:
        oi_chg = (hl["oi"] / ago[-1][1] - 1) * 100

    up = last["c"] > e200 and e50 > e200
    dn = last["c"] < e200 and e50 < e200
    low3, high3 = min(b["l"] for b in m15[-3:]), max(b["h"] for b in m15[-3:])
    # tendencia 1H con velas cerradas antes del cierre de esta vela de 15m
    h1c = [b for b in h1 if b["t"] + 3600 <= last["t"] + 900]
    hc = [b["c"] for b in h1c]
    h50, h200 = ema(hc, 50)[-1], ema(hc, 200)[-1]
    htf_up = hc[-1] > h200 and h50 > h200
    htf_dn = hc[-1] < h200 and h50 < h200
    a = atr(m15)
    stop_l = min(b["l"] for b in m15[-SL_LOOK:]) - a * ATR_BUF
    stop_s = max(b["h"] for b in m15[-SL_LOOK:]) + a * ATR_BUF
    oi_ok = oi_chg is not None
    sl = [flow > 0 and flow > flow_prev, (prem_sm or 0) > 0, oi_ok and oi_chg > 0, vol_ratio > 1 and last["c"] > last["o"]]
    ss = [flow < 0 and flow < flow_prev, (prem_sm or 0) < 0, oi_ok and oi_chg > 0, vol_ratio > 1 and last["c"] < last["o"]]
    max_score = 4 if oi_ok else 3
    sw = h1c[-4:]
    test = {"score_l": sl[0] + sl[1] + sl[3], "score_s": ss[0] + ss[1] + ss[3],
            "stop_l": min(min(b["l"] for b in sw) - a * ATR_BUF, stop_l),
            "stop_s": max(max(b["h"] for b in sw) + a * ATR_BUF, stop_s), "hour": None}
    hour = datetime.fromtimestamp(last["t"], tz).hour
    test["hour"] = hour
    snap = {"t": last["t"], "price": last["c"], "open": last["o"], "e21": e21, "e50": e50, "e200": e200,
            "trend": "alcista" if up else "bajista" if dn else "lateral",
            "pullback_long": up and low3 <= e21, "rally_short": dn and high3 >= e21,
            "flow": flow, "flow_in": flow > 0, "vol_ratio": vol_ratio, "prem": prem_sm,
            "oi": hl["oi"] if hl else None, "oi_chg": oi_chg, "funding": hl["funding"] if hl else None,
            "htf": "alcista" if htf_up else "bajista" if htf_dn else "lateral", "htf_up": htf_up, "htf_dn": htf_dn,
            "in_session": SESSION[0] <= hour < SESSION[1], "atr": a,
            "stop_l": stop_l, "stop_s": stop_s, "score_l": sum(sl), "score_s": sum(ss),
            "max_score": max_score, "req": min(MIN_SCORE, max_score), "test": test}
    snap["lt"] = long_term(d1, now)
    snap["fng"] = fear_greed(fs, now)
    return snap, m15


def long_term(d1, now):
    """Zona de compra a largo plazo con velas diarias cerradas."""
    if len(d1) < 205:
        return None
    closes = [b["c"] for b in d1]
    c = closes[-1]
    hi = max(b["h"] for b in d1[-365:])
    dd = (hi - c) / hi * 100
    r = rsi(closes)
    sma200 = sum(closes[-200:]) / 200
    acc_flow = sum(delta(b) for b in d1[-LT_FLOW_D:])
    acc = acc_flow > 0 and c < closes[-1 - LT_FLOW_D]
    dist = acc_flow < 0 and c > closes[-1 - LT_FLOW_D]
    prem7 = None
    try:
        hd = {x["t"]: x["c"] for x in hl_daily()}
        pairs = [(b["c"], hd[b["t"]]) for b in d1[-7:] if b["t"] in hd]
        if len(pairs) >= 5:
            prem7 = (sum(p for p, _ in pairs) / sum(q for _, q in pairs) - 1) * 100
    except Exception as e:
        log.info("velas diarias de Hyperliquid no disponibles (%s)", type(e).__name__)
    return {"price": c, "dd": dd, "rsi": r, "sma200": sma200, "acc": acc, "dist": dist, "prem7": prem7,
            "mayer": c / sma200 if sma200 else None,
            "pts": {"Descuento ≥25% desde el máximo": dd >= LT_DD,
                    "RSI diario ≤35 o bajo la media de 200 días": (r is not None and r <= LT_RSI) or c < sma200,
                    "Acumulación (baja el precio, entra flujo)": acc,
                    "Compra de EE.UU. (premium 7d > 0)": prem7 is not None and prem7 > 0}}


def lt_score(lt, fng):
    pts = dict(lt["pts"])
    pts["Miedo en el mercado (Fear & Greed ≤25)"] = bool(fng) and fng["value"] <= LT_FEAR
    n = sum(pts.values())
    zone = n >= LT_MIN and (pts["Acumulación (baja el precio, entra flujo)"] or pts["Compra de EE.UU. (premium 7d > 0)"])
    return n, zone, pts


def lt_top_score(lt, fng):
    """Zona de VENTA a largo plazo (techo): para vender por partes, nunca todo de una vez."""
    pts = {"Euforia (Fear & Greed ≥75)": bool(fng) and fng["value"] >= LT_TOP_FEAR,
           "Precio ≥50% sobre la media de 200 días": (lt.get("mayer") or 0) >= LT_TOP_MAYER,
           "RSI diario ≥70": lt["rsi"] is not None and lt["rsi"] >= LT_TOP_RSI,
           "Distribución (sube el precio, sale flujo)": lt.get("dist", False),
           "EE.UU. vendiendo (premium 7d < 0)": lt["prem7"] is not None and lt["prem7"] < 0}
    n = sum(pts.values())
    zone = n >= LT_TOP_MIN and (pts["Distribución (sube el precio, sale flujo)"] or pts["EE.UU. vendiendo (premium 7d < 0)"])
    return n, zone, pts


def btc_bias(s):
    """Sesgo de BTC para filtrar altcoins: 'en contra' si sale dinero con presión vendedora."""
    against = (not s["flow_in"]) and (s["score_s"] >= 3 or s["htf"] == "bajista")
    favor = s["flow_in"] and s["score_l"] >= 2 and s["htf"] != "bajista"
    txt = ("dinero saliendo, presión vendedora" if against else "dinero entrando" if favor else "neutral")
    return {"t": int(s["t"]), "against": against, "favor": favor, "txt": txt,
            "flow_in": s["flow_in"], "score_l": s["score_l"], "score_s": s["score_s"], "htf": s["htf"]}


# ============================ TEXTOS ============================
def sentiment_line(fng):
    if not fng:
        return "😶 Sentimiento: sin dato"
    lab = FNG_ES.get(fng["label"], fng["label"])
    icon = "😱" if fng["value"] <= 25 else "😟" if fng["value"] <= 45 else "😐" if fng["value"] < 55 else "😀" if fng["value"] < 75 else "🤑"
    trend = ""
    if fng.get("prev") is not None and fng["prev"] != fng["value"]:
        trend = f" (ayer {fng['prev']})"
    return f"{icon} Sentimiento: {lab} {fng['value']}/100{trend}"


def flow_lines(s):
    oi = f"{s['oi_chg']:+.2f}% (5h)" if s["oi_chg"] is not None else "sin historial aún"
    prem = f"{s['prem']:+.3f}%" if s["prem"] is not None else "sin dato"
    fund = f" · funding {s['funding'] * 100:+.4f}%/h" if s.get("funding") is not None else ""
    return [f"💧 Flujo spot (5h): {'entrando ▲' if s['flow_in'] else 'saliendo ▼'}",
            f"🇺🇸 Coinbase Premium: {prem}",
            f"📈 Open Interest: {oi}{fund}",
            f"📊 Volumen: {s['vol_ratio']:.1f}x lo normal"]


def whale_read(buy, flow_in, fng):
    if buy:
        r = "compra con flujo a favor: posible acumulación" if flow_in else "compra contra el flujo: puede ser cierre de cortos"
    else:
        r = "venta con flujo a favor: presión vendedora confirmada" if not flow_in else "venta contra el flujo: toma de ganancias o barrida"
    if fng:
        if buy and fng["value"] <= 25:
            r += "; compran mientras el público tiene miedo"
        elif not buy and fng["value"] >= 75:
            r += "; venden mientras el público está eufórico"
    return r[0].upper() + r[1:]


def panel_text(s):
    lt = s.get("lt")
    L = ["₿ <b>Flujo de dinero BTC</b> (velas 15m)", f"Precio {pfmt(s['price'])}", "",
         f"📐 Tendencia 15m: {s['trend']} · 1H: {s['htf']}"]
    L += flow_lines(s)
    L += [f"🟢 Puntos compra: {s['score_l']}/{s['max_score']} · 🔴 venta: {s['score_s']}/{s['max_score']}",
          f"🕖 Horario NY 7-11: {'abierto' if s['in_session'] else 'cerrado'}",
          sentiment_line(s.get("fng"))]
    if lt:
        n, zone, pts = lt_score(lt, s.get("fng"))
        L += ["", f"🟦 <b>Largo plazo</b>: {'ZONA DE COMPRA' if zone else 'esperar'} ({n}/5)"]
        L += [f"{'✅' if ok else '▫️'} {k}" for k, ok in pts.items()]
        L.append(f"Caída desde máx. 1 año {lt['dd']:.0f}% · RSI diario {lt['rsi']:.0f} · media 200d {pfmt(lt['sma200'])}"
                 if lt["rsi"] is not None else f"Caída desde máx. 1 año {lt['dd']:.0f}%")
        n2, zone2, pts2 = lt_top_score(lt, s.get("fng"))
        L += ["", f"🟥 <b>Techo (vender por partes)</b>: {'ZONA DE VENTA' if zone2 else 'no'} ({n2}/5)"]
        L += [f"{'✅' if ok else '▫️'} {k}" for k, ok in pts2.items()]
    return "\n".join(L)


# ============================ CLAUDE ============================
VERDICT_ICON = {"Tomar": "✅", "Esperar": "⏸️", "No tomar": "🚫"}


def ask_verdict(ask, kind, s, extra):
    """ask(system, payload, max_tokens) -> texto. Devuelve {veredicto, razon, plan} o None."""
    if not ask:
        return None
    system = (
        "Eres un trader profesional que revisa avisos de BTC para un day trader hispanohablante que usa "
        "Smart Money Concepts. Recibes el flujo de dinero (aproximado con velas de Coinbase), Coinbase Premium "
        "(compra de EE.UU. frente al precio offshore), Open Interest y funding de Hyperliquid, tendencia 15m/1H y "
        "el Fear & Greed. Regla clave: miedo del público + dinero entrando = mejores compras; euforia + dinero "
        "saliendo = peores compras. Decide UNA opción: \"Tomar\", \"Esperar\" (di qué confirmar) o \"No tomar\". "
        "Usa SOLO los datos dados, no inventes noticias ni cifras. No des consejo financiero. "
        'Responde SOLO con JSON: {"veredicto": "Tomar"|"Esperar"|"No tomar", "razon": "1 frase", '
        '"plan": "1 frase: qué confirmar o dónde se invalida"}')
    payload = {"aviso": kind, "precio": s["price"], "tendencia_15m": s["trend"], "tendencia_1h": s["htf"],
               "flujo_5h": "entrando" if s["flow_in"] else "saliendo", "volumen_x": round(s["vol_ratio"], 2),
               "coinbase_premium_pct": None if s["prem"] is None else round(s["prem"], 4),
               "oi_cambio_5h_pct": None if s["oi_chg"] is None else round(s["oi_chg"], 2),
               "funding_hora": s.get("funding"),
               "fear_greed": (s.get("fng") or {}).get("value"), **extra}
    text = ask(system, payload, 300)
    if not text:
        return None
    i, j = text.find("{"), text.rfind("}")
    try:
        d = json.loads(text[i:j + 1])
    except (ValueError, TypeError):
        return None
    v = str(d.get("veredicto", "")).strip()
    if v not in VERDICT_ICON:
        return None
    return {"veredicto": v, "razon": str(d.get("razon", ""))[:300], "plan": str(d.get("plan", ""))[:250]}


def verdict_lines(v):
    if not v:
        return []
    L = [f"🧠 <b>{VERDICT_ICON[v['veredicto']]} {v['veredicto']}</b>: {_esc(v['razon'])}"]
    if v.get("plan"):
        L.append(f"📋 {_esc(v['plan'])}")
    return L


def _esc(t):
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ============================ AVISOS ============================
def check_flow(st, send, tz, ask=None, now=None):
    """Se llama cada pocos minutos. Evalúa solo cuando hay una vela de 15m nueva cerrada."""
    now = now or time.time()
    fs = st.setdefault("flow", {})
    if "crypto:BTC" in st.get("fijo_off", []):
        return 0
    try:
        res = snapshot(fs, now, tz)
    except Exception as e:
        log.info("Flujo BTC sin datos (%s)", type(e).__name__)
        return 0
    if not res:
        return 0
    s, m15 = res
    fs["bias"] = btc_bias(s)
    resolve_journal(st, m15, now)
    resolve_journal(st, m15, now, key="flow_test_journal")
    if fs.get("last_bar") == s["t"]:
        return 0           # esta vela ya se evaluó
    fs["last_bar"] = s["t"]
    sent = 0
    tg = send.get("btc") or send["crypto"]   # grupo "alertas btc" si está conectado

    # 1) Señal NY (misma lógica del backtest)
    for side in ("long", "short"):
        if side == "long":
            ok = s["pullback_long"] and s["price"] > s["open"] and s["score_l"] >= s["req"] and s["htf_up"]
            stop, score = s["stop_l"], s["score_l"]
            risk = s["price"] - stop
        else:
            ok = s["rally_short"] and s["price"] < s["open"] and s["score_s"] >= s["req"] and s["htf_dn"]
            stop, score = s["stop_s"], s["score_s"]
            risk = stop - s["price"]
        if not (ok and s["in_session"] and 0 < risk <= s["atr"] * MAX_RISK_ATR):
            continue
        if now - fs.get("last_signal", 0) < SIGNAL_COOLDOWN:
            continue
        fs["last_signal"] = int(now)
        tp = s["price"] + risk * RR if side == "long" else s["price"] - risk * RR
        v = ask_verdict(ask, "compra en retroceso (NY)" if side == "long" else "venta en rebote (NY)", s,
                        {"stop": round(stop), "objetivo_3R": round(tp), "puntos": f"{score}/{s['max_score']}"})
        head = ("🟢 <b>BTC · COMPRA en retroceso</b>" if side == "long" else "🔴 <b>BTC · VENTA en rebote</b>") + " (15m, NY)"
        L = [head, f"Entrada {pfmt(s['price'])} · {score}/{s['max_score']} puntos de flujo", ""]
        L += verdict_lines(v) + ([""] if v else [])
        L += flow_lines(s) + [sentiment_line(s.get("fng")), f"📐 Tendencia 15m {s['trend']} · 1H {s['htf']}", "",
                               f"🛡️ Stop {pfmt(stop)} ({abs(risk) / s['price'] * 100:.2f}%)",
                               f"🎯 Objetivo 3R {pfmt(tp)} · +1R {pfmt(s['price'] + (risk if side == 'long' else -risk))}",
                               "", DISCLAIMER]
        tg("\n".join(L))
        journal_add(st, s, side, stop, tp, v, now)
        sent += 1

    # 2) Ballena
    if s["vol_ratio"] >= WHALE_MULT and now - fs.get("last_whale", 0) >= WHALE_COOLDOWN:
        fs["last_whale"] = int(now)
        buy = s["price"] >= s["open"]
        chg = (s["price"] / s["open"] - 1) * 100
        L = [f"🐋 <b>Ballena {'COMPRADORA' if buy else 'VENDEDORA'} en BTC</b> (15m)",
             f"Precio {pfmt(s['price'])} · vela {chg:+.2f}% · volumen {s['vol_ratio']:.1f}x lo normal",
             f"Lectura: {whale_read(buy, s['flow_in'], s.get('fng'))}", ""]
        L += flow_lines(s)[:3] + [sentiment_line(s.get("fng"))]
        tg("\n".join(L))
        sent += 1

    # 3) Largo plazo
    lt = s.get("lt")
    if lt:
        n, zone, pts = lt_score(lt, s.get("fng"))
        if zone and not fs.get("lt_on"):
            if now - fs.get("lt_off_ts", 0) >= LT_REARM_S or not fs.get("lt_sent"):
                v = ask_verdict(ask, "zona de compra a largo plazo (comprar por partes, sin stop)", s,
                                {"caida_desde_maximo_pct": round(lt["dd"], 1),
                                 "rsi_diario": round(lt["rsi"]) if lt["rsi"] is not None else None,
                                 "media_200d": round(lt["sma200"]), "acumulacion_10d": lt["acc"],
                                 "premium_7d_pct": None if lt["prem7"] is None else round(lt["prem7"], 3),
                                 "puntos": f"{n}/5"})
                L = ["🟦 <b>BTC · ZONA DE COMPRA A LARGO PLAZO</b>", f"Cierre diario {pfmt(lt['price'])} · {n}/5 puntos", ""]
                L += verdict_lines(v) + ([""] if v else [])
                L += [f"{'✅' if ok else '▫️'} {k}" for k, ok in pts.items()]
                L += ["", f"Caída desde máx. 1 año {lt['dd']:.0f}% · RSI diario "
                          f"{lt['rsi']:.0f}" if lt["rsi"] is not None else "", sentiment_line(s.get("fng")), "",
                      "💡 Idea: comprar por partes (DCA) durante semanas, no todo de una vez.", DISCLAIMER]
                tg("\n".join(x for x in L if x is not None))
                fs["lt_sent"] = int(now)
                sent += 1
            fs["lt_on"] = True
        elif not zone and fs.get("lt_on"):
            fs["lt_on"] = False
            fs["lt_off_ts"] = int(now)
        # 4) Techo: zona de venta a largo plazo
        n2, top, pts2 = lt_top_score(lt, s.get("fng"))
        if top and not fs.get("top_on"):
            if now - fs.get("top_off_ts", 0) >= LT_REARM_S or not fs.get("top_sent"):
                v = ask_verdict(ask, "zona de VENTA a largo plazo / posible techo (vender por partes la acumulación)", s,
                                {"precio_vs_media_200d": round(lt["mayer"], 2) if lt.get("mayer") else None,
                                 "rsi_diario": round(lt["rsi"]) if lt["rsi"] is not None else None,
                                 "distribucion_10d": lt.get("dist"),
                                 "premium_7d_pct": None if lt["prem7"] is None else round(lt["prem7"], 3),
                                 "puntos": f"{n2}/5"})
                L = ["🟥 <b>BTC · ZONA DE VENTA A LARGO PLAZO (posible techo)</b>",
                     f"Cierre diario {pfmt(lt['price'])} · {n2}/5 puntos", ""]
                L += verdict_lines(v) + ([""] if v else [])
                L += [f"{'✅' if ok else '▫️'} {k}" for k, ok in pts2.items()]
                L += ["", sentiment_line(s.get("fng"))]
                h = hodl_summary(st, lt["price"])
                if h:
                    L += ["", h]
                L += ["", "💡 Idea: vender por partes (por ejemplo 10–25% cada vez), no todo de una vez. "
                          "Los techos suelen durar semanas.", DISCLAIMER]
                tg("\n".join(L))
                fs["top_sent"] = int(now)
                sent += 1
            fs["top_on"] = True
        elif not top and fs.get("top_on"):
            fs["top_on"] = False
            fs["top_off_ts"] = int(now)
    # 6) Señal de PRUEBA: misma lógica NY sin OI (3/3 puntos), ventana 3 AM-4 PM y stop bajo el swing de 1H
    sent += test_signal(st, fs, s, tg, now)

    # 5) Sentimiento extremo (Fear & Greed): avisa al entrar en la zona y recuerda cada 3 días si sigue
    sent += fng_alert(fs, s, tg, now)
    fng = s.get("fng") or {}
    log.info("Flujo BTC: vela %s · compra %d/%d · venta %d/%d · F&G %s · avisos %d",
             datetime.fromtimestamp(s["t"], tz).strftime("%H:%M"), s["score_l"], s["max_score"],
             s["score_s"], s["max_score"], fng.get("value", "—"), sent)
    return sent


def test_signal(st, fs, s, tg, now):
    t = s.get("test")
    if not t or not (TEST_SESSION[0] <= t["hour"] < TEST_SESSION[1]) or now - fs.get("last_test", 0) < SIGNAL_COOLDOWN:
        return 0
    for side in ("long", "short"):
        if side == "long":
            ok = s["pullback_long"] and s["price"] > s["open"] and t["score_l"] >= 3 and s["htf_up"]
            stop = t["stop_l"]; risk = s["price"] - stop
        else:
            ok = s["rally_short"] and s["price"] < s["open"] and t["score_s"] >= 3 and s["htf_dn"]
            stop = t["stop_s"]; risk = stop - s["price"]
        if not (ok and 0 < risk <= s["atr"] * TEST_MAX_RISK_ATR):
            continue
        fs["last_test"] = int(now)
        tp = s["price"] + risk * RR if side == "long" else s["price"] - risk * RR
        cost_r = TEST_COST_PCT / 100 * s["price"] / risk
        head = "🧪 <b>Prueba BTC · " + ("COMPRA" if side == "long" else "VENTA") + "</b> (15m, 3 AM–4 PM, stop bajo el swing de 1H)"
        L = [head, f"Entrada {pfmt(s['price'])} · 3/3 puntos de flujo (sin OI)", "",
             f"🛡️ Stop {pfmt(stop)} ({risk / s['price'] * 100:.2f}%)",
             f"🎯 Objetivo 3R {pfmt(tp)} · +1R {pfmt(s['price'] + (risk if side == 'long' else -risk))}",
             f"💸 Spread E8 ≈{TEST_COST_PCT}% = {cost_r:.2f}R", "",
             "⚠️ Señal de PRUEBA: solo para medir 2–3 semanas, no la operes en la cuenta de fondeo.", DISCLAIMER]
        tg("\n".join(L))
        j = st.setdefault("flow_test_journal", [])
        j.append({"ts": int(now), "bar": s["t"], "side": side, "entry": s["price"], "stop": stop, "tp": tp,
                  "cost_r": round(cost_r, 3), "res": None, "r": None})
        st["flow_test_journal"] = j[-JOURNAL_MAX:]
        return 1
    return 0


def fng_zone(fng):
    """'miedo' / 'euforia' con las categorías del propio índice (Extreme Fear / Extreme Greed), si no None."""
    lab = (fng or {}).get("label")
    return "miedo" if lab == "Extreme Fear" else "euforia" if lab == "Extreme Greed" else None


def fng_text(zone, fng, s, days, n_lt=None):
    prev = f" (ayer {fng['prev']})" if fng.get("prev") is not None and fng["prev"] != fng["value"] else ""
    if zone == "miedo":
        head = "😱 <b>BTC · MIEDO EXTREMO en el mercado</b>" + (f" (sigue, día {days})" if days else "")
        idea = ["💡 Es para compras de <b>largo plazo</b>, no para trading.",
                "Con mucho miedo en el mercado, muchos inversores de largo plazo compran de a poco.",
                "Si compras, hazlo por partes y con lo que ya tenías pensado, no todo de una vez."]
    else:
        head = "🤑 <b>BTC · EUFORIA EXTREMA en el mercado</b>" + (f" (sigue, día {days})" if days else "")
        idea = ["💡 Es una señal de <b>cuidado</b> para el largo plazo, no para trading.",
                "Cuando todos están eufóricos, no conviene comprar de más.",
                "Si acumulaste, puedes pensar en vender una parte (por ejemplo 10–25%), nunca todo de una vez."]
    L = [head, f"Fear &amp; Greed: {fng['value']}/100{prev} · BTC {pfmt(s['price'])}", ""] + idea
    if n_lt is not None:
        L += ["", f"🟦 Puntos de zona de compra a largo plazo: {n_lt}/5 (con 4/5 llega la alerta de zona)"]
    return "\n".join(L + ["", DISCLAIMER])


def fng_alert(fs, s, tg, now):
    fng = s.get("fng")
    if not fng or fng.get("value") is None:
        return 0
    zone = fng_zone(fng)
    st_ = fs.setdefault("fng_alert", {})
    if zone != st_.get("zone"):
        st_["zone"], st_["since"] = zone, int(now)
        if zone and now - st_.get(f"sent_{zone}", 0) >= FNG_REARM_S:   # entra a la zona (sin repetir por rebotes)
            st_[f"sent_{zone}"] = st_["last"] = int(now)
            tg(fng_text(zone, fng, s, 0, lt_score(s["lt"], fng)[0] if zone == "miedo" and s.get("lt") else None))
            return 1
        return 0
    if zone and now - st_.get("last", st_["since"]) >= FNG_REMIND_S:
        st_["last"] = st_[f"sent_{zone}"] = int(now)
        days = int((now - st_["since"]) // 86400) + 1
        tg(fng_text(zone, fng, s, days, lt_score(s["lt"], fng)[0] if zone == "miedo" and s.get("lt") else None))
        return 1
    return 0


def panel_command(st, tz, now=None):
    """Respuesta al comando /flujo."""
    now = now or time.time()
    fs = st.setdefault("flow", {})
    try:
        res = snapshot(fs, now, tz)
        return panel_text(res[0]) if res else "Sin datos suficientes de velas ahora mismo, prueba en unos minutos."
    except Exception as e:
        log.info("panel de flujo no disponible (%s)", type(e).__name__)
        return "No pude bajar los datos de BTC ahora mismo (Coinbase/Hyperliquid). Prueba en unos minutos."


# ============================ DIARIO Y ESTADÍSTICAS ============================
def journal_add(st, s, side, stop, tp, v, now):
    j = st.setdefault("flow_journal", [])
    j.append({"ts": int(now), "bar": s["t"], "side": side, "entry": s["price"], "stop": stop, "tp": tp,
              "verdict": v["veredicto"] if v else None, "fng": (s.get("fng") or {}).get("value"),
              "res": None, "r": None})
    st["flow_journal"] = j[-JOURNAL_MAX:]


def resolve_journal(st, m15, now, key="flow_journal"):
    """Stop o 3R, lo que llegue primero (si ambos en la misma vela: stop). Caduca a las 24 h."""
    for j in st.get(key, []):
        if j["res"]:
            continue
        R = abs(j["entry"] - j["stop"]) or 1
        after = [b for b in m15 if b["t"] > j["bar"]]
        for b in after:
            hit_stop = b["l"] <= j["stop"] if j["side"] == "long" else b["h"] >= j["stop"]
            hit_tp = b["h"] >= j["tp"] if j["side"] == "long" else b["l"] <= j["tp"]
            if hit_stop:
                j.update(res="loss", r=-1.0)
                break
            if hit_tp:
                j.update(res="win", r=RR)
                break
        if not j["res"] and now - j["ts"] >= 24 * 3600:
            last = after[-1]["c"] if after else j["entry"]
            r = (last - j["entry"]) / R if j["side"] == "long" else (j["entry"] - last) / R
            j.update(res="flat", r=round(r, 2))


def stats_lines(st, days=None, now=None):
    now = now or time.time()
    js = [j for j in st.get("flow_journal", []) if j.get("res") and (days is None or now - j["ts"] < days * 86400)]
    open_n = sum(1 for j in st.get("flow_journal", []) if not j.get("res"))
    if not js:
        return ["", "₿ <b>Flujo BTC (señales NY, objetivo 3R)</b>: aún sin resultados"
                + (f" ({open_n} en seguimiento)." if open_n else ".")] + test_stats_lines(st, days, now)

    def row(name, items):
        w = sum(1 for j in items if j["res"] == "win")
        l = sum(1 for j in items if j["res"] == "loss")
        wr = f"{w / (w + l) * 100:.0f}%" if w + l else "—"
        exp = sum(j["r"] or 0 for j in items) / len(items)
        return f"{name:<14}{len(items):>3} · {wr:>4} · {exp:+.2f}R"

    rows = [row("Todas", js)]
    for name, f in (("✅ Tomar", lambda j: j["verdict"] == "Tomar"), ("⏸️ Esperar", lambda j: j["verdict"] == "Esperar"),
                    ("🚫 No tomar", lambda j: j["verdict"] == "No tomar"),
                    ("😱 Con miedo", lambda j: (j["fng"] or 50) <= 25), ("🤑 Con euforia", lambda j: (j["fng"] or 50) >= 75)):
        items = [j for j in js if f(j)]
        if items:
            rows.append(row(name, items))
    L = ["", "₿ <b>Flujo BTC (señales NY, objetivo 3R)</b>", "<pre>" + "\n".join(rows) + "</pre>"]
    if open_n:
        L.append(f"<i>{open_n} en seguimiento.</i>")
    return L + test_stats_lines(st, days, now)


def test_stats_lines(st, days=None, now=None):
    now = now or time.time()
    allj = st.get("flow_test_journal", [])
    js = [j for j in allj if j.get("res") and (days is None or now - j["ts"] < days * 86400)]
    open_n = sum(1 for j in allj if not j.get("res"))
    if not js:
        return (["", f"🧪 <b>Prueba BTC (3 AM–4 PM, stop swing 1H)</b>: aún sin resultados"
                 + (f" ({open_n} en seguimiento)." if open_n else ".")] if allj else [])
    w = sum(1 for j in js if j["res"] == "win"); l = sum(1 for j in js if j["res"] == "loss")
    exp = sum(j["r"] or 0 for j in js) / len(js)
    expc = sum((j["r"] or 0) - j.get("cost_r", 0) for j in js) / len(js)
    L = ["", "🧪 <b>Prueba BTC (3 AM–4 PM, stop swing 1H)</b>",
         f"<pre>{len(js)} señales · gana {w / (w + l) * 100:.0f}% · {exp:+.2f}R · con spread {expc:+.2f}R</pre>"
         if w + l else f"<pre>{len(js)} señales · {exp:+.2f}R · con spread {expc:+.2f}R</pre>"]
    if open_n:
        L.append(f"<i>{open_n} en seguimiento.</i>")
    return L


# ============================ ACUMULACIÓN A LARGO PLAZO (sin stops) ============================
HODL_HELP = ("₿ <b>Acumulación a largo plazo</b> (sin stop, aparte de tus trades)\n"
             "<code>/acumular 0.002 49000</code> compraste 0.002 BTC a 49,000\n"
             "<code>/acumular $100</code> compraste $100 al precio actual (o <code>/acumular $100 49000</code>)\n"
             "<code>/vendilp 0.001 95000</code> vendiste parte de la acumulación\n"
             "<code>/acumulado</code> ver cuánto tienes, tu precio promedio y la ganancia")


def _num(t):
    try:
        v = float(str(t).replace("$", "").replace(",", ""))
        return v if v > 0 else None
    except ValueError:
        return None


def current_price():
    try:
        return _cb(900)[-1]["c"]
    except Exception:
        return None


def hodl_summary(st, price=None):
    h = st.get("hodl") or {}
    qty, cost = h.get("qty", 0.0), h.get("cost", 0.0)
    if qty <= 0:
        return None
    avg = cost / qty
    L = [f"₿ <b>Tu acumulación</b>: {qty:.6g} BTC · precio promedio {pfmt(avg)}"]
    if price:
        val = qty * price
        L.append(f"Valor hoy {val:,.2f} USD · {'+' if val >= cost else ''}{(val / cost - 1) * 100:.1f}% "
                 f"({val - cost:+,.2f} USD)")
    if h.get("realized"):
        L.append(f"Ganancia ya realizada en ventas: {h['realized']:+,.2f} USD")
    return "\n".join(L)


def hodl_command(st, cmd, args, tz, now=None):
    """/acumular, /vendilp, /acumulado (solo bot de CRYPTO). Nunca genera alertas de stop."""
    now = now or time.time()
    h = st.setdefault("hodl", {"qty": 0.0, "cost": 0.0, "realized": 0.0, "log": []})
    args = [a for a in args if a.upper() not in ("BTC", "$BTC")]
    if cmd in ("acumulado", "patrimonio"):
        price = current_price()
        txt = hodl_summary(st, price)
        if not txt:
            return "Aún no registras compras de largo plazo.\n\n" + HODL_HELP
        L = [txt]
        if price:
            L.append(f"Precio BTC ahora {pfmt(price)}")
        last = h["log"][-5:]
        if last:
            L += ["", "Últimos movimientos:"] + [
                f"{'🟢' if x['t'] == 'buy' else '🔴'} {datetime.fromtimestamp(x['ts'], tz).strftime('%d/%m')} "
                f"{x['qty']:.6g} BTC a {pfmt(x['px'])}" for x in last]
        return "\n".join(L)
    if not args:
        return HODL_HELP
    usd = args[0].startswith("$")
    a0 = _num(args[0])
    px = _num(args[1]) if len(args) > 1 else None
    if a0 is None:
        return HODL_HELP
    if px is None:
        px = current_price()
        if not px:
            return "No pude leer el precio de BTC ahora. Envíalo así: <code>/acumular 0.002 49000</code>"
    if px < 1000 or px > 10_000_000:
        return "Ese precio de BTC no parece correcto. Ejemplo: <code>/acumular 0.002 49000</code>"
    qty = a0 / px if usd else a0
    if cmd == "acumular":
        h["qty"] += qty
        h["cost"] += qty * px
        h["log"].append({"t": "buy", "ts": int(now), "qty": round(qty, 8), "px": px})
        h["log"] = h["log"][-200:]
        return f"✅ Registré compra de largo plazo: {qty:.6g} BTC a {pfmt(px)} (sin stop).\n\n" + hodl_summary(st, px)
    # vendilp
    if h["qty"] <= 0:
        return "No tienes acumulación registrada para vender."
    capped = qty > h["qty"] + 1e-12
    qty = min(qty, h["qty"])
    avg = h["cost"] / h["qty"]
    h["realized"] = h.get("realized", 0.0) + qty * (px - avg)
    h["qty"] -= qty
    h["cost"] -= qty * avg
    if h["qty"] < 1e-9:
        h["qty"], h["cost"] = 0.0, 0.0
    h["log"].append({"t": "sell", "ts": int(now), "qty": round(qty, 8), "px": px})
    res = hodl_summary(st, px) or "Ya no te queda acumulación registrada."
    return (("(Solo tenías esa cantidad registrada.)\n" if capped else "") +
            f"🔴 Registré venta de largo plazo: {qty:.6g} BTC a {pfmt(px)} "
            f"({'+' if px >= avg else ''}{(px / avg - 1) * 100:.1f}% sobre tu promedio).\n\n" + res)

"""
Seguimiento de posiciones y señales de salida (Fase 3, punto 1).

Comandos en Telegram (al bot de ACCIONES para acciones, al de CRYPTO para crypto):
  /compre GME 25.40          registra compra (stop automático)
  /compre GME 25.40 24.10    con stop propio
  /compre GME                usa el precio actual
  /stop GME 24.80            cambia el stop
  /vendi GME [27.10]         cierra y muestra resultado
  /posiciones                lista posiciones abiertas
  /ayuda

Señales que envía (no es consejo financiero):
  🔴 stop tocado / stop dinámico perdido      🟡 +1R (asegura parcial, stop a entrada) / +2R
  🟠 perdió estructura 5m · perdió VWAP · volumen climático · hype bajando
IMPORTANTE: el repositorio es público; aquí nunca se escribe en el log el ticker ni precios de posiciones.
"""
import logging
import re
import time
from datetime import datetime

import requests

log = logging.getLogger("radar.pos")
logging.getLogger("yfinance").setLevel(logging.CRITICAL)

STOP_MIN = {"stock": 2.0, "crypto": 3.0}     # % mínimo de distancia al stop automático
STOP_MAX = {"stock": 8.0, "crypto": 12.0}    # % máximo
ATR_MULT_STOP = 2.5
REPEAT_COOLDOWN = 3600                        # señales naranjas: máx. 1 por hora cada una
STALE_S = 25 * 60                             # datos más viejos que esto = mercado cerrado
DISCLAIMER = "<i>Señal automática, no es consejo financiero.</i>"

HELP = (
    "🤖 <b>Comandos del radar</b>\n\n"
    "<code>/compre GME 25.40</code> registra una compra (stop automático)\n"
    "<code>/compre GME 25.40 24.10</code> con tu propio stop\n"
    "<code>/compre GME</code> usa el precio actual\n"
    "<code>/stop GME 24.80</code> cambia el stop\n"
    "<code>/vendi GME 27.10</code> cierra la posición (precio opcional)\n"
    "<code>/posiciones</code> ver posiciones abiertas\n\n"
    "Acciones en este bot de ACCIONES, crypto en el bot de CRYPTO.\n"
    "Te aviso: 🔴 salir · 🟡 asegurar ganancia · 🟠 alerta de debilidad."
)
BOT_COMMANDS = [
    {"command": "compre", "description": "Registrar compra: /compre GME 25.40 [stop]"},
    {"command": "vendi", "description": "Cerrar posición: /vendi GME [precio]"},
    {"command": "stop", "description": "Cambiar stop: /stop GME 24.80"},
    {"command": "posiciones", "description": "Ver posiciones abiertas"},
    {"command": "ayuda", "description": "Ayuda"},
]


# ============================ DATOS INTRADÍA (velas de 5 min) ============================
def _bars_coinbase(sym):
    r = requests.get(f"https://api.exchange.coinbase.com/products/{sym}-USD/candles",
                     params={"granularity": 300}, timeout=15,
                     headers={"User-Agent": "radar-momentum"})
    if not r.ok:
        return []
    rows = sorted(r.json(), key=lambda x: x[0])   # [t, low, high, open, close, vol]
    return [{"t": int(x[0]), "o": float(x[3]), "h": float(x[2]), "l": float(x[1]),
             "c": float(x[4]), "v": float(x[5])} for x in rows]


def _bars_yahoo(ticker, prepost):
    import yfinance as yf
    df = yf.Ticker(ticker).history(period="5d", interval="5m", prepost=prepost)
    out = []
    for ts, row in df.iterrows():
        out.append({"t": int(ts.timestamp()), "o": float(row["Open"]), "h": float(row["High"]),
                    "l": float(row["Low"]), "c": float(row["Close"]), "v": float(row["Volume"] or 0)})
    return out


def get_bars(sym, market):
    """Velas de 5 min, de la más vieja a la más nueva. [] si no hay datos."""
    try:
        if market == "crypto":
            b = _bars_coinbase(sym)
            if len(b) >= 20:
                return b
            return _bars_yahoo(f"{sym}-USD", False)
        return _bars_yahoo(sym, True)
    except Exception as e:
        log.info("velas no disponibles (%s)", type(e).__name__)
        return []


def atr(bars, n=14):
    if len(bars) < 2:
        return 0.0
    trs = []
    for prev, b in zip(bars[-n - 1:-1], bars[-n:]):
        trs.append(max(b["h"] - b["l"], abs(b["h"] - prev["c"]), abs(b["l"] - prev["c"])))
    return sum(trs) / len(trs) if trs else 0.0


def session_vwap(bars, tz):
    """VWAP de la sesión regular de hoy (acciones). None si no hay datos."""
    if not bars:
        return None
    day = datetime.fromtimestamp(bars[-1]["t"], tz).date()
    pv = vol = 0.0
    for b in bars:
        d = datetime.fromtimestamp(b["t"], tz)
        if d.date() != day or not ((d.hour, d.minute) >= (9, 30) and d.hour < 16):
            continue
        pv += (b["h"] + b["l"] + b["c"]) / 3 * b["v"]
        vol += b["v"]
    return pv / vol if vol else None


def in_regular_session(ts, tz):
    d = datetime.fromtimestamp(ts, tz)
    return d.weekday() < 5 and (d.hour, d.minute) >= (9, 30) and d.hour < 16


# ============================ FORMATO ============================
def pfmt(p):
    if p is None:
        return "—"
    if p >= 100:
        return f"${p:,.2f}"
    if p >= 1:
        return f"${p:.2f}"
    if p >= 0.01:
        return f"${p:.4f}"
    return f"${p:.8f}".rstrip("0")


def pos_line(p, price):
    pl = (price / p["entry"] - 1) * 100 if price else 0
    r = (price - p["entry"]) / p["risk"] if price and p["risk"] else 0
    return (f"{pfmt(price)} · {'🟢' if pl >= 0 else '🔻'} {pl:+.1f}% ({r:+.1f}R) · "
            f"entrada {pfmt(p['entry'])} · stop {pfmt(p['stop'])}")


def parse_num(s):
    try:
        v = float(s.replace("$", "").replace(",", "."))
        return v if v > 0 else None
    except (ValueError, AttributeError):
        return None


# ============================ COMANDOS DE TELEGRAM ============================
CMD_RE = re.compile(r"^/?(compr[eé]|compra|buy|vend[ií]|vende|venta|sell|stop|posiciones|pos|ayuda|help|start)"
                    r"(?:@\w+)?\b\s*(.*)$", re.I | re.S)


def _tg(token, method, **params):
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=params, timeout=20)
        return r.json() if r.ok else {}
    except Exception:
        return {}


def process_commands(st, tokens, chat_id, send, tz, get_bars_fn=get_bars):
    """Lee mensajes nuevos de cada bot y aplica los comandos. Devuelve True si cambió algo."""
    changed = False
    st.setdefault("positions", {})
    offsets = st.setdefault("tg_offset", {})
    for market, token in tokens.items():
        if not token or not chat_id:
            continue
        if not st.get("tg_menu", {}).get(market):
            _tg(token, "setMyCommands", commands=BOT_COMMANDS)
            st.setdefault("tg_menu", {})[market] = True
            changed = True
        res = _tg(token, "getUpdates", offset=offsets.get(market, 0), timeout=0,
                  allowed_updates=["message"])
        for upd in res.get("result", []):
            offsets[market] = upd["update_id"] + 1
            changed = True
            msg = upd.get("message") or {}
            if str(msg.get("chat", {}).get("id")) != str(chat_id):
                continue   # solo obedece a tu chat
            text = (msg.get("text") or "").strip()
            reply = handle_command(st, market, text, msg.get("date", time.time()), tz, get_bars_fn)
            if reply:
                send[market](reply)
    return changed


def handle_command(st, market, text, ts, tz, get_bars_fn=get_bars):
    m = CMD_RE.match(text)
    if not m:
        return None if not text else "No entendí 🤔. Escribe /ayuda para ver los comandos."
    cmd, args = m.group(1).lower(), m.group(2).split()
    positions = st.setdefault("positions", {})
    if cmd in ("ayuda", "help", "start"):
        return HELP
    if cmd in ("posiciones", "pos"):
        mine = {k: p for k, p in positions.items() if p["market"] == market}
        if not mine:
            return "No tienes posiciones abiertas aquí. Registra una con <code>/compre GME 25.40</code>"
        L = ["📂 <b>Posiciones abiertas</b>", ""]
        for p in mine.values():
            bars = get_bars_fn(p["sym"], market)
            price = bars[-1]["c"] if bars else p.get("last_price")
            L.append(f"<b>${p['sym']}</b> · {pos_line(p, price)}")
        return "\n".join(L)
    if not args:
        return "Falta el ticker. Ejemplo: <code>/compre GME 25.40</code>"
    sym = args[0].upper().lstrip("$").replace("-USD", "").replace("/USD", "")
    key = f"{market}:{sym}"

    if cmd.startswith(("compr", "buy")):
        entry = parse_num(args[1]) if len(args) > 1 else None
        stop = parse_num(args[2]) if len(args) > 2 else None
        bars = get_bars_fn(sym, market)
        if entry is None:
            if not bars:
                return f"No encuentro precio para ${sym}. Envíalo así: <code>/compre {sym} 25.40</code>"
            entry = bars[-1]["c"]
        if bars and abs(bars[-1]["c"] / entry - 1) > 0.5:
            return (f"⚠️ El precio que veo para ${sym} ({pfmt(bars[-1]['c'])}) está muy lejos de "
                    f"{pfmt(entry)}. Revisa el ticker o el precio.")
        auto = stop is None
        if auto:
            a = atr(bars) if bars else 0
            dist = a * ATR_MULT_STOP / entry * 100 if a else STOP_MAX[market] / 2
            dist = min(max(dist, STOP_MIN[market]), STOP_MAX[market])
            stop = entry * (1 - dist / 100)
        if stop >= entry:
            return "El stop debe estar por debajo del precio de compra."
        replaced = key in positions
        positions[key] = {"sym": sym, "market": market, "entry": entry, "stop": stop, "stop0": stop,
                          "risk": entry - stop, "ts": int(ts), "peak": entry, "last_price": entry,
                          "flags": {}, "ment_peak": 0, "exit_sent": False}
        return (f"✅ <b>Posición registrada: ${sym}</b>{' (reemplaza la anterior)' if replaced else ''}\n"
                f"Entrada {pfmt(entry)} · Stop {pfmt(stop)}{' (automático)' if auto else ''} "
                f"(−{(1 - stop / entry) * 100:.1f}%)\n"
                f"🎯 +1R = {pfmt(entry + (entry - stop))} · +2R = {pfmt(entry + 2 * (entry - stop))}\n\n"
                "La vigilo cada 5 min y te aviso cuándo asegurar o salir.")

    p = positions.get(key)
    if not p:
        return f"No tengo una posición abierta en ${sym}. Mira /posiciones"

    if cmd == "stop":
        new = parse_num(args[1]) if len(args) > 1 else None
        if new is None:
            return f"Ejemplo: <code>/stop {sym} 24.80</code>"
        p["stop"] = new
        p["exit_sent"] = False
        p["flags"].pop("stop", None)
        p["flags"].pop("trail", None)
        return f"🛡️ Stop de ${sym} actualizado a {pfmt(new)}."

    # vender
    price = parse_num(args[1]) if len(args) > 1 else None
    if price is None:
        bars = get_bars_fn(sym, market)
        price = bars[-1]["c"] if bars else p.get("last_price")
    del positions[key]
    pl = (price / p["entry"] - 1) * 100 if price else 0
    r = (price - p["entry"]) / p["risk"] if price and p["risk"] else 0
    hist = st.setdefault("closed", [])
    hist.append({"sym": sym, "market": market, "pl": round(pl, 2), "r": round(r, 2), "ts": int(time.time())})
    st["closed"] = hist[-50:]
    return (f"{'💰' if pl >= 0 else '📉'} <b>Posición cerrada: ${sym}</b>\n"
            f"Entrada {pfmt(p['entry'])} → salida {pfmt(price)} · <b>{pl:+.1f}% ({r:+.1f}R)</b>")


# ============================ SEÑALES DE SALIDA ============================
def evaluate(p, bars, now, tz, mentions=None):
    """Devuelve lista de (código, texto) con las señales nuevas para esta posición. Modifica p."""
    out = []
    if not bars:
        return out
    last = bars[-1]
    if now - last["t"] > STALE_S:
        return out   # mercado cerrado o sin datos frescos
    price = last["c"]
    p["last_price"] = price
    since = [b for b in bars if b["t"] + 300 > p["ts"]] or bars[-1:]
    p["peak"] = max(p.get("peak", p["entry"]), max(b["h"] for b in since))
    a = atr(bars)
    R = p["risk"] or p["entry"] * 0.03
    r_now = (price - p["entry"]) / R
    flags = p.setdefault("flags", {})

    def once(code, text):
        if code not in flags:
            flags[code] = int(now)
            out.append((code, text))

    def repeat(code, text):
        if now - flags.get(code, 0) >= REPEAT_COOLDOWN:
            flags[code] = int(now)
            out.append((code, text))

    # Hype (menciones en Reddit/4chan)
    if mentions is not None:
        if mentions > p.get("ment_peak", 0):
            p["ment_peak"] = mentions
            flags.pop("hype", None)          # nuevo pico: se re-arma la alerta
        elif p["ment_peak"] >= 20 and mentions <= 0.6 * p["ment_peak"]:
            once("hype", f"🟠 <b>El hype está bajando</b>: menciones {p['ment_peak']} → {mentions} "
                         f"(−{(1 - mentions / p['ment_peak']) * 100:.0f}% desde el pico). "
                         "Suele adelantarse a la caída del precio.")

    if p.get("exit_sent"):
        return out   # ya se avisó salir; no insistir con más señales

    # 1) Stop tocado
    if price <= p["stop"]:
        trailing = p["stop"] > p["stop0"] + 1e-12
        once("trail" if trailing else "stop",
             f"🔴 <b>SAL: {'stop dinámico' if trailing else 'stop'} tocado</b> en {pfmt(p['stop'])}."
             + (" Proteges la ganancia que llevabas." if trailing and p["stop"] >= p["entry"] else ""))
        p["exit_sent"] = True
        return out

    # 2) Objetivos en R y stop dinámico
    if r_now >= 1:
        once("1R", "🟡 <b>+1R alcanzado</b>: considera vender una parte. "
                   f"Muevo el stop a tu entrada ({pfmt(p['entry'])}) → esta operación ya no puede perder.")
        p["stop"] = max(p["stop"], p["entry"])
    if r_now >= 2:
        once("2R", "🟡 <b>+2R alcanzado</b>: considera asegurar otra parte y dejar correr el resto "
                   "con el stop dinámico.")
    if p["peak"] >= p["entry"] + R:
        trail = p["peak"] - max(ATR_MULT_STOP * a, 1.0 * R)
        if trail > p["stop"]:
            p["stop"] = trail

    # 3) Debilidad (naranjas): solo con datos de velas completas
    done = bars[:-1] if len(bars) > 21 else []
    if done:
        prev6 = done[-7:-1]
        if r_now > 0.3 and prev6 and done[-1]["c"] < min(b["l"] for b in prev6):
            repeat("choch", "🟠 <b>Perdió estructura en 5m</b>: cerró bajo los mínimos de la última media hora "
                            "(cambio de carácter). Vigila; si hay ganancia, considera asegurar.")
        avg_v = sum(b["v"] for b in done[-21:-1]) / 20
        lb = done[-1]
        rng = lb["h"] - lb["l"]
        if (avg_v and lb["v"] >= 4 * avg_v and rng > 0 and (lb["h"] - max(lb["o"], lb["c"])) / rng >= 0.5
                and price > p["entry"]):
            repeat("climax", f"🟠 <b>Volumen climático</b>: vela de 5m con {lb['v'] / avg_v:.0f}x el volumen normal "
                             "y mecha superior larga. Suele marcar techo de euforia.")
        if p["market"] == "stock" and in_regular_session(lb["t"], tz) and len(done) >= 4:
            vw = session_vwap(done, tz)
            c = [b["c"] for b in done[-4:]]
            if vw and c[0] > vw and c[1] > vw and c[2] < vw and c[3] < vw:
                repeat("vwap", f"🟠 <b>Perdió el VWAP</b> ({pfmt(vw)}): dos velas de 5m cerraron debajo. "
                               "Los vendedores toman el control del día.")
    return out


def check_positions(st, send, tz, mentions_by_market=None, now=None, get_bars_fn=get_bars):
    """Revisa todas las posiciones y envía señales. Devuelve número de avisos."""
    now = now or time.time()
    n = 0
    for p in list(st.get("positions", {}).values()):
        if not isinstance(p, dict) or "sym" not in p:
            continue
        bars = get_bars_fn(p["sym"], p["market"])
        ment = mentions_by_market.get(p["market"], {}).get(p["sym"], 0) if mentions_by_market else None
        signals = evaluate(p, bars, now, tz, ment)
        for code, text in signals:
            send[p["market"]](f"<b>${p['sym']}</b> · {pos_line(p, p.get('last_price'))}\n\n{text}\n\n{DISCLAIMER}")
            n += 1
    log.info("Posiciones revisadas: %d, avisos: %d", len(st.get("positions", {})), n)
    return n

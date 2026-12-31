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
import math
import os
import re
import time
from datetime import datetime

try:
    import charts
except Exception:          # matplotlib no instalado: sin gráficos
    charts = None

import requests

import rug

try:
    import etiquetas   # 31-dic: etiquetas solo de medición (no cambian alertas ni reglas)
except Exception:
    etiquetas = None

log = logging.getLogger("radar.pos")
logging.getLogger("yfinance").setLevel(logging.CRITICAL)

STOP_MIN = {"stock": 2.0, "crypto": 3.0}     # % mínimo de distancia al stop automático
STOP_MAX = {"stock": 8.0, "crypto": 12.0}    # % máximo
ATR_MULT_STOP = 2.5
REPEAT_COOLDOWN = 3600                        # señales naranjas: máx. 1 por hora cada una
STALE_S = 25 * 60                             # datos más viejos que esto = mercado cerrado
DISCLAIMER = "<i>Señal automática, no es consejo financiero.</i>"
DEFAULT_RISK_PCT = 1.0        # % del capital que se arriesga por operación
DEFAULT_DAILY_MAX_R = 3.0     # pérdida diaria máxima (en R) antes de pausar las entradas

HELP = (
    "🤖 <b>Comandos del radar</b>\n\n"
    "<code>/compre GME 25.40</code> registra una compra (stop automático)\n"
    "<code>/compre GME 25.40 24.10</code> con tu propio stop\n"
    "<code>/compre GME</code> usa el precio actual\n"
    "<code>/stop GME 24.80</code> cambia el stop\n"
    "<code>/vendi GME 27.10</code> cierra la posición (precio opcional)\n"
    "<code>/posiciones</code> ver posiciones abiertas\n"
    "<code>/vigilar GME</code> vigilar entrada de un ticker · <code>/novigilar GME</code>\n"
    "₿ BTC tiene seguimiento fijo en crypto (apágalo con <code>/novigilar BTC</code>)\n"
    "<code>/flujo</code> panel de flujo de dinero de BTC (tendencia, premium, OI, sentimiento, largo plazo)\n"
    "<code>/acumular 0.002 49000</code> o <code>/acumular $100</code> compra de largo plazo de BTC (sin stop) · "
    "<code>/vendilp 0.001 95000</code> venta · <code>/acumulado</code> tu patrimonio en BTC\n"
    "<code>/lista</code> tickers vigilados para entrada\n"
    "<code>/capital 500</code> tu capital · <code>/riesgo 1</code> % por operación · "
    "<code>/limite 3</code> pérdida diaria máx. en R · <code>/config</code> ver ajustes\n"
    "<code>/stats</code> qué tan bien funcionan las señales (<code>/stats 7</code> = última semana)\n"
    "<code>/alertasbtc</code> grupo aparte para las alertas de BTC (añade este bot de CRYPTO a un grupo)\n\n"
    "Acciones en este bot de ACCIONES, crypto en el bot de CRYPTO.\n"
    "Te aviso: 🟢 zona de entrada · 🔴 salir · 🟡 asegurar ganancia · 🟠 alerta de debilidad."
)
MENU_VERSION = 6
BOT_COMMANDS = [
    {"command": "compre", "description": "Registrar compra: /compre GME 25.40 [stop]"},
    {"command": "vendi", "description": "Cerrar posición: /vendi GME [precio]"},
    {"command": "stop", "description": "Cambiar stop: /stop GME 24.80"},
    {"command": "posiciones", "description": "Ver posiciones abiertas"},
    {"command": "lista", "description": "Tickers vigilados para entrada"},
    {"command": "vigilar", "description": "Vigilar entrada: /vigilar GME"},
    {"command": "novigilar", "description": "Dejar de vigilar: /novigilar GME"},
    {"command": "capital", "description": "Tu capital: /capital 500"},
    {"command": "riesgo", "description": "% de riesgo por operación: /riesgo 1"},
    {"command": "limite", "description": "Pérdida diaria máx. en R: /limite 3"},
    {"command": "config", "description": "Ver capital, riesgo y resultado de hoy"},
    {"command": "stats", "description": "Estadísticas de las señales (/stats 7 = última semana)"},
    {"command": "flujo", "description": "Panel de flujo de dinero de BTC"},
    {"command": "acumular", "description": "Compra BTC largo plazo: /acumular 0.002 49000 o /acumular $100"},
    {"command": "vendilp", "description": "Venta BTC largo plazo: /vendilp 0.001 95000"},
    {"command": "acumulado", "description": "Tu acumulación de BTC y precio promedio"},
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
CMD_RE = re.compile(r"^/?(compr[eé]|compra|buy|vend[ií]|vende|venta|sell|stop|posiciones|pos|ayuda|help|start|"
                    r"vigilar|novigilar|lista|capital|riesgo|limite|límite|config|stats|estadisticas|estadísticas|flujo|acumular|acumulado|patrimonio|vendilp)"
                    r"(?:@\w+)?\b\s*(.*)$", re.I | re.S)


def _tg(token, method, **params):
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=params, timeout=20)
        return r.json() if r.ok else {}
    except Exception:
        return {}


def btc_route(send, item):
    """Las alertas de BTC (posiciones y entradas) van al grupo de BTC si existe."""
    if item.get("market") == "crypto" and item.get("sym") == "BTC" and "btc" in send:
        return send["btc"]
    return send[item["market"]]


BTC_GROUP_RE = re.compile(r"^/alertasbtc(?:@\w+)?\b", re.I)
BTC_GROUP_OK = (
    "✅ <b>Grupo de alertas de BTC conectado</b>\n\n"
    "Desde ahora aquí llegan las alertas de BTC: compra/venta de la sesión NY, ballenas, "
    "zonas de compra y venta a largo plazo, y tus entradas y posiciones de BTC.\n"
    "Las altcoins, los resúmenes y las estadísticas siguen en el chat del bot.\n\n"
    "<i>Este mensaje es la prueba: si lo ves, el grupo funciona.</i>"
)


def btc_group_event(st, msg, token, owner_id):
    """Conecta, actualiza o explica el grupo de alertas de BTC. Devuelve el texto para el chat privado o None."""
    chat = msg.get("chat") or {}
    cid = chat.get("id")
    if chat.get("type") not in ("group", "supergroup"):
        return None
    # el grupo pasó a supergrupo: Telegram le cambia el id
    if msg.get("migrate_to_chat_id") and st.get("btc_chat") == cid:
        st["btc_chat"] = msg["migrate_to_chat_id"]
        return None
    if str((msg.get("from") or {}).get("id")) != str(owner_id):
        return None   # solo tú puedes conectar el grupo
    try:
        bot_id = int(str(token).split(":")[0])
    except ValueError:
        bot_id = None
    added = msg.get("group_chat_created") or msg.get("supergroup_chat_created") or any(
        m.get("id") == bot_id for m in msg.get("new_chat_members") or [])
    text = (msg.get("text") or "").strip()
    asked = BTC_GROUP_RE.match(text) or (text.startswith("/") and not st.get("btc_chat"))
    log.info("Grupo BTC: mensaje tuyo en un grupo (añadido=%s, comando=%s, ya conectado=%s)",
             bool(added), bool(asked), st.get("btc_chat") == cid)
    if not (added or asked):
        return None
    st["btc_chat"] = cid
    _tg(token, "sendMessage", chat_id=cid, text=BTC_GROUP_OK, parse_mode="HTML")
    title = chat.get("title") or "nuevo"
    return (f"✅ Conecté el grupo <b>{_html(title)}</b>: las alertas de BTC llegan ahora allí.\n"
            "Aquí sigues recibiendo altcoins, resúmenes y las respuestas a tus comandos.")


def btc_member_event(st, ev, token, owner_id):
    """Aviso de Telegram de que el bot entró o salió de un grupo (llega aunque el bot tenga privacidad)."""
    chat = ev.get("chat") or {}
    cid = chat.get("id")
    status = (ev.get("new_chat_member") or {}).get("status")
    owner = str((ev.get("from") or {}).get("id")) == str(owner_id)
    log.info("Grupo BTC: el bot cambió en un grupo (estado=%s, por ti=%s)", status, owner)
    if chat.get("type") not in ("group", "supergroup"):
        return None
    if status in ("left", "kicked"):
        if st.get("btc_chat") == cid:
            st.pop("btc_chat", None)
            return "ℹ️ Sacaste al bot del grupo de BTC: las alertas de BTC vuelven a llegar aquí."
        return None
    if status in ("member", "administrator") and owner and st.get("btc_chat") != cid:
        st["btc_chat"] = cid
        _tg(token, "sendMessage", chat_id=cid, text=BTC_GROUP_OK, parse_mode="HTML")
        return (f"✅ Conecté el grupo <b>{_html(chat.get('title') or 'nuevo')}</b>: las alertas de BTC llegan ahora allí.\n"
                "Aquí sigues recibiendo altcoins, resúmenes y las respuestas a tus comandos.")
    return None


def _html(t):
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def process_commands(st, tokens, chat_id, send, tz, get_bars_fn=get_bars):
    """Lee mensajes nuevos de cada bot y aplica los comandos. Devuelve True si cambió algo."""
    changed = False
    st.setdefault("positions", {})
    offsets = st.setdefault("tg_offset", {})
    for market, token in tokens.items():
        if not token or not chat_id:
            continue
        if st.get("tg_menu", {}).get(market) != MENU_VERSION:
            _tg(token, "setMyCommands", commands=BOT_COMMANDS)
            st.setdefault("tg_menu", {})[market] = MENU_VERSION
            changed = True
        res = _tg(token, "getUpdates", offset=offsets.get(market, 0), timeout=0,
                  allowed_updates=["message", "my_chat_member"])
        for upd in res.get("result", []):
            offsets[market] = upd["update_id"] + 1
            changed = True
            if upd.get("my_chat_member"):
                if market == "crypto":
                    note = btc_member_event(st, upd["my_chat_member"], token, chat_id)
                    if note:
                        send[market](note)
                continue
            msg = upd.get("message") or {}
            text = (msg.get("text") or "").strip()
            if market == "crypto" and (msg.get("chat") or {}).get("type") in ("group", "supergroup"):
                note = btc_group_event(st, msg, token, chat_id)
                if note:
                    send[market](note)
                    continue
                # comandos escritos por ti en el grupo de BTC: la respuesta queda en el grupo
                if (st.get("btc_chat") == msg["chat"].get("id") and text.startswith("/")
                        and str((msg.get("from") or {}).get("id")) == str(chat_id)):
                    reply = handle_command(st, market, text, msg.get("date", time.time()), tz, get_bars_fn)
                    if reply:
                        send.get("btc", send[market])(reply)
                continue
            if str(msg.get("chat", {}).get("id")) != str(chat_id):
                continue   # solo obedece a tu chat
            if market == "crypto" and BTC_GROUP_RE.match(text):
                send[market]("₿ Las alertas de BTC llegan al grupo conectado." if st.get("btc_chat") else
                             "₿ Aún no hay grupo de BTC. Crea un grupo en Telegram, añade este bot y listo: "
                             "me conecto solo y te aviso.")
                continue
            reply = handle_command(st, market, text, msg.get("date", time.time()), tz, get_bars_fn)
            if reply:
                send[market](reply)
    return changed


def size_line(st, market, price, stop):
    """Cuánto comprar para arriesgar solo el % configurado si toca el stop."""
    cfg = st.get("config") or {}
    cap = cfg.get("capital")
    if not cap:
        return "💼 Configura tu capital con <code>/capital 500</code> y te digo cuánto comprar."
    pct = cfg.get("riesgo", DEFAULT_RISK_PCT)
    risk_usd = cap * pct / 100
    per_unit = price - stop
    if per_unit <= 0:
        return ""
    qty = risk_usd / per_unit
    capped = qty * price > cap
    if capped:
        qty = cap / price
    if market == "stock":
        whole = math.floor(qty)
        if whole >= 1:
            qty_txt = f"{whole} {'acciones' if whole > 1 else 'acción'}"
            qty = whole
        else:
            qty_txt = f"{qty:.3f} acciones (fraccionadas)"
    else:
        qty_txt = f"{qty:.6g} unidades"
    cost = qty * price
    real_risk = qty * per_unit
    txt = (f"💼 Tamaño: <b>{qty_txt}</b> (~${cost:,.2f}, {cost / cap * 100:.0f}% del capital) · "
           f"si toca el stop pierdes ~${real_risk:,.2f} ({real_risk / cap * 100:.1f}%)")
    if capped:
        txt += " · limitado por tu capital"
    return txt


def today_r(st, tz, now=None):
    now = now or time.time()
    day = datetime.fromtimestamp(now, tz).date()
    return round(sum(c.get("r", 0) for c in st.get("closed", [])
                     if datetime.fromtimestamp(c["ts"], tz).date() == day), 2)


def daily_halted(st, tz, now=None):
    lim = (st.get("config") or {}).get("limite", DEFAULT_DAILY_MAX_R)
    return bool(lim) and today_r(st, tz, now) <= -abs(lim)


def handle_config_command(st, cmd, args, tz):
    cfg = st.setdefault("config", {})
    if cmd == "config":
        cap = cfg.get("capital")
        lim = cfg.get("limite", DEFAULT_DAILY_MAX_R)
        r = today_r(st, tz)
        return ("⚙️ <b>Tus ajustes</b>\n"
                f"Capital: {'$' + format(cap, ',.2f') if cap else 'sin configurar (/capital 500)'}\n"
                f"Riesgo por operación: {cfg.get('riesgo', DEFAULT_RISK_PCT)}%"
                + (f" (~${cap * cfg.get('riesgo', DEFAULT_RISK_PCT) / 100:,.2f})" if cap else "") + "\n"
                f"Pérdida diaria máx.: {lim}R\n"
                f"Resultado de hoy: {r:+.1f}R" + (" · ⛔ entradas en pausa" if daily_halted(st, tz) else ""))
    val = parse_num(args[0]) if args else None
    if val is None:
        return {"capital": "Ejemplo: <code>/capital 500</code>", "riesgo": "Ejemplo: <code>/riesgo 1</code> (1% por operación)"}.get(
            cmd, "Ejemplo: <code>/limite 3</code> (pausa las entradas al perder 3R en el día; 0 = sin límite)")
    if cmd == "capital":
        cfg["capital"] = val
        return f"💼 Capital guardado: ${val:,.2f}. Cada señal te dirá cuánto comprar."
    if cmd == "riesgo":
        if val > 5:
            return "⚠️ Más de 5% por operación es muy agresivo. Usa un valor entre 0.5 y 2."
        cfg["riesgo"] = val
        return f"🎚️ Riesgo por operación: {val}%" + (f" (~${cfg['capital'] * val / 100:,.2f})" if cfg.get("capital") else "")
    cfg["limite"] = val
    return f"⛔ Pérdida diaria máxima: {val}R. Al llegar ahí pauso las señales de entrada hasta mañana."


def handle_command(st, market, text, ts, tz, get_bars_fn=get_bars):
    m = CMD_RE.match(text)
    if not m:
        return None if not text else "No entendí 🤔. Escribe /ayuda para ver los comandos."
    cmd, args = m.group(1).lower(), m.group(2).split()
    positions = st.setdefault("positions", {})
    if cmd in ("ayuda", "help", "start"):
        return HELP
    if cmd in ("vigilar", "novigilar", "lista"):
        return handle_watch_command(st, market, cmd, args, ts)
    if cmd == "flujo":
        if market != "crypto":
            return "El panel de flujo de BTC está en el bot de CRYPTO: escríbele <code>/flujo</code> allí."
        import flow
        return flow.panel_command(st, tz)
    if cmd in ("acumular", "acumulado", "patrimonio", "vendilp"):
        if market != "crypto":
            return "La acumulación de BTC se lleva en el bot de CRYPTO: escríbele allí."
        import flow
        return flow.hodl_command(st, cmd, args, tz)
    if cmd in ("stats", "estadisticas", "estadísticas"):
        d = parse_num(args[0]) if args else None
        return stats_text(st, market, days=int(d) if d else None)
    if cmd in ("capital", "riesgo", "limite", "límite", "config"):
        return handle_config_command(st, "limite" if cmd == "límite" else cmd, args, tz)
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
        st.get("watch", {}).pop(key, None)
        positions[key] = {"sym": sym, "market": market, "entry": entry, "stop": stop, "stop0": stop,
                          "risk": entry - stop, "ts": int(ts), "peak": entry, "last_price": entry,
                          "flags": {}, "ment_peak": 0, "exit_sent": False}
        return (f"✅ <b>Posición registrada: ${sym}</b>{' (reemplaza la anterior)' if replaced else ''}\n"
                f"Entrada {pfmt(entry)} · Stop {pfmt(stop)}{' (automático)' if auto else ''} "
                f"(−{(1 - stop / entry) * 100:.1f}%)\n"
                f"🎯 +1R = {pfmt(entry + (entry - stop))} · +2R = {pfmt(entry + 2 * (entry - stop))}\n"
                f"{size_line(st, market, entry, stop)}\n\n"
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
    msg = (f"{'💰' if pl >= 0 else '📉'} <b>Posición cerrada: ${sym}</b>\n"
           f"Entrada {pfmt(p['entry'])} → salida {pfmt(price)} · <b>{pl:+.1f}% ({r:+.1f}R)</b>\n"
           f"Hoy llevas {today_r(st, tz):+.1f}R")
    if daily_halted(st, tz):
        msg += ("\n\n⛔ <b>Llegaste a tu pérdida diaria máxima.</b> Pauso las señales de entrada hasta mañana. "
                "Proteger la cuenta hoy es lo que te deja operar mañana.")
    return msg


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


def send_chart(send_fn, bars, tz, title, levels, reply_to=None):
    photo = getattr(send_fn, "photo", None)
    if not photo or not charts:
        return
    try:
        png = charts.render(bars, tz, title, levels)
        if png:
            photo(png, reply_to=reply_to)
    except Exception as e:
        log.info("gráfico no disponible (%s)", type(e).__name__)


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
            out = btc_route(send, p)
            mid = out(f"<b>${p['sym']}</b> · {pos_line(p, p.get('last_price'))}\n\n{text}\n\n{DISCLAIMER}")
            n += 1
        if signals:
            send_chart(out, bars, tz, f"${p['sym']} · tu posición (5m)",
                       [(p["entry"] + 2 * p["risk"], "+2R", "#2ecc71"), (p["entry"] + p["risk"], "+1R", "#7bd88f"),
                        (p["entry"], "Entrada", "#58a6ff"), (p["stop"], "Stop", "#ef5350")], reply_to=mid)
    log.info("Posiciones revisadas: %d, avisos: %d", len(st.get("positions", {})), n)
    return n


# ============================ SEÑALES DE ENTRADA (punto 2) ============================
WATCH_MIN_SCORE = {"stock": 45, "crypto": 35}   # score mínimo del radar para vigilar la entrada
WATCH_MAX = 12                                  # tickers vigilados a la vez
WATCH_TTL = {"auto": 24 * 3600, "manual": 3 * 86400, "fijo": float("inf")}
FIXED_WATCH = ("crypto:BTC",)              # seguimiento permanente aparte (se apaga con /novigilar BTC)
ENTRY_COOLDOWN = 6 * 3600                       # una señal de entrada por ticker cada 6 h
RVOL_MIN = 3.0                                  # volumen de 5m vs. promedio
MAX_EXTENSION_ATR = 4.0                         # más lejos del VWAP que esto = tarde, no se avisa


def update_watchlist(st, scored, now=None):
    """Agrega al radar de entradas los candidatos con buen score (llamado tras cada escaneo)."""
    now = now or time.time()
    watch = st.setdefault("watch", {})
    held = set(st.get("positions", {}))
    off = set(st.get("fijo_off", []))
    for key in FIXED_WATCH:
        if key not in held and key not in off:
            mk, sym = key.split(":")
            w = watch.setdefault(key, {"sym": sym, "market": mk, "added": int(now), "stage": "₿ seguimiento fijo"})
            w.update(src="fijo", seen=int(now))
    for c in scored:
        mk = c["market"]
        if c["score"] < WATCH_MIN_SCORE[mk] or c["stage"].endswith(("Cayendo", "Pánico", "Avanzado")):
            continue
        key = f"{mk}:{c['sym']}"
        if key in held:
            continue
        w = watch.setdefault(key, {"sym": c["sym"], "market": mk, "src": "auto", "added": int(now)})
        if w.get("src") == "fijo":
            w.update(score=c["score"], ref=(c.get("m") or {}).get("price") or w.get("ref"))
            continue
        w.update(seen=int(now), score=c["score"], stage=c["stage"], name=c.get("name") or w.get("name"),
                 ref=(c.get("m") or {}).get("price") or w.get("ref"))
        if (c.get("ai") or {}).get("causa"):
            w["causa"] = c["ai"]["causa"]   # solo para medir en /stats (31-dic)
        m = c.get("m") or {}
        if mk == "crypto" and m.get("id"):
            w["cg"] = {"id": m["id"], "mcap": m.get("mcap"), "vol": m.get("vol")}   # para el Rug Gate
    # caducar y limitar
    for k, w in list(watch.items()):
        if now - w.get("seen", w["added"]) > WATCH_TTL[w["src"]] or k in held:
            del watch[k]
    if len(watch) > WATCH_MAX:
        keep = sorted(watch.items(), key=lambda kv: (kv[1]["src"] != "fijo", kv[1]["src"] != "manual", -(kv[1].get("score") or 0)))[:WATCH_MAX]
        st["watch"] = dict(keep)


# ============================ MULTI-TEMPORALIDAD Y FILTRO DE MERCADO (paso 3) ============================
MARKET_REF = {"stock": "QQQ", "crypto": "BTC"}
BLOCK_RETRY = 3600            # si un filtro bloquea, se vuelve a mirar el ticker en 1 h


def resample(bars, minutes):
    """Agrupa velas de 5 min en velas de `minutes` (15, 60...)."""
    sec = minutes * 60
    out = []
    for b in bars:
        k = b["t"] // sec * sec
        if out and out[-1]["t"] == k:
            o = out[-1]
            o["h"], o["l"], o["c"], o["v"] = max(o["h"], b["h"]), min(o["l"], b["l"]), b["c"], o["v"] + b["v"]
        else:
            out.append({"t": k, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": b["v"]})
    return out


def ema(vals, n):
    if len(vals) < n:
        return []
    k = 2 / (n + 1)
    e = [sum(vals[:n]) / n]
    for v in vals[n:]:
        e.append(v * k + e[-1] * (1 - k))
    return e


def prev_day_levels(bars, tz, market):
    """Máximo/mínimo del día anterior (acciones, sesión regular) o de las últimas 24 h sin la última hora (crypto)."""
    if not bars:
        return None, None
    if market == "crypto":
        old = bars[:-12]
        return (max(b["h"] for b in old), min(b["l"] for b in old)) if old else (None, None)
    today = datetime.fromtimestamp(bars[-1]["t"], tz).date()
    days = {}
    for b in bars:
        if in_regular_session(b["t"], tz):
            d = datetime.fromtimestamp(b["t"], tz).date()
            if d < today:
                days.setdefault(d, []).append(b)
    if not days:
        return None, None
    prev = days[max(days)]
    return max(b["h"] for b in prev), min(b["l"] for b in prev)


def mtf_context(bars):
    """Tendencia 1H (EMA20) y estructura 15m. Devuelve dict; None = sin datos suficientes."""
    done = bars[:-1]
    h1 = resample(done, 60)[:-1]          # solo velas de 1 h completas
    m15 = resample(done, 15)[:-1]
    ctx = {"trend_1h": None, "trend_txt": "sin datos", "struct_15m": None, "struct_txt": "sin datos"}
    n1 = 20 if len(h1) >= 24 else 10
    e1 = ema([b["c"] for b in h1], n1)
    if len(e1) >= 4:
        up, down = h1[-1]["c"] > e1[-1] and e1[-1] >= e1[-4], h1[-1]["c"] < e1[-1] and e1[-1] < e1[-4]
        ctx["trend_1h"] = "alcista" if up else "bajista" if down else "lateral"
        ctx["trend_txt"] = f"{ctx['trend_1h']} (EMA{n1} 1H {pfmt(e1[-1])})"
    e15 = ema([b["c"] for b in m15], 20)
    if len(e15) >= 1 and len(m15) >= 8:
        hl = min(b["l"] for b in m15[-4:]) > min(b["l"] for b in m15[-8:-4])
        above = m15[-1]["c"] > e15[-1]
        ctx["struct_15m"] = hl and above
        ctx["struct_txt"] = ("mínimos crecientes sobre EMA20" if ctx["struct_15m"]
                             else "sobre EMA20" if above else "bajo EMA20")
    return ctx


def market_context(market, get_bars_fn, tz, now):
    """¿El mercado general acompaña? Acciones: QQQ sobre su VWAP y sin caer >0.6% en 1 h.
    Crypto: BTC sin caer >1.2% en 1 h y cerca/sobre su VWAP de 24 h."""
    ref = MARKET_REF[market]
    b = get_bars_fn(ref, market)
    if len(b) < 14 or now - b[-1]["t"] > STALE_S:
        return {"ok": True, "txt": f"{ref}: sin datos (no se filtra)"}
    price = b[-1]["c"]
    chg = (price / b[-13]["c"] - 1) * 100
    if market == "stock":
        vw = session_vwap(b, tz)
        ok = (vw is None or price >= vw * 0.999) and chg > -0.6
    else:
        v = sum(x["v"] for x in b)
        vw = sum((x["h"] + x["l"] + x["c"]) / 3 * x["v"] for x in b) / v if v else None
        ok = (vw is None or price >= vw * 0.99) and chg > -1.8   # suavizado 14-dic (antes 0.995 / -1.2)
    pos = ("sobre" if price >= vw else "bajo") + f" VWAP {pfmt(vw)}" if vw else "VWAP sin dato"
    return {"ok": ok, "txt": f"{ref} {pfmt(price)} · {chg:+.1f}% 1h · {pos}"}


def evaluate_entry(w, bars, now, tz, mkt=None):
    """Devuelve (texto, datos) si hay ZONA DE ENTRADA, si no None."""
    if len(bars) < 30 or now - bars[-1]["t"] > STALE_S:
        return None
    if w["market"] == "stock" and not in_regular_session(bars[-1]["t"], tz):
        return None   # en acciones solo sesión regular (pre/post tiene poco volumen)
    price = bars[-1]["c"]
    if w.get("ref") and abs(price / w["ref"] - 1) > 0.25:
        w["bad"] = True   # los datos de velas no corresponden a este ticker
        return None
    done = bars[:-1]
    a = atr(done) or price * 0.005
    last = done[-1]

    # 1) Volumen relativo intradía (obligatorio)
    avg_v = sum(b["v"] for b in done[-23:-3]) / 20
    recent_v = max(b["v"] for b in done[-3:])
    rvol = recent_v / avg_v if avg_v else 0
    vol_ok = rvol >= RVOL_MIN

    # 2) Ruptura de estructura: cierre sobre el máximo de la última hora (12 velas)
    hi12 = max(b["h"] for b in done[-13:-1])
    bos = last["c"] > hi12

    # 3) VWAP (acciones: sesión de hoy; crypto: todas las velas ~25 h)
    if w["market"] == "stock":
        vw = session_vwap(done, tz)
    else:
        v = sum(b["v"] for b in done)
        vw = sum((b["h"] + b["l"] + b["c"]) / 3 * b["v"] for b in done) / v if v else None
    above_vwap = bool(vw) and price > vw
    extension = (price - vw) / a if vw else 0

    # 4) Barrido de liquidez + recuperación (últimas 6 velas)
    base_low = min(b["l"] for b in done[-30:-6])
    sweep_low = min(b["l"] for b in done[-6:])
    sweep = sweep_low < base_low and last["c"] > base_low

    # 5) Social temprano
    early = str(w.get("stage", "")).endswith("Temprano")

    checks = [("Volumen", vol_ok, f"{rvol:.1f}x en 5m" if avg_v else "sin dato"),
              ("Ruptura de estructura", bos, f"cerró sobre {pfmt(hi12)} (máx. 1h)"),
              ("Sobre VWAP", above_vwap, f"VWAP {pfmt(vw)}" if vw else "sin dato"),
              ("Barrido + recuperación", sweep, f"barrió {pfmt(base_low)} y recuperó"),
              ("Hype temprano", early, w.get("stage", "—"))]
    n = sum(ok for _, ok, _ in checks)
    if not vol_ok or n < 3 or extension > MAX_EXTENSION_ATR or price < (vw or 0) * 0.98:
        return None

    stop = min(sweep_low if sweep else min(b["l"] for b in done[-6:]), price - a)
    if (price - stop) / price > 0.12:
        stop = price * 0.88
    R = price - stop

    # Paso 3: multi-temporalidad, espacio hasta la resistencia y mercado general
    mtf = mtf_context(bars)
    pdh, pdl = prev_day_levels(done, tz, w["market"])
    lvl_name = "máx. de ayer" if w["market"] == "stock" else "máx. 24h"
    room = (pdh - price) / R if pdh and pdh > price else None
    if pdh and price >= pdh:
        room_txt, room_ok = f"rompió el {lvl_name} ({pfmt(pdh)})", True
    elif room is not None:
        room_ok = room >= 1.0
        room_txt = f"{lvl_name} {pfmt(pdh)} a {room:.1f}R"
    else:
        room_txt, room_ok = "sin dato", True
    mkt = mkt or {"ok": True, "txt": "sin dato"}
    block = None
    if not mkt["ok"]:
        block = "mercado en contra"
    elif mtf["trend_1h"] == "bajista" and w["market"] == "crypto":
        block = "tendencia 1H bajista"      # en acciones solo avisa (ajuste 14-dic)
    elif w["market"] == "stock" and mtf["struct_15m"] is False:
        block = "sin estructura 15m"        # en acciones es obligatoria (ajuste 14-dic)
    elif not room_ok:
        block = "resistencia muy cerca"
    mtf_checks = [("Tendencia 1H", mtf["trend_1h"] != "bajista", mtf["trend_txt"]),
                  ("Estructura 15m", bool(mtf["struct_15m"]), mtf["struct_txt"]),
                  ("Espacio hasta resistencia", room_ok, room_txt),
                  ("Mercado", mkt["ok"], mkt["txt"])]
    L = [f"🟢 <b>ZONA DE ENTRADA · ${w['sym']}</b> ({'acción' if w['market'] == 'stock' else 'crypto'})"
         + (" · ₿ seguimiento fijo" if w.get("src") == "fijo" else ""),
         f"Precio {pfmt(price)} · {n}/5 condiciones", ""]
    L += [f"{'✅' if ok else '▫️'} {name}: {info}" for name, ok, info in checks]
    L += ["", "📐 <b>Confirmación</b>"]
    icons = {"Tendencia 1H": {"alcista": "✅", "bajista": "⚠️"}.get(mtf["trend_1h"], "▫️")}
    L += [f"{icons.get(name, '✅' if ok else '⚠️')} {name}: {info}" for name, ok, info in mtf_checks]
    L += ["", f"🛡️ Stop sugerido {pfmt(stop)} (−{R / price * 100:.1f}%, bajo el último mínimo)",
          f"🎯 +1R {pfmt(price + R)} · +2R {pfmt(price + 2 * R)}", "{SIZE}"]
    if extension > 2.5:
        L.append(f"⚠️ Ya está {extension:.1f} ATR sobre el VWAP: mejor esperar un retroceso.")
    L += ["", "Si entras, regístrala para que la vigile:",
          f"<code>/compre {w['sym']} {price:.6g} {stop:.6g}</code>", "", DISCLAIMER]
    first = next((b for b in bars if datetime.fromtimestamp(b["t"], tz).date()
                  == datetime.fromtimestamp(bars[-1]["t"], tz).date()), bars[0])
    data = {"n": n, "rvol": round(rvol, 1), "precio": price, "stop": stop, "vwap": vw,
            "atr_sobre_vwap": round(extension, 1), "max_1h_roto": hi12,
            "cambio_hoy_pct": round((price / first["o"] - 1) * 100, 1) if first["o"] else None,
            "condiciones": {name: ok for name, ok, _ in checks + mtf_checks},
            "tendencia_1h": mtf["trend_1h"], "estructura_15m": mtf["struct_15m"],
            "resistencia": pdh, "espacio_R": round(room, 1) if room is not None else None,
            "mercado": mkt["txt"],
            "_levels": [(price + 2 * R, "+2R", "#2ecc71"), (price + R, "+1R", "#7bd88f"), (price, "Entrada", "#58a6ff"),
                        (stop, "Stop", "#ef5350"), (hi12, "Máx. 1h", "#a371f7"),
                        (pdh if pdh and abs(pdh / price - 1) < 0.15 else None,
                         "Máx. ayer" if w["market"] == "stock" else "Máx. 24h", "#f0883e")]}
    if block:
        data["bloqueo"] = block
        return None, data
    return "\n".join(L), data


VERDICT_ICON = {"Entrada válida": "✅", "Esperar": "⏸️", "Tarde": "⌛"}


def add_verdict(text, v, news=None):
    """Inserta el veredicto de Claude (y titulares) bajo la cabecera de la señal."""
    lines = text.split("\n")
    if v["veredicto"] == "Esperar":
        lines[0] = lines[0].replace("🟢 <b>ZONA DE ENTRADA", "🟡 <b>ZONA DE ENTRADA (esperar)")
    block = [f"🧠 <b>{VERDICT_ICON.get(v['veredicto'], '❓')} {v['veredicto']}</b>: {html_escape(v['razon'])}"]
    if v.get("plan"):
        block.append(f"📋 {html_escape(v['plan'])}")
    for n in (news or [])[:2]:
        block.append(f"📰 {html_escape(n['title'][:110])} <i>({html_escape(n.get('source', ''))})</i>")
    return "\n".join(lines[:2] + [""] + block + lines[2:])


def html_escape(t):
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def check_entries(st, send, tz, now=None, get_bars_fn=get_bars, judge=None):
    """judge(w, data) -> (veredicto dict o None, titulares). Si dice "Tarde" no se envía."""
    now = now or time.time()
    sent = late = 0
    if daily_halted(st, tz, now):
        log.info("Entradas en pausa por pérdida diaria máxima")
        return 0
    mkt_cache = {}
    blocked = 0
    for key, w in list(st.get("watch", {}).items()):
        if w.get("bad") or key in st.get("positions", {}) or now - w.get("last_entry", 0) < ENTRY_COOLDOWN \
                or now - w.get("last_block", 0) < BLOCK_RETRY:
            continue
        bars = get_bars_fn(w["sym"], w["market"])
        if w["market"] not in mkt_cache:
            mkt_cache[w["market"]] = market_context(w["market"], get_bars_fn, tz, now)
        res = evaluate_entry(w, bars, now, tz, mkt_cache[w["market"]])
        if res and res[0] is None:
            data = res[1]
            data.pop("_levels", None)
            w["last_block"] = int(now)
            blocked += 1
            journal_add(st, w, data, "Filtro: " + data["bloqueo"], False, now, tz=tz)   # se mide si el filtro acierta
            continue
        if res and res[0] and w["market"] == "crypto" and w["sym"] != "BTC":
            # Rug Gate (27-dic): seguridad del token en altcoins pequeñas; si falla, se bloquea y se mide
            try:
                rug_block, rug_txt = rug.check(w, st, now)
            except Exception as e:
                log.info("Rug Gate no disponible (%s)", type(e).__name__)
                rug_block, rug_txt = None, None
            if rug_block:
                data = res[1]
                data.pop("_levels", None)
                data["bloqueo"] = "rug gate"
                data["rug"] = rug_block
                w["last_block"] = int(now)
                blocked += 1
                journal_add(st, w, data, "Filtro: rug gate", False, now, tz=tz)
                continue
            if rug_txt:
                res = (res[0].replace("{SIZE}", rug_txt + "\n{SIZE}"), res[1])
        if res and w["market"] == "crypto" and w["sym"] != "BTC":
            bias = (st.get("flow") or {}).get("bias")
            if bias and now - bias["t"] < 3600:
                res[1]["btc_flujo"] = bias["txt"]
                res[1]["condiciones"]["BTC sin presión"] = not bias["against"]
                if bias["against"]:
                    # 28-dic: vuelve el bloqueo. Con el aviso (21 al 27-dic) las altcoins con BTC en contra
                    # ganaron 38 % frente a 50 % sin presión. Se sigue registrando para medirlo en /stats.
                    data = res[1]
                    data.pop("_levels", None)
                    data["bloqueo"] = "BTC en contra"
                    w["last_block"] = int(now)
                    blocked += 1
                    journal_add(st, w, data, "Filtro: BTC en contra", False, now, tz=tz)   # se mide si el filtro acierta
                    continue
                if res[0]:
                    res = (res[0].replace("{SIZE}", f"₿ Flujo BTC: {bias['txt']}" + (" ✅" if bias["favor"] else "")
                                          + "\n{SIZE}"), res[1])
        if res:
            text, data = res
            levels = data.pop("_levels", [])
            text = text.replace("{SIZE}", size_line(st, w["market"], data["precio"], data["stop"]))
            w["last_entry"] = int(now)
            v, news = None, None
            if judge:
                try:
                    v, news = judge(w, data)
                except Exception as e:
                    log.info("veredicto no disponible (%s)", type(e).__name__)
                    v, news = None, []
                if v and v["veredicto"] == "Entrada válida" and w["market"] == "stock" and data.get("n", 0) < 4:
                    # candado 21-dic: en acciones, con menos de 4/5 condiciones nunca es entrada válida
                    v = {**v, "veredicto": "Esperar",
                         "plan": (v.get("plan") or "") + " (Candado: en acciones se necesitan 4/5 condiciones.)"}
                if v and v["veredicto"] == "Tarde":
                    late += 1
                    journal_add(st, w, data, "Tarde", False, now, news=news, tz=tz)   # se registra para medir el filtro
                    continue   # Claude considera que ya llegó tarde: no molestar
                if v:
                    text = add_verdict(text, v, news)
            journal_add(st, w, data, v["veredicto"] if v else None, True, now,
                        news=news if judge else None, tz=tz)
            out = btc_route(send, w)
            mid = out(text)
            send_chart(out, bars, tz, f"${w['sym']} · zona de entrada (5m)", levels, reply_to=mid)
            sent += 1
    log.info("Entradas: %d vigiladas, %d señales, %d descartadas por tarde, %d bloqueadas por filtro",
             len(st.get("watch", {})), sent, late, blocked)
    return sent


def handle_watch_command(st, market, cmd, args, now=None):
    now = now or time.time()
    watch = st.setdefault("watch", {})
    if cmd == "lista":
        mine = [w for w in watch.values() if w["market"] == market and not w.get("bad")]
        if not mine:
            return "No hay tickers en vigilancia de entrada ahora. Agrega uno con <code>/vigilar GME</code>"
        mine.sort(key=lambda w: -(w.get("score") or 0))
        return "👀 <b>Vigilando entrada</b> (te aviso con 🟢 cuando se den las condiciones)\n\n" + "\n".join(
            f"• <b>${w['sym']}</b> · {w.get('stage', 'manual')}" + (f" · score {w['score']}" if w.get("score") else "")
            + (" · 📌" if w["src"] == "manual" else "") + (" · ₿ fijo" if w["src"] == "fijo" else "") for w in mine)
    if not args:
        return f"Ejemplo: <code>/{cmd} GME</code>"
    sym = args[0].upper().lstrip("$").replace("-USD", "")
    key = f"{market}:{sym}"
    if key in FIXED_WATCH:
        off = st.setdefault("fijo_off", [])
        if cmd == "vigilar":
            if key in off:
                off.remove(key)
            update_watchlist(st, [], now)
            return f"₿ Seguimiento fijo de ${sym} activado: lo vigilo siempre, aparte de las altcoins."
        if key not in off:
            off.append(key)
        watch.pop(key, None)
        return f"Listo, apagué el seguimiento fijo de ${sym}. Para volver a activarlo: <code>/vigilar {sym}</code>"
    if cmd == "vigilar":
        watch[key] = {"sym": sym, "market": market, "src": "manual", "added": int(now), "seen": int(now),
                      "stage": watch.get(key, {}).get("stage", "📌 manual"), "score": watch.get(key, {}).get("score")}
        return f"📌 Vigilo ${sym} durante 3 días y te aviso con 🟢 si aparece una zona de entrada."
    if watch.pop(key, None):
        return f"Listo, dejo de vigilar ${sym}."
    return f"${sym} no estaba en la lista. Mira /lista"



# ============================ DIARIO DE SEÑALES Y ESTADÍSTICAS ============================
JOURNAL_MAX = 3000   # 28-dic: antes 400 (con bloqueadas incluidas se llenaba en pocas semanas)
# Costo de ida y vuelta (comisión + spread) en % del precio, para medir como si fuera dinero real.
COST_PCT = {"stock": float(os.getenv("COSTO_PCT_ACCIONES") or 0.10),
            "crypto": float(os.getenv("COSTO_PCT_CRYPTO") or 0.25)}
WEEKLY_DIR = os.getenv("RESUMENES_DIR", "resumenes")   # resumen semanal legible en GitHub
COND_SHORT = {"Volumen": "Volumen", "Ruptura de estructura": "Ruptura", "Sobre VWAP": "VWAP",
              "Barrido + recuperación": "Barrido", "Hype temprano": "Hype temprano",
              "Estructura 15m": "Estructura 15m", "BTC sin presión": "BTC sin presión"}


def journal_add(st, w, data, verdict, sent, now, news=None, tz=None):
    j = st.setdefault("journal", [])
    etq = {}
    if etiquetas:
        try:
            from zoneinfo import ZoneInfo
            etq = etiquetas.tags(w, tz or ZoneInfo("America/New_York"), now, news)
        except Exception as e:
            log.info("etiquetas no disponibles (%s)", type(e).__name__)
    j.append({"sym": w["sym"], "market": w["market"], "ts": int(now), "entry": data["precio"],
              "stop": data["stop"], "R": data["precio"] - data["stop"], "n": data["n"],
              "cond": data.get("condiciones", {}), "rvol": data.get("rvol"),
              "ext": data.get("atr_sobre_vwap"), "stage": w.get("stage"), "score": w.get("score"),
              "verdict": verdict, "sent": sent, "res1": None, "hit2": False, "mfe": 0.0, "done": False,
              **({"etq": etq} if etq else {})})
    st["journal"] = j[-JOURNAL_MAX:]


def _expiry(j, tz):
    if j["market"] == "stock":
        d = datetime.fromtimestamp(j["ts"], tz)
        return int(d.replace(hour=16, minute=0, second=0, microsecond=0).timestamp())
    return j["ts"] + 24 * 3600


def resolve_signal(j, bars, now, tz):
    """Recalcula el resultado de una señal con las velas posteriores. Conservador: si en la misma
    vela se tocan stop y objetivo, cuenta como stop."""
    R = j["R"] or j["entry"] * 0.01
    exp = _expiry(j, tz)
    after = [b for b in bars if j["ts"] <= b["t"] < exp]
    res1, hit2, mfe = None, False, 0.0
    for b in after:
        mfe = max(mfe, (b["h"] - j["entry"]) / R)
        if b["l"] <= j["stop"]:
            if res1 is None:
                res1 = "loss"
            j.update(res1=res1, hit2=hit2, mfe=round(mfe, 2), done=True, r_close=None, stopped=True)
            return
        if res1 is None and b["h"] >= j["entry"] + R:
            res1 = "win"
        if b["h"] >= j["entry"] + 2 * R:
            j.update(res1=res1 or "win", hit2=True, mfe=round(mfe, 2), done=True)
            return
    j.update(res1=res1, hit2=hit2, mfe=round(mfe, 2))
    if now >= exp:
        last = after[-1]["c"] if after else j["entry"]
        j["r_last"] = round((last - j["entry"]) / R, 2)   # cierre al vencer (para medir la salida a +2R)
        if j["res1"] is None:
            j["res1"] = "flat"
            j["r_close"] = round((last - j["entry"]) / R, 2)
        j["done"] = True


def check_journal(st, send, tz, now=None, get_bars_fn=get_bars):
    """Actualiza los resultados de las señales abiertas y envía el resumen semanal (domingo 6 pm NY)."""
    now = now or time.time()
    cache = {}
    pending = [j for j in st.get("journal", []) if not j.get("done") and now - j["ts"] < 3 * 86400]
    for j in pending:
        k = (j["sym"], j["market"])
        if k not in cache:
            cache[k] = get_bars_fn(*k)
        if cache[k]:
            resolve_signal(j, cache[k], now, tz)
        elif now - j["ts"] > 2 * 86400:
            j["done"] = True   # sin datos: se descarta
    local = datetime.fromtimestamp(now, tz)
    tag = local.strftime("%G-W%V")
    if local.weekday() == 6 and local.hour >= 18 and st.get("last_weekly") != tag:
        st["last_weekly"] = tag
        for mk in ("stock", "crypto"):
            send[mk](stats_text(st, mk, days=7, weekly=True))
            try:
                save_weekly_file(st, mk, local, now)
            except Exception as e:
                log.info("no se pudo guardar el resumen en archivo (%s)", type(e).__name__)
    log.info("Diario: %d señales abiertas revisadas", len(pending))


def save_weekly_file(st, market, local, now):
    """Guarda el resumen semanal en texto plano (resumenes/AAAA-MM-DD-acciones.txt) para leerlo en GitHub.
    El repositorio es público: no incluye tus operaciones ni tu acumulación, solo las estadísticas de señales."""
    import html as _h
    text = stats_text(st, market, days=7, weekly=True, now=now, public=True)
    text = _h.unescape(re.sub(r"<[^>]+>", "", text))
    os.makedirs(WEEKLY_DIR, exist_ok=True)
    name = f"{local.strftime('%Y-%m-%d')}-{'acciones' if market == 'stock' else 'crypto'}.txt"
    with open(os.path.join(WEEKLY_DIR, name), "w", encoding="utf-8") as fh:
        fh.write(text.strip() + "\n")


def _cost_r(j):
    """Costo de ida y vuelta medido en R (comisión + spread sobre la distancia al stop)."""
    R = j.get("R") or j["entry"] * 0.01
    return COST_PCT.get(j["market"], 0) / 100 * j["entry"] / R if R > 0 else 0.0


def _exit2_r(j):
    """Resultado si se hubiera salido en +2R (sin mover el stop), o al vencer."""
    if j.get("hit2"):
        return 2.0
    if j["res1"] == "loss" or j.get("stopped"):
        return -1.0
    if j["res1"] == "flat":
        return j.get("r_close") or 0.0
    if "r_last" in j:
        return j["r_last"]
    if "r_close" in j:          # señales viejas: llegó a +1R y después tocó el stop
        return -1.0
    return 0.0                  # señales viejas que vencieron sin dato de cierre


def _wr(items):
    w = sum(1 for j in items if j["res1"] == "win")
    l = sum(1 for j in items if j["res1"] == "loss")
    return (f"{w / (w + l) * 100:.0f}%" if w + l else "—"), w + l


def _exp_r(items):
    if not items:
        return 0.0
    tot = sum(1 if j["res1"] == "win" else -1 if j["res1"] == "loss" else (j.get("r_close") or 0) for j in items)
    return tot / len(items)


def stats_text(st, market, days=None, weekly=False, now=None, public=False):
    now = now or time.time()
    js = [j for j in st.get("journal", []) if j["market"] == market and j.get("res1")
          and (days is None or now - j["ts"] < days * 86400)]
    title = ("📅 <b>Resumen semanal del radar</b>" if weekly else "📊 <b>Estadísticas del radar</b>") + \
        f" ({'acciones' if market == 'stock' else 'crypto'}{', últimos ' + str(days) + ' días' if days else ''})"
    open_n = sum(1 for j in st.get("journal", []) if j["market"] == market and not j.get("res1"))
    if not js:
        extra = ""
        if market == "crypto":
            try:
                import flow
                extra = "\n".join(flow.stats_lines(st, days, now))
            except Exception as e:
                log.info("estadísticas de flujo no disponibles (%s)", type(e).__name__)
        return (f"{title}\n\nAún no hay señales con resultado"
                + (f" ({open_n} en seguimiento)." if open_n else ".")
                + "\nCada 🟢 queda registrada y compruebo si llega a +1R antes que al stop." + extra)
    sent = [j for j in js if j.get("sent")]
    wr, nn = _wr(sent)
    rows = [("Señales enviadas", f"{len(sent)}"),
            ("Ganan (+1R antes del stop)", f"{wr}"),
            ("Llegan a +2R", f"{sum(j['hit2'] for j in sent) / len(sent) * 100:.0f}%" if sent else "—"),
            ("Esperanza por señal", f"{_exp_r(sent):+.2f}R" if sent else "—")]
    if sent:
        cost = sum(_cost_r(j) for j in sent) / len(sent)
        rows.append(("Esperanza con costos", f"{_exp_r(sent) - cost:+.2f}R"))
        fin = [j for j in sent if j.get("done")]
        if fin:
            ex2 = sum(_exit2_r(j) - _cost_r(j) for j in fin) / len(fin)
            rows.append(("Salida a +2R, con costos", f"{ex2:+.2f}R"))
    L = [title, "", "<pre>" + "\n".join(f"{a:<27}{b:>7}" for a, b in rows) + "</pre>"]

    groups = [("✅ Entrada válida", [j for j in js if j.get("verdict") == "Entrada válida"]),
              ("⏸️ Esperar", [j for j in js if j.get("verdict") == "Esperar"]),
              ("⌛ Tarde (no enviadas)", [j for j in js if j.get("verdict") == "Tarde"]),
              ("🚫 Mercado en contra", [j for j in js if j.get("verdict") == "Filtro: mercado en contra"]),
              ("🚫 Tendencia 1H bajista", [j for j in js if j.get("verdict") == "Filtro: tendencia 1H bajista"]),
              ("🚫 Resistencia cerca", [j for j in js if j.get("verdict") == "Filtro: resistencia muy cerca"]),
              ("🚫 Sin estructura 15m", [j for j in js if j.get("verdict") == "Filtro: sin estructura 15m"]),
              ("🚫 Rug Gate", [j for j in js if j.get("verdict") == "Filtro: rug gate"]),
              ("🚫 BTC en contra", [j for j in js if j.get("verdict") == "Filtro: BTC en contra"]),
              ("Sin veredicto", [j for j in js if not j.get("verdict")])]
    g = [(name, *_wr(items)) for name, items in groups if items]
    if g:
        L += ["🧠 <b>Según el veredicto de Claude y los filtros</b>",
              "<pre>" + "\n".join(f"{n:<24}{w:>5} ({c})" for n, w, c in g) + "</pre>"]
    conds = []
    for full, short in COND_SHORT.items():
        if full == "Volumen":
            continue
        con = [j for j in sent if j["cond"].get(full)]
        sin = [j for j in sent if not j["cond"].get(full)]
        if con:
            conds.append((short, _wr(con)[0], _wr(sin)[0]))
    if conds:
        L += ["🔎 <b>Por condición</b> (con / sin)",
              "<pre>" + "\n".join(f"{s:<15}{a:>5} / {b:>4}" for s, a, b in conds) + "</pre>"]
    byn = [(k, *_wr([j for j in sent if j["n"] == k])) for k in (3, 4, 5)]
    byn = [x for x in byn if x[2]]
    if byn:
        L.append("🎯 Por nº de condiciones: " + " · ".join(f"{k}/5 → {w} ({c})" for k, w, c in byn))
    if market == "crypto" and sent:
        split = [("₿ BTC", [j for j in sent if j["sym"] == "BTC"]), ("Altcoins", [j for j in sent if j["sym"] != "BTC"])]
        rows2 = [f"{n:<10}{len(x):>3} señ · {_wr(x)[0]:>5} · {_exp_r(x):+.2f}R" for n, x in split if x]
        L += ["₿ <b>BTC aparte vs altcoins</b>", "<pre>" + "\n".join(rows2) + "</pre>"]
    if etiquetas:
        try:
            eg = etiquetas.groups(js, market)
        except Exception as e:
            log.info("grupos de etiquetas no disponibles (%s)", type(e).__name__)
            eg = []
        if eg:
            L.append("🏷️ <b>Etiquetas</b> (solo medición, todas las señales con resultado)")
            for t, rows3 in eg:
                L.append(f"<pre>{t}\n" + "\n".join(f"{n:<20}{len(x):>3} señ · {_wr(x)[0]:>5} · {_exp_r(x):+.2f}R"
                                                   for n, x in rows3) + "</pre>")
    closed = [c for c in st.get("closed", []) if c.get("market") == market
              and (days is None or now - c["ts"] < days * 86400)]
    if closed and not public:
        wins = sum(1 for c in closed if c["r"] > 0)
        L.append(f"\n💼 <b>Tus operaciones</b>: {len(closed)} · ganadoras {wins / len(closed) * 100:.0f}% · "
                 f"total {sum(c['r'] for c in closed):+.1f}R")
    if market == "crypto":
        try:
            import flow
            L += flow.stats_lines(st, days, now)
        except Exception as e:
            log.info("estadísticas de flujo no disponibles (%s)", type(e).__name__)
    if len(sent) < 20:
        L.append(f"\n<i>Muestra pequeña ({len(sent)} señales): con menos de 20 los porcentajes aún engañan.</i>")
    if open_n:
        L.append(f"<i>{open_n} señales siguen en seguimiento.</i>")
    return "\n".join(L)

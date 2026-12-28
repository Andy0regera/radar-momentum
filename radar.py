#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RADAR DE MOMENTUM SOCIAL — Fase 1
=================================
Detecta acciones y criptos donde la atención de la comunidad se está
acelerando y lo confirma con datos de mercado. Envía alertas a Telegram.

Fuentes (todas gratis):
  - ApeWisdom  : menciones en Reddit (WallStreetBets, r/stocks, r/CryptoCurrency...) y 4chan
  - StockTwits : símbolos en tendencia
  - CoinGecko  : criptos en tendencia + precio, volumen y capitalización
  - yfinance   : precio y volumen relativo de acciones

Uso:
  python radar.py --once     # una pasada (GitHub Actions)
  python radar.py            # bucle continuo cada INTERVAL_MIN minutos (servidor)
  python radar.py --demo     # prueba con datos ficticios, imprime en pantalla
  python radar.py --loop 55 --commit   # GitHub Actions: comandos cada 1 min, posiciones cada 5,
                                       # escaneo completo cada SCAN_EVERY_MIN; guarda estado cifrado
"""
import argparse
import base64
import hashlib
import html
import json
import logging
import math
import os
import subprocess
import time
import urllib.parse
import zlib
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import requests

import positions as pos
import flow

log = logging.getLogger("radar")

# ============================ CONFIGURACIÓN ============================
# Todo se puede cambiar con variables de entorno sin tocar el código.
ALERT_THRESHOLD = int(os.getenv("ALERT_THRESHOLD", 65))   # score mínimo para alertar (acciones)
ALERT_THRESHOLD_CRYPTO = int(os.getenv("ALERT_THRESHOLD_CRYPTO", 50))  # crypto: menos conversación en Reddit
MIN_MENTIONS = int(os.getenv("MIN_MENTIONS", 15))         # menciones mínimas en 24h (acciones)
MIN_MENTIONS_CRYPTO = int(os.getenv("MIN_MENTIONS_CRYPTO", 5))  # crypto tiene menos volumen en Reddit
DAMPING = 10   # amortigua el "x veces" cuando hay pocas menciones (2→17 ya no cuenta como x8)

# Jerga y palabras que nunca son tickers reales en este contexto
BLOCKED = set("""DD DTE YOLO CEO CFO USA IPO EPS ATH ATL FOMO FUD GDP CPI PPI FED FOMC SEC FDA IRS
IMO LOL WSB OTM ITM ATM EOD TLDR NFA HODL MOON APE APES RIP DCA ROI PNL USD EUR CAD GBP JPY AUD
AI EV BIG CAN ARE ANY NEW ONE TWO SEE GO OR BE CASH PLAY RUN REAL BEST GOOD NICE KEY BRO""".split())
# Palabras que SÍ son tickers reales, pero solo se aceptan si StockTwits confirma que están en tendencia
AMBIGUOUS = set("""ON NOW OPEN IT ALL ET SO AM HE HR IP PR PS CD ES EU UP LOT JUST FOR YOU OG GOAT
LINK MAGA CIA FAST LOVE WELL""".split())
# ETFs e índices: no son jugadas de momentum social
ETFS = set("""SPY QQQ QQQM VOO VTI VT IWM DIA SPLG TQQQ SQQQ SOXL SOXS SOXX SMH TLT SGOV SCHD JEPI
JEPQ UVXY VXX GLD SLV ARKK XLF XLE XLK XBI KRE SPXL SPXS SPXU UPRO TNA TZA LABU LABD NVDL TSLL
BITO IBIT FBTC VUG VGT BND HYG USO EEM EFA""".split())
# Stablecoins: no se mueven por hype
STABLES = set("USDT USDC DAI FDUSD USDE TUSD PYUSD USDS BUSD USD1 RLUSD USDG USDD GHO FRAX LUSD EURC XAUT PAXG".split())
# Clases distintas de la misma empresa: se juntan en una sola
SAME_COMPANY = {"GOOG": "GOOGL", "BRK.A": "BRK.B", "BRK-A": "BRK.B", "FOX": "FOXA", "NWS": "NWSA", "UA": "UAA"}
COOLDOWN_H = float(os.getenv("COOLDOWN_H", 24))           # horas antes de repetir alerta del mismo ticker
MAX_ALERTS_PER_RUN = int(os.getenv("MAX_ALERTS_PER_RUN", 4))
INTERVAL_MIN = int(os.getenv("INTERVAL_MIN", 30))         # solo para modo bucle
DIGEST_HOURS = [int(h) for h in os.getenv("DIGEST_HOURS", "9,16").split(",") if h.strip()]
MAX_STOCK_LOOKUPS = 25                                    # consultas a yfinance por pasada
STATE_FILE = os.getenv("STATE_FILE", "state.json")       # sin cifrar (solo pruebas locales)
STATE_ENC = os.getenv("STATE_ENC", "state.enc")           # cifrado (repositorio público)
SCAN_EVERY_MIN = int(os.getenv("SCAN_EVERY_MIN", 30))     # escaneo social completo
POS_EVERY_MIN = int(os.getenv("POS_EVERY_MIN", 5))        # revisión de posiciones
FLOW_EVERY_MIN = int(os.getenv("FLOW_EVERY_MIN", 3))      # flujo de dinero de BTC (avisa con cada vela de 15m)
TZ = ZoneInfo("America/New_York")

UA = {"User-Agent": "Mozilla/5.0 (radar-momentum/0.2)"}

# Fase 2: noticias + resumen con IA (Claude). Sin ANTHROPIC_API_KEY solo se muestran titulares.
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5")
# Reglas del veredicto validadas con el diario de señales (21-dic). Acciones: además hay candado en positions.py.
RULE_STOCK = ("REGLA PARA ACCIONES (validada con el diario de señales): responde \"Entrada válida\" solo si hay "
              "al menos 4 de 5 condiciones (n >= 4), estructura_15m = true y el precio a menos de 2.5 ATR del VWAP; "
              "no exijas noticia ni hype temprano. Con n = 3 responde \"Esperar\" e indica qué condición falta.\n")
# 27-dic: se volvió a la regla del 14-dic (la del 21-dic dio 39% en "Entrada válida" vs 53% en "Esperar")
RULE_CRYPTO = ("REGLA PARA CRYPTO: responde \"Entrada válida\" solo si se cumplen a la vez hype temprano, "
               "estructura_15m = true y al menos 4 de 5 condiciones (n >= 4), con el precio a menos de 2.5 ATR del "
               "VWAP; en ese caso no exijas noticia. Si falta cualquiera de esos puntos responde \"Esperar\".\n")
NEWS_MAX = 5            # titulares que se le pasan a la IA
NEWS_SHOW = 3           # titulares que se muestran en la alerta
NEWS_MAX_AGE_H = 48     # solo noticias recientes


# ============================ FUENTES DE DATOS ============================
class Sources:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update(UA)
        self.status = {}  # diagnóstico por fuente

    def _get(self, name, url, **kw):
        try:
            r = self.s.get(url, timeout=20, **kw)
            r.raise_for_status()
            self.status[name] = "OK"
            return r.json()
        except Exception as e:
            self.status[name] = f"ERROR: {type(e).__name__} {str(e)[:80]}"
            log.warning("%s falló: %s", name, e)
            return None

    def apewisdom(self, flt):
        """flt: 'all-stocks' o 'all-crypto'. Devuelve lista de dicts."""
        data = self._get(f"ApeWisdom {flt}", f"https://apewisdom.io/api/v1.0/filter/{flt}/page/1")
        return (data or {}).get("results", [])

    def stocktwits_trending(self):
        data = self._get("StockTwits", "https://api.stocktwits.com/api/2/trending/symbols.json")
        stocks, cryptos = set(), set()
        for s in (data or {}).get("symbols", []):
            sym = str(s.get("symbol", "")).upper()
            if sym.endswith(".X"):
                cryptos.add(sym[:-2])
            elif sym:
                stocks.add(sym)
        return stocks, cryptos

    def coingecko(self):
        base = "https://api.coingecko.com/api/v3"
        headers = {}
        if os.getenv("COINGECKO_API_KEY"):
            headers["x-cg-demo-api-key"] = os.getenv("COINGECKO_API_KEY")
        markets, trending, ids = {}, [], []   # trending en orden (1 = más buscada)

        data = self._get("CoinGecko trending", f"{base}/search/trending", headers=headers)
        for c in (data or {}).get("coins", []):
            item = c.get("item", {})
            trending.append(str(item.get("symbol", "")).upper())
            ids.append(item.get("id"))

        params = {"vs_currency": "usd", "order": "market_cap_desc", "per_page": 250,
                  "page": 1, "price_change_percentage": "1h,24h"}

        def add(rows):
            for c in rows or []:
                sym = str(c.get("symbol", "")).upper()
                if sym in markets:  # símbolo repetido: se queda el de mayor capitalización
                    continue
                markets[sym] = {
                    "id": c.get("id"),
                    "name": c.get("name"),
                    "price": c.get("current_price") or 0,
                    "mcap": c.get("market_cap") or 0,
                    "vol": c.get("total_volume") or 0,
                    "chg24": c.get("price_change_percentage_24h") or 0,
                    "chg1h": c.get("price_change_percentage_1h_in_currency") or 0,
                }

        add(self._get("CoinGecko markets", f"{base}/coins/markets", params=params, headers=headers))
        if ids:
            add(self._get("CoinGecko markets (trending)", f"{base}/coins/markets",
                          params={**params, "ids": ",".join(i for i in ids if i)}, headers=headers))
        return markets, trending

    def news(self, c):
        """Titulares recientes (Google News RSS, gratis y sin clave)."""
        name = str(c.get("name") or "").strip()
        if c["market"] == "stock":
            q = f'"{c["sym"]}" stock' + (f' OR "{name}"' if name and len(name) > 3 else "")
        else:
            q = f'"{name}" crypto' if name else f'"{c["sym"]}" crypto'
        url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote(q + " when:2d")
               + "&hl=en-US&gl=US&ceid=US:en")
        items = []
        try:
            r = self.s.get(url, timeout=15)
            r.raise_for_status()
            now = datetime.now(timezone.utc)
            for it in ET.fromstring(r.content).iter("item"):
                title = (it.findtext("title") or "").strip()
                src = (it.findtext("source") or "").strip()
                if src and title.endswith(" - " + src):
                    title = title[: -len(" - " + src)]
                try:
                    age_h = (now - parsedate_to_datetime(it.findtext("pubDate"))).total_seconds() / 3600
                except Exception:
                    age_h = None
                if age_h is not None and age_h > NEWS_MAX_AGE_H:
                    continue
                items.append({"title": title, "source": src, "age_h": age_h,
                              "link": (it.findtext("link") or "").strip()})
                if len(items) >= NEWS_MAX:
                    break
            self.status["Google News"] = "OK"
        except Exception as e:
            self.status["Google News"] = f"ERROR: {type(e).__name__}"
            log.info("news %s: %s", c["sym"], e)
        return items

    def entry_verdict(self, w, data, news):
        """Veredicto de Claude sobre una señal de entrada: dict {veredicto, razon, plan} o None."""
        if not os.getenv("ANTHROPIC_API_KEY"):
            return None
        system = (
            "Eres un trader profesional que revisa señales de entrada de un radar de momentum para un day trader "
            "hispanohablante que usa Smart Money Concepts. Recibes el checklist técnico de velas de 5 minutos, "
            "el contexto social y los titulares recientes. Decide UNA opción:\n"
            "- \"Entrada válida\": volumen real + estructura confirmada, precio no muy estirado sobre el VWAP "
            "(< 2.5 ATR) y hay un catalizador creíble o hype en etapa temprana.\n"
            + (RULE_STOCK if w["market"] == "stock" else RULE_CRYPTO) +
            "Ten en cuenta la confirmación multi-temporalidad del técnico: tendencia_1h, estructura_15m, "
            "espacio_R hasta la resistencia (máx. de ayer o de 24 h) y el estado del mercado (QQQ o BTC).\n"
            "- \"Esperar\": la idea es buena pero falta algo (precio estirado, sin catalizador claro, noticia dudosa "
            "o contradictoria); di qué nivel o confirmación esperar (retroceso al VWAP o al máximo roto).\n"
            "- \"Tarde\": el movimiento ya ocurrió (subida grande hoy, noticia vieja ya descontada, hype avanzado).\n"
            "Usa SOLO los datos dados, no inventes noticias ni cifras. No digas compra/vende ni des consejo financiero. "
            'Responde SOLO con JSON: {"veredicto": "Entrada válida"|"Esperar"|"Tarde", '
            '"razon": "1 frase", "plan": "1 frase: qué confirmar o dónde se invalida"}'
        )
        payload = {"ticker": w["sym"], "tipo": "acción" if w["market"] == "stock" else "crypto",
                   "nombre": w.get("name"), "etapa_social": w.get("stage"), "score_radar": w.get("score"),
                   "tecnico": data,
                   "titulares": [{"titulo": n["title"], "fuente": n["source"],
                                  "horas": round(n["age_h"]) if n["age_h"] is not None else None} for n in news]}
        text = self._claude(system, payload, 400)
        if not text:
            return None
        t = text.strip()
        i, j = t.find("{"), t.rfind("}")
        try:
            d = json.loads(t[i:j + 1])
        except (ValueError, TypeError):
            return None
        v = str(d.get("veredicto", "")).strip()
        if v not in ("Entrada válida", "Esperar", "Tarde"):
            return None
        return {"veredicto": v, "razon": str(d.get("razon", ""))[:300], "plan": str(d.get("plan", ""))[:250]}

    def _claude(self, system, payload, max_tokens):
        try:
            r = requests.post("https://api.anthropic.com/v1/messages", timeout=40, headers={
                "x-api-key": os.getenv("ANTHROPIC_API_KEY"), "anthropic-version": "2023-06-01",
                "content-type": "application/json"},
                json={"model": ANTHROPIC_MODEL, "max_tokens": max_tokens, "system": system,
                      "thinking": {"type": "disabled"},
                      "messages": [{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]})
            if not r.ok:
                self.status["Claude"] = f"ERROR {r.status_code}"
                log.warning("Claude %s: %s", r.status_code, r.text[:200])
                return None
            text = "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
            self.status["Claude"] = "OK" if text.strip() else "VACÍO"
            return text
        except Exception as e:
            self.status["Claude"] = f"ERROR: {type(e).__name__}"
            return None

    def ai_summary(self, c, news):
        """Resumen en español con Claude. Devuelve dict o None si no hay clave o falla."""
        key = os.getenv("ANTHROPIC_API_KEY")
        if not key:
            return None
        m = c.get("m") or {}
        datos = {
            "ticker": c["sym"], "tipo": "acción" if c["market"] == "stock" else "crypto",
            "nombre": c.get("name"), "etapa": c["stage"], "score": c["score"],
            "menciones_24h": c["mentions"], "menciones_ayer": c["row"].get("mentions_24h_ago"),
            "fuente_social": "CoinGecko trending" if c["row"].get("source") == "cg_trending" else "Reddit/4chan",
            "stocktwits_trending": c.get("st"), "mercado": {k: m.get(k) for k in
                ("price", "chg", "rvol", "chg1h", "chg24", "mcap", "turnover") if k in m},
            "banderas_riesgo": c["flags"],
            "titulares": [{"titulo": n["title"], "fuente": n["source"],
                           "horas": round(n["age_h"]) if n["age_h"] is not None else None} for n in news],
        }
        system = (
            "Eres analista de un radar de momentum para un day trader hispanohablante. "
            "Con los datos y titulares que recibes explica en español claro POR QUÉ se habla de este ticker. "
            "Usa SOLO la información dada; si los titulares no explican el movimiento, dilo. No inventes cifras ni noticias. "
            "No des consejo financiero ni digas compra/vende. Responde SOLO con JSON válido: "
            '{"causa": "Resultados"|"Noticia"|"Hype"|"Pánico"|"Sin causa clara", '
            '"resumen": "máx. 2 frases", "ojo": "1 frase con el principal riesgo o lo que hay que confirmar"}'
        )
        try:
            r = requests.post("https://api.anthropic.com/v1/messages", timeout=40, headers={
                "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                json={"model": ANTHROPIC_MODEL, "max_tokens": 800, "system": system,
                      "thinking": {"type": "disabled"},
                      "messages": [{"role": "user", "content": json.dumps(datos, ensure_ascii=False)}]})
            if not r.ok:
                self.status["Claude"] = f"ERROR {r.status_code}: {r.text[:120]}"
                log.warning("Claude %s: %s", r.status_code, r.text[:300])
                return None
            body = r.json()
            text = "".join(b.get("text", "") for b in body.get("content", []) if b.get("type") == "text")
            if not text.strip():
                tipos = [b.get("type") for b in body.get("content", [])]
                self.status["Claude"] = f"VACÍO stop={body.get('stop_reason')} bloques={tipos}"
                log.warning("Claude sin texto: %s", json.dumps(body)[:400])
                return None
            self.status["Claude"] = "OK"
            return parse_ai(text)
        except Exception as e:
            self.status["Claude"] = f"ERROR: {type(e).__name__}"
            log.warning("Claude: %s", e)
            return None

    def stock_metrics(self, sym):
        try:
            import yfinance as yf
            h = yf.Ticker(sym).history(period="1mo", interval="1d", auto_adjust=False)
            if h is None or len(h) < 6:
                return None
            price, prev = float(h["Close"].iloc[-1]), float(h["Close"].iloc[-2])
            vol_today = float(h["Volume"].iloc[-1])
            avg = float(h["Volume"].iloc[-21:-1].mean())
            return {"price": price, "chg": (price / prev - 1) * 100 if prev else 0,
                    "rvol": vol_today / avg if avg else 0}
        except Exception as e:
            log.info("yfinance %s: %s", sym, e)
            return None


# ============================ ESTADO (memoria entre pasadas) ============================
def _fernet():
    """Clave de cifrado derivada del token del bot (secreto de GitHub): nadie más puede leer el estado."""
    secret = os.getenv("TELEGRAM_TOKEN_STOCKS") or os.getenv("TELEGRAM_TOKEN")
    if not secret:
        return None
    from cryptography.fernet import Fernet
    key = base64.urlsafe_b64encode(hashlib.sha256(b"radar-momentum-state|" + secret.encode()).digest())
    return Fernet(key)


def load_state():
    st, f = None, _fernet()
    if f and os.path.exists(STATE_ENC):
        try:
            with open(STATE_ENC, "rb") as fh:
                raw = f.decrypt(fh.read())
                if raw[:1] != b"{":          # 28-dic: el estado se guarda comprimido (más chico en el repo)
                    raw = zlib.decompress(raw)
                st = json.loads(raw)
        except Exception as e:
            log.error("No se pudo descifrar el estado (%s): empiezo de cero", type(e).__name__)
    if st is None:
        try:
            with open(STATE_FILE, encoding="utf-8") as fh:
                st = json.load(fh)
        except (FileNotFoundError, json.JSONDecodeError):
            st = {}
    st.setdefault("runs", 0)
    st.setdefault("tickers", {})   # "stock:GME" -> {last_mentions, last_ts, last_alert, last_alert_score}
    st.setdefault("last_digest", "")
    return st


def save_state(st):
    # Limpia tickers sin actividad en 7 días
    now = time.time()
    st["tickers"] = {k: v for k, v in st["tickers"].items()
                     if now - max(v.get("last_ts", 0), v.get("last_alert", 0)) < 7 * 86400}
    data = json.dumps(st, indent=1, sort_keys=True, ensure_ascii=False)
    f = _fernet()
    if f:
        with open(STATE_ENC, "wb") as fh:
            fh.write(f.encrypt(zlib.compress(data.encode(), 9)))
        if os.path.exists(STATE_FILE):
            os.remove(STATE_FILE)   # el estado sin cifrar ya no se guarda en el repositorio
    else:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            fh.write(data)


# ============================ SCORING ============================
def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def social_prescore(row):
    """Puntaje social rápido (0-50) para decidir qué candidatos revisar a fondo."""
    m = num(row.get("mentions")) or 0
    m24 = num(row.get("mentions_24h_ago")) or 0
    ratio = (m + DAMPING) / (m24 + DAMPING)
    s_acc = min(35.0, 35 * math.log2(ratio) / 3) if ratio > 1 else 0.0   # x8 = máximo
    rank, rank24 = num(row.get("rank")), num(row.get("rank_24h_ago"))
    if rank24 is None:
        s_rank = 15.0 if (rank or 999) <= 50 else 5.0                     # ticker nuevo en el ranking
    else:
        s_rank = min(15.0, max(0.0, (rank24 - (rank or rank24)) * 0.5))
    return s_acc, s_rank, ratio


def score(c):
    flags = []
    s_acc, s_rank, ratio = social_prescore(c["row"])
    c["ratio"] = ratio

    # Aceleración intradía (vs la pasada anterior del radar)
    prev = c.get("prev_mentions")
    c["delta"] = None
    if prev:
        c["delta"] = c["mentions"] - prev
        if c["delta"] > 0.2 * prev:
            s_acc = min(35.0, s_acc + 5)

    m = c.get("m")
    move = 0.0
    if c["market"] == "stock":
        s_x = 15 if c["st"] else 0
        if m:
            rvol, chg = m["rvol"], m["chg"]
            s_mkt = (min(20, (rvol - 1) * 10) if rvol > 1 else 0) + (min(15, chg * 1.5) if chg > 0 else 0)
            move = chg
            if m["price"] < 1:
                flags.append("Penny stock (<$1): muy fácil de manipular")
            if chg > 15:
                flags.append(f"Ya subió {chg:.0f}% hoy: riesgo de llegar tarde")
        else:
            s_mkt = 0
            flags.append("Sin datos de mercado: confirma precio y volumen tú mismo")
    else:
        s_x = (7 if c["st"] else 0) + (8 if c["cgt"] else 0)
        if m:
            turnover = m["vol"] / m["mcap"] if m["mcap"] else 0
            m["turnover"] = turnover
            s_mkt = min(20, turnover * 50) + (min(15, m["chg1h"] * 3) if m["chg1h"] > 0 else 0)
            move = m["chg24"]
            if m["mcap"] and m["mcap"] < 50e6:
                flags.append("Capitalización < $50M: liquidez baja, riesgo de rug pull")
            if m["chg24"] > 30:
                flags.append(f"Ya subió {m['chg24']:.0f}% en 24h: riesgo de llegar tarde")
        else:
            s_mkt = 0
            flags.append("No está en CoinGecko top: token pequeño o nuevo, máximo riesgo")

    # Anti-spam: muchas menciones con pocos votos = posible bots
    upv = num(c["row"].get("upvotes")) or 0
    penalty = 0
    if c["mentions"] >= 30 and upv < c["mentions"] * 0.5:
        flags.append("Muchas menciones con poca interacción: posible spam/bots")
        penalty = 10

    # Cada bandera de riesgo resta; llegar tarde resta más (no queremos ser la liquidez de salida)
    for f in flags:
        penalty += 15 if "tarde" in f else 8
    total = int(max(0, min(100, round(s_acc + s_rank + s_x + s_mkt - penalty))))
    if move < -3 and ratio >= 3:
        stage = "😨 Pánico"   # mucha conversación con el precio bajando: miedo, no hype
    elif move < -5:
        stage = "🔻 Cayendo"
    elif move < 5:
        stage = "🟢 Temprano"
    elif move <= 25:
        stage = "🟡 En marcha"
    else:
        stage = "🔴 Avanzado"
    risk = "Alto" if (len(flags) >= 2 or move > 40) else ("Medio" if flags else "Normal")
    c.update(score=total, flags=flags, stage=stage, risk=risk,
             parts={"social": round(s_acc + s_rank), "cruce": s_x, "mercado": round(s_mkt)})
    return c


# ============================ MENSAJES ============================
def money(x):
    if x >= 1e9:
        return f"${x / 1e9:.1f}B"
    if x >= 1e6:
        return f"${x / 1e6:.0f}M"
    return f"${x:,.0f}"


def price_fmt(p):
    return f"${p:,.2f}" if p >= 1 else "$" + f"{p:.10f}".rstrip("0")


CAUSA_ICON = {"Resultados": "📊", "Noticia": "📰", "Hype": "🔥", "Pánico": "😨", "Sin causa clara": "❓"}


def parse_ai(text):
    """Extrae el JSON de la respuesta de la IA; si no es JSON, usa el texto tal cual."""
    t = text.strip()
    i, j = t.find("{"), t.rfind("}")
    if i != -1 and j > i:
        try:
            d = json.loads(t[i:j + 1])
            causa = str(d.get("causa", "Sin causa clara"))
            if causa not in CAUSA_ICON:
                causa = "Sin causa clara"
            return {"causa": causa, "resumen": str(d.get("resumen", ""))[:400],
                    "ojo": str(d.get("ojo", ""))[:250]}
        except (ValueError, AttributeError):
            pass
    return {"causa": "Sin causa clara", "resumen": t[:400], "ojo": ""} if t else None


def fmt_age(h):
    if h is None:
        return ""
    return f"hace {max(1, round(h))}h" if h < 24 else f"hace {round(h / 24)}d"


def format_context(c):
    """Bloque de Fase 2: por qué se mueve (IA) + titulares."""
    e = html.escape
    L = []
    ai, news = c.get("ai"), c.get("news") or []
    if ai:
        L += ["", f"🧠 <b>Por qué se mueve:</b> {CAUSA_ICON.get(ai['causa'], '❓')} {e(ai['causa'])}",
              e(ai["resumen"])]
        if ai.get("ojo"):
            L.append(f"👀 <i>{e(ai['ojo'])}</i>")
    if news:
        L += ["", "📰 <b>Titulares:</b>"]
        for n in news[:NEWS_SHOW]:
            meta = " · ".join(x for x in (n["source"], fmt_age(n["age_h"])) if x)
            title = e(n["title"][:120])
            title = f'<a href="{e(n["link"])}">{title}</a>' if n.get("link") else title
            L.append(f"• {title}" + (f" <i>({e(meta)})</i>" if meta else ""))
    elif ai is None:
        L += ["", "📰 <i>Sin noticias recientes: el movimiento puede ser puro hype o ruido.</i>"]
    return L


def format_alert(c):
    e = html.escape
    tipo = "Acción" if c["market"] == "stock" else "Crypto"
    name = f" — {e(str(c['name']))}" if c.get("name") else ""
    L = [f"🚨 <b>RADAR · ${e(c['sym'])}</b> ({tipo}){name}",
         f"<b>Score {c['score']}/100</b> · {c['stage']} · Riesgo: <b>{c['risk']}</b>",
         ""]
    m24 = int(num(c["row"].get("mentions_24h_ago")) or 0)
    if c["row"].get("source") == "cg_trending":
        line = f"🔥 #{c['row']['rank']} en búsquedas de CoinGecko · todavía sin conversación en Reddit"
    else:
        line = f"📣 Reddit/4chan: {c['mentions']} menciones 24h (antes {m24}, x{c['ratio']:.1f})"
    if c.get("delta"):
        line += f" · {c['delta']:+d} desde la última revisión"
    L.append(line)
    cross = [t for t, ok in (("StockTwits trending", c["st"]), ("CoinGecko trending", c.get("cgt"))) if ok]
    if cross:
        L.append("🌐 " + " · ".join(cross))
    m = c.get("m")
    if m and c["market"] == "stock":
        L.append(f"📊 {price_fmt(m['price'])} ({m['chg']:+.1f}% hoy) · Volumen relativo {m['rvol']:.1f}x")
    elif m:
        L.append(f"📊 {price_fmt(m['price'])} ({m['chg1h']:+.1f}% 1h · {m['chg24']:+.1f}% 24h) · "
                 f"MCap {money(m['mcap'])} · Vol/MCap {m.get('turnover', 0):.0%}")
    for f in c["flags"]:
        L.append(f"⚠️ {e(f)}")
    L += format_context(c)
    p = c["parts"]
    L.append("")
    L.append(f"🔎 Desglose: social {p['social']}/50 · cruce {p['cruce']}/15 · mercado {p['mercado']}/35")
    L.append("")
    L.append("<i>Señal automática, no es consejo financiero. Confirma en el gráfico antes de entrar.</i>")
    return "\n".join(L)


def format_digest(cands, now, title=""):
    hora = datetime.fromtimestamp(now, TZ).strftime("%H:%M")
    L = [f"📋 <b>Resumen {title} — {hora} NY</b>", ""]
    for i, c in enumerate(cands, 1):
        social = ("🔥 trending CoinGecko" if c["row"].get("source") == "cg_trending"
                  else f"x{c['ratio']:.1f} menciones")
        L.append(f"{i}. <b>${html.escape(c['sym'])}</b> — {c['score']} · {c['stage']} · "
                 f"{social} · Riesgo {c['risk']}")
    L += ["", "<i>x = menciones hoy vs ayer</i>"]
    return "\n".join(L)


def telegram_notifiers(state=None):
    """Un bot por mercado: acciones y crypto llegan a chats separados.
    Si falta el token de un mercado, usa TELEGRAM_TOKEN como respaldo.
    "btc": las alertas de BTC van al grupo de Telegram "alertas btc" si ya lo conectaste
    (st["btc_chat"], se guarda solo al añadir el bot de CRYPTO al grupo); si no, al chat de siempre.
    state: diccionario {"st": estado del radar} que se llena al cargar el estado."""
    chat = os.getenv("TELEGRAM_CHAT_ID")
    general = os.getenv("TELEGRAM_TOKEN")
    crypto_token = os.getenv("TELEGRAM_TOKEN_CRYPTO") or general
    out = {
        "stock": telegram_notifier(os.getenv("TELEGRAM_TOKEN_STOCKS") or general, chat, "ACCIONES"),
        "crypto": telegram_notifier(crypto_token, chat, "CRYPTO"),
    }
    out["btc"] = btc_notifier(crypto_token, state if state is not None else {}, out["crypto"])
    return out


def btc_notifier(token, state, fallback):
    """Envía al grupo de alertas de BTC. Si no hay grupo o falla, usa el chat de siempre (no se pierde nada)."""
    if not token:
        return fallback

    def group_id():
        return (state.get("st") or {}).get("btc_chat")

    def migrated(new_id):
        st = state.get("st")
        if st is not None and new_id:
            st["btc_chat"] = new_id
            log.info("El grupo de BTC cambió de id (supergrupo): actualizado")

    def gone():
        st = state.get("st")
        if st is not None and st.get("btc_chat"):
            st.pop("btc_chat", None)
            fallback("⚠️ No pude escribir en el grupo de alertas de BTC (¿sacaste al bot o borraste el grupo?).\n"
                     "Las alertas de BTC vuelven a llegar aquí. Para conectarlo otra vez, añade este bot al grupo.")

    group = telegram_notifier(token, group_id, "BTC", on_migrate=migrated, on_gone=gone)
    last = {"fallback": False}

    def send(text):
        if group_id():
            mid = group(text)
            if mid is not None:
                last["fallback"] = False
                return mid
            log.warning("No pude enviar al grupo de BTC: uso el chat de siempre")
        last["fallback"] = True
        return fallback(text)

    def photo(png, caption="", reply_to=None):
        target = fallback if last["fallback"] or not group_id() else group
        p = getattr(target, "photo", None)
        if p:
            p(png, caption=caption, reply_to=reply_to)
    send.photo = photo
    return send


def telegram_notifier(token, chat, label="", on_migrate=None, on_gone=None):
    """chat puede ser un id o una función que devuelve el id (para el grupo de BTC)."""
    if not token or not chat:
        log.warning("Falta token o TELEGRAM_CHAT_ID (%s): los mensajes se imprimen en pantalla", label)
        return lambda text: print(f"\n[{label}]\n" + text + "\n" + "-" * 50)

    def cid():
        return chat() if callable(chat) else chat

    def _fail(r):
        """Revisa el error de Telegram. Devuelve True si conviene reintentar (grupo pasó a supergrupo)."""
        try:
            j = r.json()
        except Exception:
            j = {}
        new_id = (j.get("parameters") or {}).get("migrate_to_chat_id")
        if new_id and on_migrate:
            on_migrate(new_id)
            return True
        desc = str(j.get("description", "")).lower()
        if on_gone and (r.status_code == 403 or "chat not found" in desc):
            on_gone()
        return False

    def send(text, _retry=True):
        try:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                              json={"chat_id": cid(), "text": text, "parse_mode": "HTML",
                                    "disable_web_page_preview": True}, timeout=15)
            if not r.ok:
                log.error("Telegram (%s): %s", label, r.text[:200])
                if _fail(r) and _retry:
                    return send(text, _retry=False)
                return None
            return r.json().get("result", {}).get("message_id")
        except Exception as ex:
            log.error("Telegram: %s", ex)
            return None

    def photo(png, caption="", reply_to=None):
        try:
            data = {"chat_id": cid(), "caption": caption, "parse_mode": "HTML"}
            if reply_to:
                data["reply_to_message_id"] = reply_to
            r = requests.post(f"https://api.telegram.org/bot{token}/sendPhoto", data=data,
                              files={"photo": ("grafico.png", png, "image/png")}, timeout=30)
            if not r.ok:
                log.error("Telegram foto: %s", r.text[:200])
        except Exception as ex:
            log.error("Telegram foto: %s", ex)
    send.photo = photo
    return send


# ============================ PROCESO PRINCIPAL ============================
def run_once(src, st, notify, now=None):
    now = now or time.time()
    stocks_rows = src.apewisdom("all-stocks")
    crypto_rows = src.apewisdom("all-crypto")
    src.mentions = {mk: {str(r.get("ticker", "")).upper().replace(".X", ""): int(num(r.get("mentions")) or 0)
                         for r in rows} for mk, rows in (("stock", stocks_rows), ("crypto", crypto_rows))
                    if rows} or None
    st_stocks, st_cryptos = src.stocktwits_trending()
    cg_markets, cg_trending = src.coingecko()

    # 1) Candidatos con suficiente actividad social
    cands = []
    for market, rows in (("stock", stocks_rows), ("crypto", crypto_rows)):
        for row in rows:
            sym = str(row.get("ticker", "")).upper().replace(".X", "")
            if market == "stock" and sym in SAME_COMPANY:
                sym = SAME_COMPANY[sym]
                if any(c["key"] == f"stock:{sym}" for c in cands):
                    continue   # ya está la otra clase de la misma empresa
            mentions = int(num(row.get("mentions")) or 0)
            min_m = MIN_MENTIONS if market == "stock" else MIN_MENTIONS_CRYPTO
            if not sym or mentions < min_m or sym in BLOCKED:
                continue
            if market == "stock":
                if sym in ETFS:
                    continue
                if sym in AMBIGUOUS and sym not in st_stocks:
                    continue   # palabra común: solo vale si StockTwits confirma
            elif sym in STABLES:
                continue
            key = f"{market}:{sym}"
            prev = st["tickers"].get(key, {})
            s_acc, s_rank, _ = social_prescore(row)
            cands.append({
                "key": key, "sym": sym, "market": market, "row": row, "mentions": mentions,
                "name": row.get("name"), "prev_mentions": prev.get("last_mentions"),
                "st": sym in (st_stocks if market == "stock" else st_cryptos),
                "cgt": market == "crypto" and sym in cg_trending,
                "pre": s_acc + s_rank,
            })

    # 1b) Crypto en tendencia de CoinGecko que aún no se comenta en Reddit (posible hype temprano)
    seen_crypto = {c["sym"] for c in cands if c["market"] == "crypto"}
    for pos, sym in enumerate(cg_trending, 1):
        if not sym or sym in seen_crypto or sym in STABLES or sym in BLOCKED:
            continue
        key = f"crypto:{sym}"
        row = {"ticker": sym, "mentions": 0, "mentions_24h_ago": 0, "upvotes": 0,
               "rank": pos, "rank_24h_ago": None, "source": "cg_trending"}
        cands.append({
            "key": key, "sym": sym, "market": "crypto", "row": row, "mentions": 0,
            "name": None, "prev_mentions": None, "st": sym in st_cryptos, "cgt": True, "pre": 15,
        })
        seen_crypto.add(sym)

    # 2) Datos de mercado (yfinance solo para las acciones más prometedoras)
    stock_c = sorted([c for c in cands if c["market"] == "stock"], key=lambda c: -c["pre"])
    for c in stock_c[:MAX_STOCK_LOOKUPS]:
        c["m"] = src.stock_metrics(c["sym"])
    for c in stock_c[MAX_STOCK_LOOKUPS:]:
        c["m"] = None
    for c in cands:
        if c["market"] == "crypto":
            c["m"] = cg_markets.get(c["sym"])
            if c["m"] and not c.get("name"):
                c["name"] = c["m"]["name"]

    # 3) Score
    scored = sorted((score(c) for c in cands), key=lambda c: -c["score"])

    by_market = {mk: [c for c in scored if c["market"] == mk] for mk in ("stock", "crypto")}
    titles = {"stock": "📈 ACCIONES", "crypto": "🪙 CRYPTO"}
    diag = html.escape("\n".join(f"• {k}: {v}" for k, v in src.status.items()))

    # 4) Mensaje de bienvenida / diagnóstico en la primera ejecución (a cada bot)
    if st["runs"] == 0:
        for mk, send in notify.items():
            send(f"✅ <b>Radar de Momentum {titles[mk]} conectado</b>\n\nEstado de las fuentes:\n{diag}"
                 f"\n\nCandidatos analizados: {len(by_market[mk])}. "
                 f"Te avisaré cuando algo supere {ALERT_THRESHOLD if mk == 'stock' else ALERT_THRESHOLD_CRYPTO}/100.")

    # 5) Alertas (cada mercado con su propio límite por pasada)
    sent = 0
    for mk, cands_mk in by_market.items():
        sent_mk = 0
        for c in cands_mk:
            limit = ALERT_THRESHOLD if mk == "stock" else ALERT_THRESHOLD_CRYPTO
            if c["score"] < limit or sent_mk >= MAX_ALERTS_PER_RUN:
                break
            t = st["tickers"].setdefault(c["key"], {})
            if c["stage"].endswith(("Cayendo", "Pánico")):
                continue   # radar de compra: lo que cae o da pánico solo aparece en el resumen
            recent = now - t.get("last_alert", 0) < COOLDOWN_H * 3600
            if recent and c["score"] < t.get("last_alert_score", 0) + 15:
                continue
            if recent and c["score"] >= 100 and t.get("last_alert_score", 0) >= 85:
                continue   # ya avisado en lo más alto: no repetir
            c["news"] = src.news(c)
            c["ai"] = src.ai_summary(c, c["news"])
            out = notify.get("btc", notify[mk]) if mk == "crypto" and c["sym"] == "BTC" else notify[mk]
            out(format_alert(c))
            t["last_alert"], t["last_alert_score"] = int(now), c["score"]
            sent_mk += 1
        sent += sent_mk

    # 5b) Autoprueba de Claude: en corridas manuales sin alertas, analiza el mejor candidato
    # y lo deja en el log (no envía nada a Telegram)
    if (sent == 0 and scored and os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and os.getenv("ANTHROPIC_API_KEY") and not getattr(src, "selftest_done", False)):
        src.selftest_done = True
        top = max(scored, key=lambda x: x["score"])
        top["news"] = src.news(top)
        top["ai"] = src.ai_summary(top, top["news"])
        log.info("Autoprueba Claude con %s: %s", top["sym"], top["ai"])
        v = src.entry_verdict({"sym": top["sym"], "market": top["market"], "name": top.get("name"),
                               "stage": top["stage"], "score": top["score"]},
                              {"prueba": True, "rvol": 3.4, "atr_sobre_vwap": 1.2,
                               "condiciones": {"Volumen": True, "Ruptura de estructura": True, "Sobre VWAP": True}},
                              top["news"])
        log.info("Autoprueba veredicto con %s: %s", top["sym"], v)

    # 6) Resumen programado (uno por mercado)
    # GitHub a veces se salta corridas: el resumen sale en la primera corrida
    # dentro de las 3 horas siguientes a cada hora programada (9:00 y 16:00 NY)
    local = datetime.fromtimestamp(now, TZ)
    slots = [h for h in DIGEST_HOURS if h <= local.hour < h + 3]
    tag = f"{local:%Y-%m-%d}-{slots[-1]:02d}" if slots else ""
    if tag and st["last_digest"] != tag:
        for mk, cands_mk in by_market.items():
            if cands_mk:
                notify[mk](format_digest(cands_mk[:8], now, titles[mk]))
        st["last_digest"] = tag

    # 7) Aviso si las fuentes sociales fallan varias veces seguidas
    if not stocks_rows and not crypto_rows:
        st["fail_streak"] = st.get("fail_streak", 0) + 1
        if st["fail_streak"] == 3:
            for send in notify.values():
                send("⚠️ El radar no ha podido leer ApeWisdom en 3 revisiones seguidas.\n" + diag)
    else:
        st["fail_streak"] = 0

    # 8) Actualizar memoria
    for c in scored:
        t = st["tickers"].setdefault(c["key"], {})
        t["last_mentions"], t["last_ts"] = c["mentions"], int(now)
    st["runs"] += 1
    log.info("Pasada OK: %d candidatos, %d alertas, fuentes=%s", len(scored), sent, src.status)
    return scored


# ============================ MODO DEMO ============================
class DemoSources(Sources):
    """Datos ficticios para probar la lógica sin internet."""
    def apewisdom(self, flt):
        self.status[f"ApeWisdom {flt}"] = "DEMO"
        if flt == "all-stocks":
            return [
                {"rank": 3, "ticker": "GME", "name": "GameStop", "mentions": 420, "upvotes": 5100,
                 "rank_24h_ago": 21, "mentions_24h_ago": 60},
                {"rank": 1, "ticker": "NVDA", "name": "NVIDIA", "mentions": 600, "upvotes": 4000,
                 "rank_24h_ago": 1, "mentions_24h_ago": 580},
                {"rank": 9, "ticker": "ZZPN", "name": "Penny Corp", "mentions": 140, "upvotes": 30,
                 "rank_24h_ago": None, "mentions_24h_ago": None},
                {"rank": 40, "ticker": "ZS", "name": "Zscaler", "mentions": 17, "upvotes": 90,
                 "rank_24h_ago": 120, "mentions_24h_ago": 2},
                {"rank": 12, "ticker": "ON", "name": "ON Semi", "mentions": 40, "upvotes": 100,
                 "rank_24h_ago": 60, "mentions_24h_ago": 3},
                {"rank": 5, "ticker": "DTE", "name": "DTE Energy", "mentions": 60, "upvotes": 300,
                 "rank_24h_ago": 30, "mentions_24h_ago": 10},
                {"rank": 6, "ticker": "GOOGL", "name": "Alphabet A", "mentions": 57, "upvotes": 400,
                 "rank_24h_ago": 30, "mentions_24h_ago": 4},
                {"rank": 7, "ticker": "GOOG", "name": "Alphabet C", "mentions": 76, "upvotes": 500,
                 "rank_24h_ago": 25, "mentions_24h_ago": 7},
                {"rank": 2, "ticker": "SPY", "name": "S&P 500 ETF", "mentions": 300, "upvotes": 2000,
                 "rank_24h_ago": 9, "mentions_24h_ago": 50},
            ]
        return [
            {"rank": 4, "ticker": "PEPE", "name": "Pepe", "mentions": 210, "upvotes": 1800,
             "rank_24h_ago": 15, "mentions_24h_ago": 40},
            {"rank": 1, "ticker": "BTC", "name": "Bitcoin", "mentions": 900, "upvotes": 7000,
             "rank_24h_ago": 1, "mentions_24h_ago": 950},
        ]

    def news(self, c):
        return [{"title": f"{c['sym']} jumps as traders pile in after strong guidance", "source": "Reuters",
                 "age_h": 3, "link": "https://example.com/1"},
                {"title": f"Retail chatter around {c['sym']} surges on social media", "source": "CNBC",
                 "age_h": 9, "link": ""}]

    def ai_summary(self, c, news):
        return parse_ai('{"causa": "Noticia", "resumen": "Sube tras una guía de ventas mejor de lo esperado y '
                        'mucha conversación retail.", "ojo": "Confirma que el volumen se mantenga en la apertura."}')

    def stocktwits_trending(self):
        self.status["StockTwits"] = "DEMO"
        return {"GME", "ZZPN"}, {"PEPE", "NEWC"}

    def coingecko(self):
        self.status["CoinGecko"] = "DEMO"
        return ({"NEWC": {"name": "New Coin", "price": 0.042, "mcap": 3.1e8, "vol": 2.4e8, "chg24": 9.0, "chg1h": 4.5},
                 "BTC": {"name": "Bitcoin", "price": 97000, "mcap": 1.9e12, "vol": 3e10, "chg24": -1.2, "chg1h": 0.1},
                 "PEPE": {"name": "Pepe", "price": 0.0000123, "mcap": 5.2e9, "vol": 2.1e9, "chg24": 12.5, "chg1h": 2.4}},
                ["PEPE", "NEWC", "USDT", "USD1"])
        # NEWC: moneda en tendencia sin menciones en Reddit (se añade abajo al dict)

    def stock_metrics(self, sym):
        return {"GME": {"price": 24.10, "chg": 3.8, "rvol": 3.1},
                "NVDA": {"price": 180.0, "chg": 0.4, "rvol": 0.9},
                "ZZPN": {"price": 0.42, "chg": 85.0, "rvol": 12.0},
                "ZS": {"price": 250.0, "chg": 3.0, "rvol": 2.5},
                "ON": {"price": 55.0, "chg": 2.0, "rvol": 1.8},
                "GOOGL": {"price": 320.0, "chg": 6.1, "rvol": 1.2}}.get(sym)


def main():
    ap = argparse.ArgumentParser(description="Radar de Momentum Social")
    ap.add_argument("--once", action="store_true", help="una sola pasada")
    ap.add_argument("--demo", action="store_true", help="datos ficticios, sin enviar nada")
    ap.add_argument("--loop", type=float, default=0, help="minutos que dura el bucle (0 = infinito)")
    ap.add_argument("--commit", action="store_true", help="guardar estado con git (GitHub Actions)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO if a.verbose or not a.demo else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(message)s")

    if a.demo:
        st = {"runs": 0, "tickers": {"stock:GME": {"last_mentions": 300}}, "last_digest": ""}
        printers = {mk: (lambda t, mk=mk: print(f"\n[{mk.upper()}]\n" + t + "\n" + "-" * 50))
                    for mk in ("stock", "crypto")}
        run_once(DemoSources(), st, printers, now=datetime(2026, 11, 23, 9, 5, tzinfo=TZ).timestamp())
        return

    shared = {}                      # el notificador de BTC lee aquí el grupo guardado en el estado
    src, notify = Sources(), telegram_notifiers(shared)
    tokens = {"stock": os.getenv("TELEGRAM_TOKEN_STOCKS") or os.getenv("TELEGRAM_TOKEN"),
              "crypto": os.getenv("TELEGRAM_TOKEN_CRYPTO") or os.getenv("TELEGRAM_TOKEN")}
    chat = os.getenv("TELEGRAM_CHAT_ID")

    def ask(system, payload, max_tokens):
        return src._claude(system, payload, max_tokens)

    def judge(w, data):
        news = src.news({"sym": w["sym"], "market": w["market"], "name": w.get("name")})
        return src.entry_verdict(w, data, news), news

    if a.once:
        st = load_state()
        shared["st"] = st
        try:
            pos.update_watchlist(st, run_once(src, st, notify))
            pos.process_commands(st, tokens, chat, notify, TZ)
            pos.check_positions(st, notify, TZ, getattr(src, "mentions", None))
            pos.check_entries(st, notify, TZ, judge=judge)
            pos.check_journal(st, notify, TZ)
            flow.check_flow(st, notify, TZ, ask=ask)
        except Exception:
            log.exception("Error en la pasada")
        save_state(st)
        return

    # Bucle: comandos cada minuto, posiciones cada POS_EVERY_MIN, escaneo cada SCAN_EVERY_MIN
    start = time.time()
    end = start + (a.loop or 10 ** 9) * 60
    st = load_state()
    shared["st"] = st
    if os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch":
        st["last_scan"] = 0   # corrida manual = escaneo inmediato (sirve de prueba)
    last_pos, last_flow, last_saved = 0.0, 0.0, json.dumps(st, sort_keys=True)
    last_keys, last_commit = sorted(st.get("positions", {})), time.time()
    while True:
        t0 = time.time()
        try:
            pos.process_commands(st, tokens, chat, notify, TZ)
            if t0 - st.get("last_scan", 0) >= SCAN_EVERY_MIN * 60 - 30:
                src.status = {}
                pos.update_watchlist(st, run_once(src, st, notify, now=t0) or [], t0)
                st["last_scan"] = int(t0)
                pos.check_positions(st, notify, TZ, getattr(src, "mentions", None))
                pos.check_entries(st, notify, TZ, judge=judge)
                pos.check_journal(st, notify, TZ)
                last_pos = t0
            elif (st.get("positions") or st.get("watch")) and t0 - last_pos >= POS_EVERY_MIN * 60 - 5:
                pos.check_positions(st, notify, TZ)
                pos.check_entries(st, notify, TZ, judge=judge)
                pos.check_journal(st, notify, TZ)
                last_pos = t0
        except Exception:
            log.exception("Error en el ciclo")
        try:
            if t0 - last_flow >= FLOW_EVERY_MIN * 60 - 5:   # flujo de dinero de BTC (aparte del resto)
                flow.check_flow(st, notify, TZ, ask=ask)
                last_flow = t0
        except Exception:
            log.exception("Error en el flujo de BTC")
        now_json = json.dumps(st, sort_keys=True)
        finishing = time.time() + 60 >= end
        pos_keys = sorted(st.get("positions", {}))
        if now_json != last_saved and (finishing or pos_keys != last_keys
                                        or time.time() - last_commit >= 300):
            save_state(st)
            if a.commit:
                git_commit()
            last_saved, last_keys, last_commit = json.dumps(st, sort_keys=True), pos_keys, time.time()
        if finishing:
            break
        time.sleep(max(5, 60 - (time.time() - t0)))


def git_commit():
    """Guarda el estado cifrado en el repositorio (GitHub Actions)."""
    for path in (STATE_ENC, STATE_FILE, pos.WEEKLY_DIR):
        subprocess.run(["git", "add", "-A", "--", path], capture_output=True)
    cmds = [["git", "commit", "-q", "-m", "estado del radar [skip ci]"],
            ["git", "pull", "-q", "--rebase", "origin", "main"],
            ["git", "push", "-q"]]
    for c in cmds:
        r = subprocess.run(c, capture_output=True, text=True)
        if r.returncode and c[1] == "commit":
            return   # nada que guardar
        if r.returncode:
            log.warning("git %s falló: %s", c[1], (r.stderr or r.stdout)[-200:])

if __name__ == "__main__":
    main()

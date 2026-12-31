# 📡 Radar de Momentum Social — Fase 1

Vigila cada 30 minutos dónde se está acelerando la atención de la comunidad (Reddit, 4chan, StockTwits, CoinGecko), lo cruza con precio y volumen, y te manda alertas a Telegram con un **score de 0 a 100**.

## Qué recibes en Telegram
- **Alertas** cuando un ticker supera el score mínimo (65 por defecto).
- **Resumen** a las 9:00 y 16:00 (hora NY) con el top 8.
- Cada alerta incluye: etapa (🟢 Temprano · 🟡 En marcha · 🔴 Avanzado · 🔻 Cayendo), nivel de riesgo y banderas ⚠️.

## Cómo se calcula el score
| Bloque | Puntos | Qué mide |
|---|---|---|
| Social | 0–50 | Menciones hoy vs ayer, salto en el ranking, aceleración desde la última revisión |
| Cruce | 0–15 | Aparece en tendencia de StockTwits y/o CoinGecko |
| Mercado | 0–35 | Volumen relativo y subida de precio (acciones) / rotación de volumen y cambio 1h (crypto) |
| Penalizaciones | resta | Penny stock, ya subió demasiado, capitalización baja, posible spam de bots |

---

## Instalación (todo desde el teléfono, ~15 min)

### Paso 1 — Crear tu bot de Telegram
1. En Telegram busca **@BotFather** → escribe `/newbot`.
2. Ponle nombre (ej. `Radar Bryan`) y un usuario que termine en `bot`.
3. Copia el **token** que te da (algo como `123456:ABC-xyz...`).
4. Abre tu bot nuevo y mándale cualquier mensaje (ej. `hola`).
5. En el navegador abre: `https://api.telegram.org/botTU_TOKEN/getUpdates` (cambia `TU_TOKEN`).
6. Busca `"chat":{"id":` → ese número es tu **chat ID**.

### Paso 2 — Crear el repositorio en GitHub
1. Crea cuenta en github.com si no tienes.
2. En el navegador del celular activa **"Ver versión de escritorio"** (más fácil).
3. **New repository** → nombre `radar-momentum` → márcalo **Private** → Create.
4. **Add file → Upload files** → sube `radar.py`, `requirements.txt` y `README.md` → Commit.
5. **Add file → Create new file** → en el nombre escribe exactamente:
   `.github/workflows/radar.yml`
   → pega el contenido del archivo `radar.yml` → Commit.

### Paso 3 — Guardar tus claves (secretos)
En el repo: **Settings → Secrets and variables → Actions → New repository secret**:
| Nombre | Valor |
|---|---|
| `TELEGRAM_TOKEN` | el token de BotFather |
| `TELEGRAM_CHAT_ID` | tu chat ID |
| `COINGECKO_API_KEY` | *(opcional)* clave gratis "Demo" de coingecko.com, da más estabilidad |

### Paso 4 — Primera prueba
**Actions → Radar de Momentum → Run workflow**.
En 1–2 minutos te llega a Telegram: **"✅ Radar de Momentum conectado"** con el estado de cada fuente. Si alguna dice ERROR, mándame ese mensaje.

Desde ahí corre solo cada 30 minutos.

---

## Ajustes sin tocar código
En **Settings → Secrets and variables → Actions → pestaña Variables**:
| Variable | Defecto | Efecto |
|---|---|---|
| `ALERT_THRESHOLD` | 65 | Súbelo (75) si llegan muchas alertas; bájalo (55) si llegan pocas |
| `MIN_MENTIONS` | 15 | Menciones mínimas en 24h para considerar un ticker |

## Notas
- **Minutos gratis:** un repo privado tiene 2,000 min/mes en GitHub Actions; cada 30 min usa ~1,450. No lo pongas más frecuente sin hacer el repo público.
- GitHub a veces retrasa las ejecuciones programadas unos minutos; es normal.
- **Reddit cerró su API** a nuevos desarrolladores (nov. 2025), por eso usamos ApeWisdom, que ya agrega Reddit y 4chan.
- Esto es una herramienta de filtrado, **no consejo financiero**. Confirma siempre en el gráfico.

## Próximas fases
- **Fase 2:** resumen con IA de *por qué* se habla de cada ticker + comandos `/top`, `/analiza GME`.
- **Fase 3:** tokens nuevos en DEX (DEX Screener), detección de rug pulls, ballenas on-chain.
- **Fase 4:** short interest y flujo de opciones para acciones (posibles squeezes).

---

## ₿ Flujo de dinero de BTC (`flow.py`)
El indicador **"BTC Flujo de Dinero"** de TradingView, dentro del radar (bot de CRYPTO). Cada vela de 15 min revisa:
- **Flujo spot** (velas de Coinbase), **Coinbase Premium** (EE.UU. vs. precio offshore de Hyperliquid), **Open Interest** y funding (Hyperliquid), tendencia 15m/1H y el **Fear & Greed**.

Avisos:
| Aviso | Cuándo |
|---|---|
| 🟢/🔴 Compra en retroceso / venta en rebote | Solo 7:00–11:00 NY, 4/4 de flujo, tendencia 15m y 1H a favor, stop + objetivo 3R (misma lógica del backtest de TradingView) |
| 🐋 Ballena compradora/vendedora | Vela de 15m con 2x o más el volumen normal (máx. 1 cada 2 h) |
| 🟦 Zona de compra a largo plazo | 4 de 5: descuento ≥25%, RSI diario ≤35 o bajo la media 200d, acumulación, premium 7d > 0, miedo (F&G ≤25) |
| 🟥 Zona de venta a largo plazo (techo) | 3 de 5: euforia (F&G ≥75), precio ≥50% sobre la media 200d, RSI diario ≥70, distribución, premium 7d < 0 (al menos una de las dos últimas). Para vender por partes |

**Sentimiento extremo (Fear & Greed):** cuando el índice entra en "miedo extremo" o "euforia extrema" (sus propias categorías), llega un aviso al grupo "alertas btc", pensado para compras o ventas de largo plazo, no para trading. Avisa una vez al entrar en la zona y recuerda cada 3 días si sigue ahí.

**Filtro para altcoins:** si BTC tiene dinero saliendo con presión vendedora, las entradas en altcoins se bloquean ("🚫 BTC en contra" en `/stats`, que sigue midiendo cómo les habría ido); si BTC tiene dinero entrando, la alerta lo indica con ✅. Del 21 al 27-dic solo avisaba, y esas señales ganaron 38 % frente a 50 % sin presión, así que el 28-dic volvió el bloqueo.

**Acumulación a largo plazo (sin stops):** `/acumular 0.002 49000` o `/acumular $100` · `/vendilp 0.001 95000` · `/acumulado` (cantidad, precio promedio, ganancia).

Comando `/flujo` = panel en vivo. Los resultados de las señales NY salen en `/stats`. `/novigilar BTC` también apaga estos avisos.

## ₿ Grupo aparte para las alertas de BTC ("alertas btc")
Las alertas de BTC (compra/venta NY, ballenas, zonas de largo plazo, y tus entradas y posiciones de BTC) pueden llegar a un **grupo de Telegram propio**, separadas de las altcoins. No hace falta ningún secreto nuevo:
1. En Telegram crea un grupo nuevo llamado **alertas btc** y añade el **bot de CRYPTO** (el que hoy te manda las alertas de BTC).
2. En 1–2 minutos el bot escribe en el grupo "✅ Grupo de alertas de BTC conectado" y te avisa en su chat. Ese mensaje es la prueba.
3. Si no llega, escribe `/alertasbtc` dentro del grupo.

Solo tú (el dueño de `TELEGRAM_CHAT_ID`) puedes conectar el grupo. Si sacas al bot del grupo, las alertas de BTC vuelven solas al chat de siempre. Los resúmenes, las estadísticas y las altcoins siguen en el chat del bot. Dentro del grupo también puedes usar comandos como `/flujo`.

## 📅 Resúmenes semanales en GitHub y medición con costos (28-dic)
- Cada domingo a las 6 PM NY, además de Telegram, el resumen de cada mercado se guarda como texto en `resumenes/AAAA-MM-DD-acciones.txt` y `resumenes/AAAA-MM-DD-crypto.txt`. El repositorio es público: el archivo solo trae las estadísticas de las señales, nunca tus operaciones ni tu acumulación.
- `/stats` y el resumen muestran dos filas nuevas: **Esperanza con costos** (resta comisión + spread de ida y vuelta: 0,10 % en acciones y 0,25 % en crypto) y **Salida a +2R, con costos** (cómo habría salido cada señal si se cerraba en +2R sin mover el stop). Se cambian sin tocar código con las variables `COSTO_PCT_ACCIONES` y `COSTO_PCT_CRYPTO`.
- El diario guarda hasta 3,000 señales (antes 400) y el estado cifrado se guarda comprimido, así ocupa mucho menos en el repositorio.

## 🏷️ Etiquetas de medición (31-dic)
Cada señal del diario guarda además cuatro etiquetas, **solo para medir**. No cambian alertas, filtros, veredictos ni reglas:
| Etiqueta | Mercado | De dónde sale |
|---|---|---|
| Con / sin noticia y causa según Claude | ambos | titulares de Google News de las últimas 48 h que ya se buscaban para el veredicto |
| Balances ayer, hoy o mañana | acciones | fechas de resultados de yfinance |
| Short interest (≥ 15 % del float o menos) y días para cubrir | acciones | yfinance (dato quincenal de la bolsa) |
| Funding alto / normal / negativo y open interest | crypto | Hyperliquid (gratis, sin clave). Alto = 2 veces o más el funding base |

`/stats` y el resumen del domingo muestran el bloque **🏷️ Etiquetas** con señales, % que llegan a +1R y esperanza de cada grupo. Las señales anteriores al 31-dic no tienen etiquetas. Si una fuente falla, la etiqueta queda vacía y el radar sigue igual.

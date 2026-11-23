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

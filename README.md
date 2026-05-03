# Zillow PR Scraper

Scraper de listados inmobiliarios de Puerto Rico desde Zillow.  
Extrae **Houses** y **Apartments**, tanto **For Sale** como **For Rent**, con mínimo **2 bedrooms**.  
Almacena en SQLite con resume/pause mediante campo `status` + checkpoint nativo de Scrapling.

---

## Instalación

```bash
# 1. Crear entorno virtual
python3 -m venv .venv
source .venv/bin/activate       # Windows: .venv\Scripts\activate

# 2. Instalar dependencias Python
pip install -r requirements.txt

# 3. Instalar browsers y dependencias de fingerprinting
scrapling install
```

> **Requisito de IP:** Zillow requiere una IP de Estados Unidos.  
> Si estás fuera de EEUU, conectate a una VPN US antes de ejecutar  
> (ProtonVPN y Windscribe tienen tier gratuito sin tarjeta de crédito).

---

## Ejecución

```bash
python main.py                  # corrida completa
python main.py --no-headless    # ver el navegador en acción
python main.py status           # ver progreso en DB
```

**Pause/resume:** presioná Ctrl+C en cualquier momento. Scrapling guarda el checkpoint de la cola. Re-ejecutar el mismo comando retoma desde donde quedó — los listings con `status='done'` no se vuelven a procesar.

### Opciones

| Flag | Default | Descripción |
|------|---------|-------------|
| `--db PATH` | `listings.db` | Ruta del archivo SQLite |
| `--no-headless` | headless=true | Mostrar el browser |
| `--max-pages N` | 20 | Páginas máximas por tipo de listing |
| `--max-retries N` | 3 | Reintentos ante bloqueo |
| `--log-level` | INFO | DEBUG / INFO / WARNING / ERROR |

### Variables de entorno

```env
ZILLOW_DB_PATH=listings.db
MAX_RETRIES=3
HEADLESS=true
MAX_PAGES=20
DETAIL_CONCURRENCY=1
NAV_DELAY_MIN=2.0
NAV_DELAY_MAX=4.5
PAGE_TIMEOUT_MS=45000
```

---

## Approach técnico

### Por qué Scrapling sobre Playwright raw

Zillow usa **PerimeterX** como sistema anti-bot. El principal vector de detección con Playwright headless estándar es el TLS fingerprint — PerimeterX compara el User-Agent declarado contra el fingerprint del handshake TLS subyacente. Con Playwright sin configuración adicional, ese fingerprint corresponde a Chromium headless, no a Chrome real.

Scrapling's `AsyncStealthySession` resuelve esto usando **Patchright** (fork de Playwright con parches de fingerprinting) que replica el TLS handshake de Chrome real. También gestiona pause/resume del crawl mediante checkpoint persistence, y tiene detección de bloqueos integrada.

### Flujo del Spider

```
start_requests() genera dos URLs:
  ├─ zillow.com/pr/?searchQueryState=...          → parse() con meta={listing_status: FOR_SALE}
  └─ zillow.com/pr/rentals/?searchQueryState=...  → parse() con meta={listing_status: FOR_RENT}

parse() — por cada página de búsqueda:
  ├─ Intenta response.json() (XHR capturado vía capture_xhr="GetSearchPageState")
  ├─ Fallback: lee <script id="__NEXT_DATA__"> del HTML
  ├─ Extrae listings → guarda en SQLite con status='pending'
  ├─ Encola Request por cada listing URL → parse_detail()
  └─ Encola siguiente página si has_next=True

parse_detail() — por cada listing:
  ├─ Lee __NEXT_DATA__ → extrae description (truncada a 2000 chars) + photo_url
  └─ Actualiza SQLite → status='done' (o 'failed' si falla tras retries)
```

### Dos sesiones — source del diferenciador ★

El Spider configura dos `AsyncStealthySession`:

- **`search`** — con `capture_xhr="GetSearchPageState"`: intenta interceptar la llamada interna que Zillow hace a su propio API durante la carga de la página, devolviendo el JSON de la API directamente sin parsear HTML. Si la captura no se produce (el XHR no matchea), `response.json()` falla y el código cae al fallback de `__NEXT_DATA__`.
- **`detail`** — sin `capture_xhr`: fetch estándar de páginas de detalle para extraer descripción.

**Nota de honestidad:** en los runs realizados, `capture_xhr` no capturó el XHR en ningún caso — la extracción funcionó vía `__NEXT_DATA__` en todas las páginas. La sesión con `capture_xhr` está configurada correctamente y el código maneja ambos paths, pero el XHR de Zillow (`GetSearchPageState`) no se disparó como request separado durante `network_idle`. La arquitectura de dos estrategias es real y el fallback funciona; el diferenciador ★ queda como intento documentado, no como hecho confirmado.

---

## Obstáculos encontrados

### 1. `regionId` incorrecto

**Problema:** La documentación no era clara sobre el `regionId` de Puerto Rico en la API interna de Zillow. El valor inicial (11) producía `totalResultCount: 0` con respuesta 200 — sin error, sin aviso.

**Diagnóstico:** Fetching de `zillow.com/pr/` sin filtros custom y comparando el `queryState` que Zillow retorna en `__NEXT_DATA__` contra el que enviábamos. El `regionId` real es **48**.

**Lección:** Ante 0 resultados con 200 OK, siempre comparar el estado parseado por el servidor contra el que se envía.

### 2. Claves de filtro deprecadas

**Problema:** Zillow reemplazó los filtros cortos (`apa`, `sf`, `con`) por nombres completos (`isApartment`, `isSingleFamily`, `isCondo`). Con las claves viejas, Zillow ignoraba los filtros de inclusión pero aplicaba los de exclusión, resultando en 0 listings.

**Diagnóstico:** Inspeccionando el `filterState` dentro del `queryState` que Zillow incluye en la respuesta — muestra exactamente qué filtros interpretó.

### 3. FOR_RENT necesita flags de venta en `false` explícitamente

**Problema:** Para rentals, Zillow requiere que los flags de venta (`isForSaleByAgent`, `isForSaleByOwner`, etc.) estén explícitamente en `false`. Sin ellos, el filtro `isForRent: true` con las venta implícitamente activas devuelve 0 resultados.

**Solución:** Capturar el `queryState` del URL base `zillow.com/pr/rentals/` (sin filtros custom) y replicar exactamente los flags que Zillow usa por defecto para rentals.

### 4. Unidades del timeout en Scrapling

**Problema:** `AsyncStealthySession(timeout=30)` falló con "Timeout 30ms exceeded" — el parámetro es en milisegundos (igual que Playwright), no segundos como podría esperarse.

**Solución:** Pasar `timeout=45000` para 45 segundos.

---

## Estructura del proyecto

```
.
├── main.py          — Entry point, CLI con argparse
├── config.py        — Configuración (env-configurable)
├── database.py      — Operaciones SQLite async con aiosqlite
├── parser.py        — Parseo de estructuras JSON de Zillow
├── scraper.py       — Spider con Scrapling, dos sesiones, is_blocked()
├── utils.py         — Logging, retry decorator con jitter
├── requirements.txt
├── README.md
├── ARCHITECTURE.md  — Respuestas a las 6 preguntas de arquitectura
└── listings.db      — Base de datos con listings extraídos
```

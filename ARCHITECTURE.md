# Architecture Questions

---

## Q1 — Playwright con 1.8 GB de RAM y páginas cada vez más lentas después de 2 horas

### Diagnóstico

El síntoma clásico es un memory leak acumulativo, no un error puntual. Pasos de diagnóstico:

1. **Verificar que las páginas se cierran:** El leak más frecuente en Playwright es abrir `await context.new_page()` sin hacer `await page.close()` en el `finally`. Si hay una excepción antes del close, la página queda viva en memoria acumulando referencias del DOM.

2. **Inspeccionar el objeto Response acumulado:** Si hay un listener `page.on("response", handler)` y el handler guarda las respuestas en una lista, esa lista crece sin límite. Verificar que `self._intercepted` se limpia entre páginas.

3. **Chromium y el heap de JS:** Abrir `about:memory` en el browser o usar `page.evaluate(() => performance.memory)` para ver si el heap de JS crece. Puede indicar que el navegador no está haciendo GC porque las páginas mantienen referencias.

4. **Ver si el tiempo por página crece linealmente o en escalones:** Lineal → leak de memoria. Escalón cada N páginas → probablemente un IPC overhead acumulativo con Playwright.

### Solución en el código

```python
# Reiniciar el BrowserContext cada N páginas para liberar memoria del proceso Chromium
CONTEXT_RESET_EVERY = 50  # páginas

pages_processed = 0
ctx = await self._make_context(browser)

for page_num in range(1, MAX_PAGES + 1):
    await self._scrape_search_page(ctx, ...)
    pages_processed += 1

    if pages_processed % CONTEXT_RESET_EVERY == 0:
        await ctx.close()
        ctx = await self._make_context(browser)
        logger.info("Context reset after %d pages", pages_processed)
```

Esto recrea el contexto (y con él el perfil de usuario, cookies, y el heap JS del browser) periódicamente, liberando toda la memoria acumulada.

### Configuración de PM2

```yaml
# ecosystem.config.js
apps:
  - name: zillow-scraper
    script: main.py
    interpreter: python3
    max_memory_restart: 1200M   # reinicia si supera 1.2 GB
    restart_delay: 5000
    env:
      HEADLESS: "true"
```

Con `max_memory_restart` PM2 reinicia el proceso si supera el umbral. Como el scraper tiene resume (campo `status`), el reinicio simplemente retoma desde los listings pendientes. En producción combinaría ambas estrategias: reset de contexto en el código (preventivo) + restart de PM2 (safety net).

---

## Q2 — price = null y address = null en la mitad de los registros sin ningún crash

### Qué pudo pasar

1. **Cambio silencioso en la estructura JSON de Zillow:** Zillow hace A/B testing activo. Un porcentaje de usuarios recibe una versión diferente del HTML/JSON donde el campo `price` está en `homeInfo.listPrice` en vez de `homeInfo.price`. El parser extraía `None` sin error porque `safe_get()` simplemente devuelve `None` cuando el path no existe.

2. **Listings "price on request":** Propiedades de lujo donde Zillow omite el precio deliberadamente. No es un bug, pero tampoco es visible sin monitoreo.

3. **Rate limiting suave:** Zillow puede responder con HTML incompleto cuando detecta scraping, sin dar un 403. Las primeras páginas cargan completo; después sirven una versión reducida sin datos sensibles. El scraper no diferencia entre "campo no existe" y "respuesta truncada".

4. **Lazy loading no esperado:** Si `networkidle` no fue suficiente y el precio se cargaba vía un segundo XHR posterior, Playwright capturaría el DOM antes de que llegara ese XHR.

### Cómo detectarlo antes de que ocurra

**Validación en el parser:** Loguear un `WARN` explícito por cada campo crítico que quede `None`:

```python
if price is None:
    logger.warning("zpid=%s: price=null (raw=%r)", zpid, raw_price)
if address is None:
    logger.warning("zpid=%s: address=null", zpid)
```

**Métricas de calidad por lote:** Después de cada página de búsqueda, calcular la tasa de nulos:

```python
null_price_rate = sum(1 for l in listings if l["price"] is None) / len(listings)
if null_price_rate > 0.2:
    logger.error("High null rate for price: %.0f%% — possible schema change or block", null_price_rate * 100)
```

Si la tasa supera un umbral (20%), frenar el scraping y alertar. Es mucho mejor detener y revisar que guardar miles de registros vacíos que después hay que limpiar.

**En producción:** Un job de validación periódico que corra `SELECT COUNT(*) FROM listings WHERE price IS NULL AND status='done'` y envíe alerta si supera X% del total.

---

## Q3 — Deploy urgente con el proceso en página 15 de 40

La clave es que el campo `status` en SQLite hace que el proceso sea idempotente. El plan:

1. **Parar el proceso limpiamente:** `pm2 stop zillow-scraper` — PM2 envía SIGTERM, el scraper termina al finalizar la página actual (la interrupción está manejada con `KeyboardInterrupt` que no corrompe la DB).

2. **Deployar el fix:** reemplazar el archivo o hacer `git pull`.

3. **Reiniciar:** `pm2 start zillow-scraper` — el scraper arranca, corre `init_db()` (no-op si la tabla existe), y en Fase 2 hace `SELECT * WHERE status='pending'`. Las páginas 1–14 ya están en `done`, la 15 en adelante está en `pending`. Retoma exactamente desde donde quedó.

Lo que garantiza que no hay duplicados: el `ON CONFLICT(zpid) DO UPDATE WHERE status != 'done'` en el upsert. Aunque Fase 1 vuelva a scrapear las primeras páginas, no sobrescribe nada que ya esté en `done`.

Lo que garantiza que no se pierde la página 15: los listings de esa página que ya se habían guardado como `pending` siguen en la DB. Si no se habían guardado (la interrupción fue justo mientras se procesaba esa página), se re-scrapean en la próxima Fase 1.

---

## Q4 — 500 URLs con 10 workers, thundering herd con backoff de 30s

### Implementación con Semaphore

```python
import asyncio
import random

async def process_url(url: str, sem: asyncio.Semaphore) -> None:
    async with sem:
        await fetch_with_retry(url)

sem = asyncio.Semaphore(10)
await asyncio.gather(*[process_url(url, sem) for url in urls])
```

### El problema del thundering herd

Si los 10 workers activos fallan al mismo tiempo (server devuelve 503 a todos), todos calculan el mismo backoff: `2^1 = 2s`. Todos esperan 2 segundos y reintenta al mismo tiempo, generando otro pico. El servidor vuelve a caerse. Los 10 reintentan juntos de nuevo con `2^2 = 4s`. Este loop puede repetirse indefinidamente.

### La solución: jitter uniforme

```python
import random

def backoff_with_jitter(attempt: int, base: float = 2.0, cap: float = 60.0) -> float:
    # "Full jitter" — AWS recomienda esta variante
    return random.uniform(0, min(cap, base ** attempt))
```

Con full jitter, los 10 workers que fallan al mismo tiempo esperan cada uno entre 0 y N segundos distribuidos uniformemente. El promedio de carga sobre el servidor se mantiene constante en vez de picar. En nuestro `utils.py` está implementado como `min(base**attempt, backoff_max) + random.uniform(0, jitter)` — es la variante "jitter aditivo" que también dispersa los reintentos.

Referencia: https://aws.amazon.com/blogs/architecture/exponential-backoff-and-jitter/

---

## Q5 — Escalar a miles de listings en paralelo sin ser bloqueado

### Limitaciones del approach actual

1. **IP única:** Todo el tráfico sale desde la misma IP. Zillow (via PerimeterX) tiene heurísticas de tasa por IP. Con 1 browser y delays de 2–4s, el riesgo es bajo. Con 10 browsers en paralelo desde la misma IP, el patrón es inmediatamente detectable.

2. **Browser fingerprint único:** Aunque rotamos User-Agent, el fingerprint TLS del Chromium embebido en Playwright es el mismo. PerimeterX compara el User-Agent declarado con el TLS fingerprint subyacente.

3. **Session tracking:** Zillow trackea cookies de sesión. Una sesión que visita 500 páginas en 10 minutos no es humana.

### Cambios para escalar

**Nivel 1 — múltiples IPs (proxy pool):**  
Cada BrowserContext usa un proxy diferente. Ver Q6.

**Nivel 2 — fingerprint TLS realista:**  
Reemplazar Playwright por `curl_cffi` para los requests de API (sin browser), usando `impersonate="chrome124"` que replica el TLS handshake de Chrome real. Reservar Playwright solo para páginas que requieren JS.

**Nivel 3 — arquitectura distribuida:**  
Queue de URLs en Redis (BullMQ / Celery). N workers en distintas máquinas con distintas IPs. Cada worker procesa a velocidad humana (1-2 req/s). 50 workers × 2 req/s = 100 req/s distribuidos, invisible para la detección por IP.

**Partes del código que cambiarían:**
- `scraper.py`: `configure_sessions()` acepta un proxy por sesión vía `AsyncStealthySession(proxy=...)`
- `main.py`: distribuye URLs entre workers vía queue (Redis/Celery)
- `database.py`: backend puede cambiar a PostgreSQL para acceso concurrente real
- `config.py`: pool de proxies y configuración de workers

---

## Q6 — Integración de pool de proxies rotativos

### Cambios concretos en el código

**1. Definir el pool en `config.py`:**

```python
PROXY_POOL = [
    {"server": "http://proxy1:port", "username": "u", "password": "p"},
    {"server": "http://proxy2:port", "username": "u", "password": "p"},
    # ...
]
```

**2. Modificar `configure_sessions()` en `scraper.py`:**

```python
def configure_sessions(self, manager: SessionManager) -> None:
    proxy = proxy_pool.get_proxy()   # obtener próximo proxy disponible
    manager.add(
        "search",
        AsyncStealthySession(
            headless=True,
            network_idle=True,
            timeout=45000,
            proxy=proxy.url,         # Scrapling acepta proxy por sesión
        ),
        default=True,
    )
```

**3. Tracking de salud del proxy:**

```python
from dataclasses import dataclass, field
from datetime import datetime

@dataclass
class ProxyState:
    config: dict
    failures: int = 0
    last_failure: datetime = None
    blocked: bool = False

class ProxyPool:
    def __init__(self, proxies: list[dict]):
        self.pool = [ProxyState(p) for p in proxies]

    def get_proxy(self) -> ProxyState:
        available = [p for p in self.pool if not p.blocked]
        if not available:
            raise RuntimeError("All proxies blocked")
        # Round-robin entre los disponibles
        return min(available, key=lambda p: p.failures)

    def report_failure(self, proxy: ProxyState, status_code: int) -> None:
        proxy.failures += 1
        proxy.last_failure = datetime.utcnow()
        # 403 o respuesta sin __NEXT_DATA__ = proxy bloqueado
        if status_code in (403, 429) or proxy.failures >= 3:
            proxy.blocked = True
            logger.warning("Proxy %s blocked — removed from rotation", proxy.config["server"])
```

**4. Detección de bloqueo:**  
El método `is_blocked()` del Spider ya detecta 403/429, títulos "Access Denied" y respuestas sin datos. Extender para que cuando `is_blocked()` retorne `True`, además de reintentar, reporte el proxy activo como bloqueado y recree la sesión con uno diferente.

**5. Reincorporación de proxies:**  
Un background task que cada 30 minutos prueba los proxies bloqueados con una request simple a Zillow. Si responde 200, desbloquear y reincorporar al pool.

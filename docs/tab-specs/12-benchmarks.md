# Especificación de mejora — Tab 🏆 Benchmarks

> Fecha: 2026-08-17 · Revisada 2026-12-02 (T-329: la pestaña tal como es hoy, tras T-038, T-047, T-069 y T-071) · Estado: borrador para revisión · Ámbito: `src/web/dashboard/components/benchmarks_tab.py` + `src/etl/benchmarks/`

## 1. Diagnóstico actual

### 1.1 Propósito y arquitectura

Leaderboards de modelos AI, todo **sin clave**: 5 subtabs — 🌐 Ranking comunitario (el tablón de texto de LMArena), 🧪 LiveBench, 🆕 Modelos nuevos (el feed de OpenRouter), 🏆 BridgeBench.ai (V3: 30 modelos en nueve ejes) y 📊 Ranking de modelos (OpenRouter × models.dev × LMArena, con dos subpestañas: 🤖 Ranking de LLM y 🎨 Arena de imagen). Tablas con medallas y celdas coloreadas. **Un callback** (`register_benchmarks_callbacks`): la vista del ranking de modelos — búsqueda, orden y filtro open/proprietary, una salida.

- Componente: `benchmarks_tab.py` (1.335 líneas en un fichero).
- ETLs (los 4 registrados en `src/etl/benchmarks/`):
  - `model_leaderboard_etl.py` (T-038) → OpenRouter (`/api/v1/models`, con el Índice de Inteligencia que OpenRouter republica de Artificial Analysis), models.dev y LMArena por el servidor de datasets de Hugging Face. Escribe `model_leaderboard_latest.json`, `llm_leaderboard.json` y `arena_image_latest.json`, cada uno en cuanto tiene sus fuentes; validados contra `src.models.benchmarks`.
  - `livebench_etl.py` (T-069) → LiveBench a través de browserless → `livebench_latest.json`.
  - `openrouter_models_etl.py` (T-071) → el feed de modelos nuevos de OpenRouter → `openrouter_models_latest.json`.
  - `bridgebench_etl.py` (T-047) → la página de V3 de bridgebench.ai con un GET plano (browserless solo si no trae filas) → `bridgebench_<categoría>.json`.
  - `artificial_analysis_etl.py` **ya no existe**: la API v2 respondía 401 sin una clave de pago (T-019, T-038 cerrada 2026-12-02). Artificial Analysis solo aparece ya como el nombre del índice que OpenRouter publica y la pestaña acredita.

### 1.2 Bugs y deuda (priorizados)

| # | Severidad | Problema | Estado |
|---|---|---|---|
| B1 | **P0** (UI) | `_fmt_score` definido dos veces | Hecho: queda una sola definición. |
| B2 | **P0** | El hint apuntaba a `api/v1/benchmarks/artificial-analysis`, ruta inexistente | Hecho: el hint y la ruta desaparecieron con la fuente. |
| B3 | P1 | BridgeBench roto upstream | Hecho (T-037, T-047): V3, 30 modelos en nueve ejes. |
| B4 | P1 | Lógica interactiva muerta | Hecho para el ranking de modelos (búsqueda, orden, filtro open/proprietary en un callback); la arena de imagen sigue estática. |
| B5 | P2 | Muerte por mil cortes; ETLs fuera de `BaseETL` | Pendiente; los ETLs de la pestaña son módulos con `main()` (el estilo mayoritario). |
| B6 | P2 | Sin historial comparativo, sin series de precio | Pendiente (BM1). |

## 2. Fuentes de datos adicionales

| Fuente | Tipo / API | Qué aporta | Esfuerzo | Prioridad |
|---|---|---|---|---|
| **SWE-bench Verified leaderboard** (datos en `swe-bench.github.io`, fuente JSON/CSV pública) | JSON/CSV | El estándar de coding agents — muy alineado con el uso dev del usuario | Bajo | ⭐⭐⭐ |
| **Aider LLM leaderboard** (`aider.chat/docs/leaderboards`) | Scrape/JSON | Edit-code ability (polyglot) que otros benches no cubren | Bajo | ⭐⭐ |
| **HF Open LLM Leaderboard** (datasets/spaces públicos) | Dataset | Modelos open-weights; filtro por idioma ES interesante | Medio | ⭐⭐ |
| **Epoch AI** (`epoch.ai/data` benchmarks públicos) | CSV/JSON | Frontier benchmarks longitudinales (GPQA, HLE) | Bajo | ⭐ |
| ~~LiveBench~~ · ~~OpenRouter rankings~~ | — | Ya integrados (T-069, T-038, T-071) | — | — |
| ~~Artificial Analysis: 4 endpoints ya definidos~~ | — | Retirado: la API exige clave de pago (T-038) | — | — |

## 3. Mejoras a funcionalidad existente

### M1 — Fix de formato y rutas (fix B1/B2)
Hecho.

### M2 — Decidir BridgeBench (fix B3)
Hecho (T-047). Queda por decidir si SWE-bench entra como sexta fuente.

### M3 — Activar la interactividad latente (fix B4)
Hecho en el ranking de modelos (T-038). Pendiente en la arena de imagen: orden y filtro con el mismo patrón (un callback, una salida por componente).

### M4 — Partir el fichero
`benchmarks_tab/` paquete con `community_leaderboard.py`, `model_leaderboard.py`, `livebench.py`, `bridgebench.py` + `shared.py` (`_fmt_score`, `_score_cell`, medallas). Facilita M3 y cumple la convención de isolación por componente.

### M5 — Limpieza (fix B5)
Pendiente.

## 4. Funcionalidades nuevas propuestas

### BM1 — Series temporales de precio/capacidad
**Objetivo:** ver la evolución "inteligencia por dólar" en el tiempo.
**Datos:** los snapshots datados de `model_leaderboard_latest.json` y los tablones de LMArena.
**UI:** subtab "Trends": gráfica línea (precio mediano por mes; índice mediano; ratio inteligencia/precio) + tabla de deltas por modelo entre snapshots.
**Aceptación:** al menos 2 puntos temporales; tooltip con modelo/valor.
**Esfuerzo:** M.

### BM2 — Comparador de modelos (2–4 side-by-side)
Checkbox en tablas → vista comparación columna-por-modelo con heat-map por celda (reutiliza `_score_cell`). Coste total estimado para carga de trabajo configurable (inputs × precio). Esfuerzo: M.

### BM3 — "Best for…" recomendador
Selección de caso de uso (coding local / API barata / visión / imagen) → ranking compuesto según pesos sobre los campos existentes + filtro open_weights y contexto. 1 callback. Esfuerzo: B–M.

### BM4 — Modalidades de voz y vídeo
Sin Artificial Analysis no hay fuente agregada sin clave para TTS, texto a vídeo o imagen a vídeo. Solo si aparece una pública: un ETL y una subpestaña con el patrón de render existente. Esfuerzo: B por subtab.

### BM5 — Cross-link con News/ArXiv
Nombre del modelo como link → búsqueda prefijada en News global search y ArXiv. Convierte el tab en entrada de investigación. Esfuerzo: B.

## 5. Recomendaciones y roadmap

| Horizonte | Acciones |
|---|---|
| **Quick wins** | M4 partir fichero, BM5 cross-links |
| **Corto plazo** | M3 en la arena de imagen, SWE-bench (⭐⭐⭐), BM1 series temporales |
| **Medio plazo** | M5 limpieza |
| **Estratégico** | BM2 comparador con coste de carga de trabajo, BM3 recomendador de caso de uso; consolidar "benchmarks" como capa de referencia citable desde Deals/Videos (¿qué modelo mola ahora?) |

**Criterios de éxito:** 5/5 subtabs con datos reales; búsqueda, orden y filtro operativos en el ranking de modelos y en la arena de imagen; 0 funciones duplicadas; ≥1 gráfica de evolución temporal.

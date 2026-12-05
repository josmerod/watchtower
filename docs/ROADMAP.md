# Watchtower — Roadmap

> Horizonte priorizado de trabajo, derivado del valor entregado y de los gaps
> observados. La ejecución vive en `docs/TASK_BOARD.md`; el historial en
> `docs/TASK_BOARD_ARCHIVE.md`; el feedback del usuario en `docs/FEEDBACK.md`.
>
> > Estado al 2026-12-05, de madrugada (tras desplegar T-359 —el PR 99, a las 02:12:33 CET, el cuarto
> despliegue de la cola— se actualizaron las filas Pipeline, Calidad y Despliegue, el párrafo de lo
> cerrado y los horizontes); antes, por la noche del 2026-12-04 (tras desplegar la cola de la oleada
> 10 —los PR 89 a 97, en tres despliegues entre ciclos, con ensayo en el servidor antes del primero:
> a las 15:11 y 16:59 CET del 2026-12-03 y a las 23:32 del 2026-12-04— se actualizaron las filas
> Pipeline, Investigación, API, Calidad y Despliegue, los párrafos de lo cerrado y los horizontes);
> antes, de madrugada el día anterior (tras desplegar la oleada 10 —los PR 80 a 87,
> entre las
> 21:36 CET del 2026-12-02 y las 05:00 CET— se actualizaron las filas Pipeline, Investigación,
> Territorio, Juegos y cursos, API, Observabilidad, Calidad y Despliegue, los bloques E y F y los
> horizontes); antes, por la mañana del 2026-12-02, tras desplegar la oleada 9 —los PR 72, 73, 74 y 75, a las
> 07:44, 08:36 y 09:54 CET— y fusionar sin despliegue los PR 76 (10:05 CET), 77
> (10:35 CET) y 79 (11:23 CET), se actualizaron las filas Pipeline, Mercados, Comunidad, Seguridad,
> Territorio, Juegos y cursos, Observabilidad, Calidad y Despliegue, el bloque E y los
> horizontes); antes, de madrugada, tras fusionar el PR 70 a las 06:03 CET, sin despliegue,
> se actualizaron la fila Calidad, el bloque E y los horizontes); antes, tras el despliegue de
> la parte 3b de la
> oleada 7 y de la oleada 8 de Valencia, a las 04:04 y a las 05:02 CET, se actualizaron
> las filas Pipeline, Territorio, Calidad y Despliegue, el bloque E y los horizontes); de
> madrugada, tras el despliegue de las partes 2 y 3 de
> la oleada 7, a las 20:26 CET del 2026-12-01 y a las 00:47 CET, se actualizaron las
> filas Pipeline, Investigación, Territorio, Observabilidad, Calidad y Despliegue
> y los bloques A, B, C, D, E, F y los horizontes); por la tarde del 2026-12-01, tras
> el despliegue de la parte 1 de la
> oleada 7, a las 18:06 CET, se actualizaron las filas Pipeline, Comunidad,
> Seguridad, Territorio, Juegos y cursos, API, Observabilidad, Calidad y
> Despliegue y los bloques D, E, F y los horizontes; a mediodía, tras el de la
> parte 3 de la oleada 6, a las 11:30 CET, Pipeline, Territorio, Observabilidad,
> Calidad y Despliegue y los bloques E y F; por la
> oleada 6, a las 11:30 CET, Pipeline,
> Territorio, Observabilidad, Calidad y Despliegue y los bloques E y F; por la
> mañana, tras el de la parte 2 a las 08:10 CET, Pipeline, Comunidad, Juegos y
> cursos, Observabilidad, Calidad y Despliegue y los bloques E y F; de
> madrugada, Pipeline, Fuentes tech, Comunidad, Territorio, Juegos y cursos,
> API, Observabilidad, Calidad y Despliegue y los bloques E y F; el 2026-11-27
> por la noche y el 2026-11-28 por la mañana, las demás y los bloques A, B, E y
> F). Las cifras de la primera sección se midieron el
> 2026-11-24 contra la API del contenedor recién desplegado, salvo las que
> llevan su propia fecha; no se heredan de versiones anteriores de este
> documento.

## 1. Dónde estamos (valor entregado, con evidencia)

| Área | Qué existe hoy | Evidencia (2026-11-24) |
| :--- | :--- | :--- |
| **Pipeline** | 125 entradas en el orquestador (122 ETLs, 2 watchers, 1 miner) más el watcher de frescura tras el pool: **126 scripts por ciclo** desde el PR 93 (2026-12-03: alphaXiv sin clave, → **T-355, cerrada**), 125 desde la oleada 10 (2026-12-02: `aa-dev` de YouTube va en dos grupos, `main_0` y `main_1`; antes, en la parte 3 de la oleada 7, entró el ranking de modelos sin clave y salieron Artificial Analysis y el viejo ranking de LLM, y la parte 2 añadió las convocatorias de la GVA); cada 2 horas, 5 workers desde la oleada 10 (antes 4); desde el PR 92 los ETL que piden por la sesión de `BaseETL` reutilizan una sesión HTTP por ejecución en vez de construir una por petición, y la cierran al terminar (T-353, cerrada el 2026-12-03: quince accesos en nueve módulos, el de la propia clase entre ellos; diecisiete en diez desde el PR 99, con los dos del ETL de ADHD, cuyas peticiones no tenían espera máxima); y desde el PR 99 los 35 ETL de la familia que van en el ciclo pasan por el `run()` de la base, `adhd_publications_etl` incluido, que lo pisaba y se tragaba sus errores (T-359, cerrada el 2026-12-05) | Tras el despliegue de las 00:47 CET del 2026-12-02 (`540743a`): `Successful: 124 \| Failed: 0` en el primer ciclo (00:47:06→01:05:48 CET, 1112 s, `Found 123 ETL scripts`): YouTube volvió a mandar: `main_1` (`aa-dev` solo, 430 vídeos) 987 s y `main_2` (cuatro temas, 285 vídeos) 746 s, los dos grupos diarios omitidos por estar al día; el ranking de modelos 78,3 s y OpenAlex 46,8 s; `arxiv` y `pluralsight_courses` terminaron sin registros por primera vez seguida (a la tercera cuentan como fallo) Antes, con el código de la parte 2 (`ef1ca75`, desplegado a las 20:26 CET del 2026-12-01): `124 \| 1` en el primer ciclo (20:26:06→20:52:44 CET, 1.598 s, con los dieciséis temas de YouTube pendientes) y `124 \| 1` en 1.111,1 s (22:53→23:11:34 CET) en régimen; `120 \| 1` tras el de las 18:06 CET (`a7648fb`, 1.824 s), `119 \| 1` tras el de las 11:30 CET (`5584d3a`, 1.788 s), `120 \| 0` tras el de las 08:10 CET (`89938b2`, 2.391 s), `113 \| 0` tras el de las 06:01 CET (`7d7546c`, 2.804 s) y `104 \| 0` tras el del 2026-11-28 a las 09:47 CET (`69dd89e`, 2780,5 s). Los anteriores: `108 \| 0` en 2799 s (2026-11-26) y `109 \| 0` en 2813 s (2026-11-24). Desde las 00:54 CET del 2026-12-02 la API de arXiv responde 403 a toda petición (ajena al repo) y el ciclo acaba `123 \| 1` mientras dure: el ETL de arXiv falla por la regla de la racha, que es como debe verse; el watcher ya no pierde su estado con ello (→ **T-335, cerrada**); la etiqueta de la API (→ **T-336, cerrada** el 2026-12-02 con la oleada 10; la API de arXiv volvió a responder antes del ciclo de las 19:09 CET del 2026-12-02). Tras los despliegues de la oleada 9 (2026-12-02): `Successful: 123 \| Failed: 1` en 1073,7 s (07:44:17→08:02:19 CET; `c20a6fa`), `122 \| 2` en 1080,5 s (08:36:37→08:54:45 CET; `237976a`; el 2 es arXiv y OpenAlex sin clave, a la tercera ejecución vacía, T-259) y `122 \| 2` en 1105,7 s (09:54:37→10:13:11 CET; `b1eafc3`; el mismo 2). Tras los despliegues de la oleada 10, con cinco workers y `aa-dev` en dos grupos: el primero (ciclo de las 21:36:20 CET del 2026-12-02, 2.771,4 s de pool, 122 de 125; con todos los temas de YouTube pendientes para los grupos nuevos; los tres fallos son `epic_free_games`, OpenAlex sin clave y `opensource_projects` por tiempo), en régimen 865,7 s (05:00:32 CET del 2026-12-03, 125 de 125), 862,5 s (07:15:07 CET, 125 de 125) y 1006,8 s (04:14:24 CET, 125 de 125), y 1251,5 s el día de los temas diarios (01:49:13 CET, 125 de 125; antes ≈1.540 s); en el de las 00:22:42 CET, 124 de 125 (OpenAlex) en 863,8 s, y en el de las 00:40:13 CET, 123 de 125 en 2202,9 s (OpenAlex y arXiv, que agotó sus 1.800 s dormido por la cuota de GitHub: → **T-344, cerrada**). Tras los tres despliegues de la cola de la oleada 10 (2026-12-03 y 2026-12-04): «Successful: 124 · Failed: 1» en 1079,2 s de pool, 125 filas (el fallo es OpenAlex sin clave, T-259) (`5c115a46`, 15:11:54 CET), «Successful: 125 · Failed: 1» en 904,6 s de pool, 126 filas: la nueva es `alphaxiv_trending_etl.py`, 0,8 s (el fallo, OpenAlex de nuevo, T-259) (`c9f17988`, 16:59:50 CET) y «Successful: 124 · Failed: 2» en 932,9 s de pool, 126 filas: los fallos son OpenAlex sin clave (T-259) y `opensource_projects_etl.py`, a la que GitHub respondió 403 sin token (→ **T-358**) (`1f33cafd`) y, tras el cuarto despliegue (el de T-359), «Successful: 125 · Failed: 1» en 861,8 s de pool, 126 filas; el 1 es `opensource_projects_etl` sin token de GitHub (T-358) (`60fdbfc3`) |
| **Fuentes tech** | Tech Radar de 23 fuentes y feed unificado «Todas»; News con 11 subtabs; la pestaña «Feeds» con siete (T-131, cerrada el 2026-12-01) | `/api/v1/radar` → JSON 200; `/api/v1/news` → 857 items de 22 fuentes (2026-12-01, datos del ciclo de las 06:01:24) |
| **Investigación** | ArXiv por categorías, HF Daily Papers con citas (OpenAlex, CrossRef de respaldo), tab de benchmarks con cinco fuentes: ranking comunitario, LiveBench, «Modelos nuevos», BridgeBench V3 (T-047, cerrada) y el ranking de modelos sin clave de OpenRouter, models.dev y LMArena desde la parte 3 de la oleada 7 (T-038, cerrada el 2026-12-02); y alphaXiv sin clave desde el PR 93 (→ **T-355, cerrada** el 2026-12-03): los artículos en tendencia de su portada como segunda subpestaña de ArXiv Research, con su fuente en `/api/v1/arxiv` | `/api/v1/benchmarks` → 90 modelos (los tres rankings de BridgeBench) (2026-12-02, contra la API pública). En la URL pública tras el despliegue de las 00:47 CET: las cinco fuentes con sus tablas (tablero comunitario de 122 filas, LiveBench 42, BridgeBench 30 en sus tres vistas, ranking de modelos con sus 100 primeras de 469, y arena de imagen de 88), sin problemas a 1366 ni a 390 px; tras el despliegue de la oleada 10: Kaggle sin clave con 99–100 conjuntos de datos reales donde la API pública servía dos inventados (→ **T-299, cerrada**), LiveBench con su versión (2026-11-06) y una copia por versión (→ **T-306, cerrada**), cada tabla de Arena con un tope de 90 s (→ **T-328, cerrada**) y el ETL de arXiv con la etiqueta de la API (→ **T-336, cerrada**), en 34–43 s por ciclo cuando la cuota de GitHub no lo detiene |
| **Mercados** | Tab 📈 Markets con las 50 primeras monedas de CoinGecko y cartera local que añade y borra posiciones (T-186) | 50 monedas; en la URL pública (2026-11-27) «💼 Mi cartera» añade una posición con su valor al precio actual y la elimina — Añadir y Eliminar no hacían nada desde el 2026-09-10 — y «BTC Dominance» sale sin signo (58.75%, T-188); las cifras abreviadas en la escala española desde la oleada 9 (T-292, cerrada el 2026-12-02): en la URL pública los sufijos `K`, `M`, `mil M` y `B`, ninguno `T`, y el glosario bajo la tabla |
| **Comunidad** | Pulso reddit por RSS; Knowledge Garden con Trendshift en tres periodos (T-134, T-224), XTeink (T-133) e «Impresión 3D» con Printables y MakerWorld (T-152), las cifras de GitHub bajo cada fila de Open Source (T-204) y una sola tabla en la página (T-168); la pestaña «Skills & MCPs» con skills.sh, Linkly, Smithery, mcp.so, el registro MCP de GitHub y Artifacta (T-141 y T-250, cerradas el 2026-12-01) | `/api/v1/knowledge-garden` → JSON 200 con 12.774 registros de 22 fuentes, paginados con `offset` desde la parte 1 de la oleada 7 (T-246, cerrada). En la URL pública (2026-12-01): «Trendshift» 25 filas en cada periodo, «XTeink» 15, «Impresión 3D» 44 + 44; «Open Source» «Mostrando 50 de N»; tras el despliegue de las 08:10 CET, Skills & MCPs 50 filas en cada subtab («Se muestran 50 de 600 · Página 1 de 12» en skills.sh, «50 de 100 · Página 1 de 2» en las demás) y 30 en GitHub MCP; tras el de las 18:06 CET, Skills & MCPs con 50 filas en skills.sh («Se muestran 50 de 600 · Página 1 de 12») y 30 en GitHub MCP y ``/api/v1/knowledge-garden` → JSON 200, paginado con `offset``; tras el despliegue de las 09:54 CET del 2026-12-02 (oleada 9, parte B), el paginador del jardín a 390 px con sus dos botones en una línea y la información debajo (T-293, cerrada), los buscadores de Feeds, News, Videos y Knowledge Garden midiendo lo que su caja (T-289, cerrada: 845 a 1311 px a 1366 y de 330 a 362 px a 390) y los colores de actividad de 4chan Generals, relativos a cada tablón y con su leyenda (T-287, cerrada: 54 celdas en verde, 33 en ámbar y 23 sin color en 14 tablones) |
| **Seguridad** | CISA KEV, 3 feeds RSS, advisories OSV del propio stack y EOL del stack (endoflife.date); «Últimos CVE» del feed de la NVD con el control de severidad mínima y su enlace a NVD desde la parte 1 de la oleada 7 (T-261, cerrada el 2026-12-01) | 130 items (60 KEV, 70 noticias), 33 advisories OSV de severidad alta o crítica; «Últimos CVE»: «Mostrando 17 de 50» con el control de severidad mínima; el ETL guardó 50 CVE (2026-12-01, tras el despliegue de las 18:06 CET); desde la oleada 9 los CVE que la NVD marca «Rejected» se descartan en el ETL (T-269, cerrada el 2026-12-02) y el «Resumen» de KEV se dibuja en español sin tocar el dato de la API (T-294, cerrada el 2026-12-02: en la URL pública, 60 resúmenes sin la cola en inglés) |
| **Territorio** | Eventos en València con diecisiete agendas y cuatro vistas —lista, calendario del mes, «Para ti» y mapa con Leaflet y OpenStreetMap—, filtros y «Nuevos desde tu última visita» (T-143, T-219, cerradas); el mapa encaja la vista en València con «Ver todos», el ETL lee el recinto y la categoría en la ficha del evento y el feed de cultura de la UPV es una agenda más (T-265, T-262 y T-264, cerradas el 2026-12-01); la franja «Hoy en València» y las ofertas permanentes escondidas; la cartelera del día de los 11 cines de la ciudad en «🎬 Cine» (T-151, T-223); ayudas públicas de ocho portales con filtro de territorio (T-142, T-216 y T-245, cerradas) | `/api/v1/valencia/events` → JSON 200 (`count` 815, 200 `items` como mucho, 109 con coordenadas; generado a las 11:33 CET del 2026-12-01); `/api/v1/spanish-aid/records` → 1.731 registros de 7 portales (2026-12-01) y 1.831 registros de 8 portales (2026-12-02, con las convocatorias de la GVA). Tras el despliegue de las 07:44 CET del 2026-12-02 (oleada 9, parte A): el estado «Próxima» para una convocatoria cuyo plazo no ha empezado (T-305, cerrada el 2026-12-02; en la URL pública las 25 convocatorias de la página están abiertas, así que ninguna lo enseña hoy). En la URL pública tras el despliegue de las 11:30 CET: Valencia Events con la franja «Hoy en València» (14 eventos hoy, 95 en los próximos 7 días, 22 nuevos desde ayer) y «Ver hoy»; Ayudas Públicas: 28 convocatorias abiertas, 1.096 subvenciones concedidas, 72.369.977,24 € y 7 de 7 portales con datos («Mostrando 1–25 de 1.731 · Página 1 de 70») y el filtro de territorio (Godella: 543); Cine, 29 días en 2 filas y «Todo el día» con 47 películas plegadas. Tras el de las 18:06 CET: el mapa con 72 marcadores y «3 eventos están fuera de esta vista» («12» a 390 px), «Hoy en València» con 13 eventos hoy y 96 en los próximos 7 días, la tabla con 25 filas y «Ver hoy»; Ayudas Públicas con 1.731 registros de 7 portales («Mostrando 1–25 de 1.731 · Página 1 de 70»; Godella, 543); y tras el de las 05:02 CET del 2026-12-02, la oleada 8 de Valencia (→ **T-278 a T-282 y T-284, cerradas**): `Successful: 123 \| Failed: 1` en 1075,2 s (05:02:14→05:24:18 CET del 2026-12-02; el 1 es arXiv, cuya API sigue con 403), 108 frescas, 1 obsoleta y 7 críticas, la sonda de T-278 en la URL pública 10 de 10, el chequeo estricto de extras de Valencia 18 de 19 (el que falta es anterior a T-278), el pase de todas las pestañas 0 problemas dos veces y ninguna línea «Slow render» en el log del dashboard desde las 00:49; tras el despliegue de la oleada 10, los 81 registros de València de la lista «en tramitación», sin fecha de publicación, ordenados por la de su primer avistamiento (→ **T-307, cerrada**), y T-283 cerrada por decisión del usuario (823 eventos, 775 con coordenadas y 48 sin, a las 07:44 CET del 2026-12-03) |
| **Juegos y cursos** | Ofertas, paquetes y regalos de IsThereAnyDeal y paquetes de Humble con fecha y recuento reales (T-192, T-193 y T-195); tres trackers en su subtab (T-139, T-140): la eShop japonesa en yenes y en euros al tipo del BCE del día (T-225), la selección diaria de Instant Gaming y tarjetas regalo con España por defecto; Fanatical con la clave del usuario; Metacritic y GOG fuera (T-196); cursos de varios proveedores, con LinkedIn Learning desde la parte 1 de la oleada 7 (T-124, cerrada el 2026-12-01); «Precios», el watch de precios sobre Chollometro, Amazon (camelcamelcamel) y ShopMania (T-145 y T-251, cerradas el 2026-12-01): pestaña privada, no sale en la URL pública y sus reglas tampoco en Notifications; sin lista de productos todavía | `/api/v1/games` → 474 items (2026-12-01). En la URL pública: Key Shops 16 filas, Gift Cards 8, Nintendo eShop JP 88 (de 180 ofertas, a 50 % o más); tras el despliegue de las 18:06 CET del 2026-12-01, Learning con LinkedIn Learning (la subtab «LinkedIn Learning» con 50 filas y 470 cursos guardados en el primer ciclo) y «Precios» fuera de la barra; la columna «Región» en español desde la oleada 9 (T-297, cerrada el 2026-12-02: «España», «Europa» y `N/A` en la URL pública), y la tarjeta de «por debajo del objetivo» de «Precios» pliega el resto a partir del quinto (T-257, cerrada el 2026-12-03; pestaña privada, sin lista en producción) |
| **API** | FastAPI con 21 rutas GET (20 bajo `/api/v1` y `/health`), documentación in-app; `/api/v1/spanish-aid/records` desde el 2026-12-01 (T-142); `/api/v1/knowledge-garden` con `offset` y el CORS con `localhost` y la URL pública por defecto, sin direcciones en el repo, desde la parte 1 de la oleada 7 (T-246 y T-115, cerradas el 2026-12-01) | Las rutas GET contestan JSON 200 contra la API pública (2026-12-01; `/api/v1/search` pide `q` y contesta 422 sin él); `/api/v1/spanish-aid/records` → 1.731 registros de 7 portales el 2026-12-01 y 1.831 registros de 8 portales el 2026-12-02, con la atribución de la BDNS; `offset` contesta 200 contra la API pública; desde la oleada 10, las preguntas de Stack Exchange y los elementos de GitHub Trending fechados por el campo que los fecha, y `/api/v1/spanish-aid/records` ordenando los registros sin fecha por su primer avistamiento (T-307, cerrada el 2026-12-02); desde la cola de la oleada 10, el dashboard contesta 404 a un camino que no existe, `/api/v1/*` bajo su nombre incluido, en vez de la página con un 200 (T-348, cerrada el 2026-12-03), y `/api/v1/arxiv?source=alphaxiv_trending` sirve los artículos en tendencia de alphaXiv (T-355, cerrada el 2026-12-03) |
| **Observabilidad** | DataFreshnessWatcher + card 🩺 en Metrics (los detalles de un error se abren desde su fila desde la oleada 9, T-286, cerrada el 2026-12-02, y abrir la pestaña ya no gasta una petición de Notifications, T-290, cerrada); retención de snapshots (`keep_last=30`); vigila las 21 fuentes de News, los feeds de Games, Open Source, Trendshift, los trackers, el cine, Valencia y, desde el 2026-12-01, todos los ficheros de Knowledge Garden y de Feeds, Epic free, los portales de ayudas (uno por entrada desde la parte 2 de la oleada 7), STL y el estado de YouTube (T-176, T-192, T-204, T-213) y las seis fuentes de Skills & MCPs y la entrada condicionada del watch de precios (`requires`: solo se juzga cuando existe la lista del usuario); desde la parte 1 de la oleada 7, la página de la NVD y LinkedIn Learning, y las fuentes cuyo fichero no existe se cuentan aparte (`missing`; T-249, cerrada); desde la parte 2, los 22 ficheros que faltaban —ArXiv, BridgeBench, «expanded», plataformas de IA, Valencia local— y los tres del ranking de modelos desde la parte 3 (T-234, cerrada); desde el 2026-12-05, Uneed juzgada por la antigüedad de su fichero (PR 102, T-362) y Lifetimo, el radar de Product Hunt y LiveBench igual (PR 103, T-363), con una guarda que ata esos tres caminos vigilados al guion que escribe su fichero | 116 entradas con 108 frescas, 1 obsoleta (`llm_leaderboard`: el tablero de texto de LMArena no se publica desde hace 10 días y su regla de contenido lo marca a los 10) y 7 críticas (los seis ficheros de Reddit y HypeURLs a las 342 h sin renovarse, y XTeink sin fichero) (2026-12-02, tras el primer ciclo con la parte 3 de la oleada 7, 00:47:06→01:05:48 CET); antes, 114 entradas con 107 frescas, 0 obsoletas y 7 críticas (los seis ficheros de Reddit y HypeURLs; tras el primer ciclo con la parte 2, 20:26→20:52:44 CET del 2026-12-01), 83 / 0 / 7 con 90 entradas (tras el de las 18:06 CET del 2026-12-01), 81 / 0 / 7 a las 11:59 y a las 08:54, 72 / 0 / 7 a las 06:48, 45 / 0 / 5 el 2026-11-28 y 20 / 0 / 3 el 2026-11-24, con listas más cortas; tras los ciclos de las 08:54 y 10:13 CET del 2026-12-02 (oleada 9), 108 frescos, 1 obsoleto (llm_leaderboard) y 7 críticos (los cinco de Reddit, homelab y hypeurls); tras el de las 07:15 CET del 2026-12-03 (oleada 10; leído a las 07:44), 117 entradas con 109 frescas, 1 obsoleta (`llm_leaderboard`, 271 h) y 7 críticas (los seis ficheros de Reddit y HypeURLs, a las 373 h sin renovarse, y XTeink sin fichero); tras el despliegue de las 09:59 CET del 2026-12-05 (T-362 y T-363), 122 entradas con 114 frescas, 1 obsoleta (`llm_leaderboard`, 321 h) y 7 críticas (los seis ficheros de Reddit y HypeURLs, a las 423 h sin renovarse, y XTeink sin fichero), con las filas nuevas de Uneed, Lifetimo, el radar de Product Hunt y LiveBench en `fresh` (leído a las 10:18 CET, tras el primer ciclo con ese código) |
| **Calidad** | Suite de 5152 passed, 9 skipped, 0 warnings tests, Ruff, mypy, hooks de commit y push, CI que construye la imagen desplegada y corre la e2e en Chromium, Firefox y WebKit desde la parte 3 de la oleada 7 (T-266, cerrada); sin avisos de pytest desde la parte 3b (T-263, cerrada); la CI cachea los navegadores de Playwright desde el PR 70 (T-332, cerrada) y las librerías del sistema de los tres motores se instalan aparte, como root y dentro del árbol de `timeout`, desde el PR 77 (T-338, cerrada; el PR 76 lo intentó con `--kill-after` y una espera a `apt-get`, y no bastó), y los `.deb` de esas librerías en la caché de Actions desde el PR 79 (T-341, cerrada: el espejo de apt del runner sirvió los 138 MB a 70–150 kB/s cuatro veces ese día); el hook de pre-push corre la suite en dos mitades desde el PR 85 (T-343, cerrada: 5,0 y 3,9 GB en el pico de cada mitad, frente a 6,9–7,8 GB en un proceso), una guarda exige que todo módulo de terceros que `src` importe venga de las dependencias de ejecución de `uv.lock` (PR 82: `filelock` llegaba con `pre-commit` y la imagen candidata no lo tenía), la e2e corre sobre una raíz temporal vacía (T-275), un solo camino para la raíz del proyecto (T-323), un reloj para los tests que leen el calendario (T-320) y las corrutinas de los tests por un ayudante (T-321), todas cerradas con la oleada 10; todos los módulos de `src` toman su logger con `get_logger` (T-333, cerrada el 2026-12-03: quedaban 94); Ruff y mypy a 3.11 desde el PR 73 (T-304, cerrada); dos tests que tocaban la raíz real y dos scripts `verify_*` fuera de la suite, corregidos (T-288 y T-324, cerradas); importar el dashboard no escribe en el log (T-322, cerrada); `board_check.py` revisa los documentos de tareas antes de cada commit (T-137); desde el 2026-12-01 el guard de T-218 en la suite y la suite sin esperas de reintento (T-235) | CI en Linux de la oleada 10: ``4880 passed, 7 skipped, 7 subtests passed in 195.43s`` (PR 80, `ci` en 4 min 17 s), ``4891 passed, 8 skipped, 7 subtests passed in 198.24s`` (PR 81, `ci` en 4 min 33 s), ``4892 passed, 8 skipped, 7 subtests passed in 203.06s`` (PR 82, `ci` en 6 min 51 s), ``4896 passed, 8 skipped, 7 subtests passed in 206.75s`` (PR 83, `ci` en 4 min 48 s), ``4905 passed, 8 skipped, 7 subtests passed in 220.07s`` (PR 84, `ci` en 4 min 35 s), ``4916 passed, 8 skipped, 7 subtests passed in 199.55s`` (PR 85, `ci` en 4 min 09 s), ``4970 passed, 8 skipped, 7 subtests passed in 248.38s`` (PR 86, `ci` en 5 min 05 s), ``4979 passed, 8 skipped, 7 subtests passed in 210.37s`` (PR 87, `ci` en 4 min 56 s) y ``4979 passed, 8 skipped, 7 subtests passed in 207.07s`` (`main` tras el PR 87, `ci` en 4 min 20 s); y con la cola de la oleada 10, ``4993 passed, 8 skipped, 7 subtests passed in 215.65s`` (PR 89, `ci` en 4 min 39 s), ``5007 passed, 8 skipped, 7 subtests passed in 206.06s`` (PR 90, `ci` en 4 min 52 s), ``5007 passed, 8 skipped, 7 subtests passed in 249.71s`` (PR 91, `ci` en 5 min 9 s), ``5011 passed, 8 skipped, 7 subtests passed in 205.60s`` (PR 92, `ci` en 4 min 52 s), ``5040 passed, 8 skipped, 7 subtests passed in 207.10s`` (PR 93, `ci` en 4 min 38 s), ``5048 passed, 8 skipped, 7 subtests passed in 210.29s`` (PR 94, `ci` en 4 min 24 s), ``5052 passed, 9 skipped, 7 subtests passed in 212.64s`` (PR 95, `ci` en 5 min 2 s), ``5071 passed, 9 skipped, 7 subtests passed in 213.32s`` (PR 96, `ci` en 4 min 28 s), ``5071 passed, 9 skipped, 7 subtests passed in 205.23s`` (PR 97, `ci` en 4 min 43 s), ``5071 passed, 9 skipped, 7 subtests passed in 228.13s`` (`main` tras el PR 97, `ci` en 5 min 0 s), ``5083 passed, 9 skipped, 7 subtests passed in 208.70s`` (PR 99, `ci` en 4 min 33 s), ``5083 passed, 9 skipped, 7 subtests passed in 244.94s`` (`main` tras el PR 99, `ci` en 5 min 5 s), ``5105 passed, 9 skipped, 7 subtests passed in 207.41s`` (PR 102, `ci` en 4 min 35 s), ``5105 passed, 9 skipped, 7 subtests passed in 245.91s`` (`main` tras el PR 102, `ci` en 5 min 5 s), ``5152 passed, 9 skipped, 7 subtests passed in 181.29s`` (PR 103, `ci` en 4 min 6 s) y ``5152 passed, 9 skipped, 7 subtests passed in 222.00s`` (`main` tras el PR 103, `ci` en 4 min 33 s); en Windows, la suite entera en dos mitades bajo el tope de memoria del kernel (3.853 + 1.024 passed en el PR 80, 3.866 + 1.024 en el PR 81, 3.870 + 1.036 en el PR 84 y 3.913 + 1.051 en el PR 86; en la cola, 5 min 36 s en el push de T-353, 5 min 41 s en el de alphaXiv, 6 min 36 s en el de las rutas, 5 min 25 s en el segundo del log (el primero lo rechazó el hook: T-357), 5 min 17 s en el del renombrado, 4 min 49 s en el de las hojas , 5 min 14 s en el de los estados ocultos y 5 min 58 s en el de T-359 y 4 min 14 s en el del PR 103); antes, `4785 passed, 9 skipped en 173 s (2:53, con el tope de memoria del job)` en Windows (2026-12-02, sobre `dd72062`) y otra vez en el hook de push del PR 75; CI en Linux ``4788 passed, 9 skipped, 7 subtests passed in 169.75s`` (PR 75, `ci` en 3 min 41 s), ``4788 passed, 9 skipped, 7 subtests passed in 133.47s`` (PR 76, `ci` en 5 min 10 s) y ``4788 passed, 9 skipped, 7 subtests passed in 176.40s`` (PR 77, `ci` en 3 min 48 s; las librerías de los motores, 29 s al primer intento, como root), ``4788 passed, 9 skipped, 7 subtests passed in 151.83s`` (PR 78, `ci` en 20 min 37 s con el espejo de apt lento: las librerías, 17 min 37 s) y ``4788 passed, 9 skipped, 7 subtests passed in 147.53s`` (PR 79, `ci` en 3 min 33 s, caché fría con el espejo rápido) y ``4788 passed, 9 skipped, 7 subtests passed in 152.17s`` (su reejecución con la caché caliente: apt sin nada que bajar, las librerías en 25 s, `ci` en 3 min 20 s); antes, `4667 passed, 9 skipped en 198 s (3:17, con el tope de memoria del job)` en Windows (2026-12-02, sobre `66d1c0b`) y otra vez en el hook de push del PR 70; CI en Linux ``4667 passed, 9 skipped, 7 subtests passed in 151.65s`` (PR 70, `ci` en 3 min 31 s); antes, `4666 passed, 9 skipped en 174 s (2:54, con el tope de memoria del job)` en Windows (2026-12-02, sobre `4f6a333`) y otra vez en el hook de push del PR 68; CI en Linux ``4632 passed, 9 skipped, 7 subtests passed in 161.56s`` (PR 67, `ci` en 3 min 45 s) y ``4666 passed, 9 skipped, 7 subtests passed in 149.82s`` (PR 68, `ci` en 3 min 32 s y `build` en 1 min 1 s); `uv run mypy src` limpio sobre 324 ficheros (PR 68, y a `python_version = 3.11` desde el PR 73); `Docker Build` en verde sobre `main` en cada fusión; la CI de `main` falló tres veces el 2026-12-02 por el candado de `dpkg` del instalador de Playwright (tras los PR 73, 75 y 76) y vuelve a estar en verde desde el PR 77 (run 46852572978, en verde: `ci` en 3 min 17 s, las librerías en 35 s; T-338, cerrada). El espejo lento llegó después, en la CI del PR 78 (≈150 kB/s: 17 min 37 s, pasó al segundo intento), y de ≈115 kB/s para abajo no cabía: los `.deb` en caché desde el PR 79 (T-341, cerrada; run 46860735150, en verde: fría en el ámbito de `main`, 52 s con el espejo rápido). Antes: `4615 passed, 9 skipped, 4 warnings en 185 s (3:04, con el tope de memoria del job)` en Windows (sobre `81fa4b6`) y ``4615 passed, 9 skipped, 4 warnings, 7 subtests passed in 129.50s`` en la CI del PR 65 (la parte 3), con `mypy` limpio sobre 323 ficheros; `1:52` en Windows (2026-12-01, sobre `0f548f9`) y `4.184 passed, 8 skipped, 7 subtests en 77 s` en la CI del PR 62, con `mypy` limpio sobre 318 ficheros |
| **Despliegue** | `deploy.py` con etiqueta `previous`, espera de salud, rollback y reenvío de claves por lista cerrada; imagen sobre `python:3.11-slim` + uv fijado; archivo normalizado a LF y, desde la cola de la oleada 10, sin lo que git ignora ni los ficheros de entorno de cualquier carpeta (T-350, cerrada el 2026-12-03); los datos de NLTK en la carpeta que `NLTK_DATA` nombra (T-347, cerrada); una construcción larga cuando se mueve la base, aceptada por escrito (T-349, cerrada); copia diaria verificada de `data/` y `logs/` en un volumen propio desde el 2026-11-27 (T-106) | Contenedor `healthy`, `latest` y `previous` disponibles, rollback probado con SSH falso. Entre el 2026-11-27 y el 2026-12-03, veinticinco despliegues desde `main` entre ciclos: 01:36 CET (`b928fa1`, imagen `4c2e2732e449`), 10:49 CET (`b1841c2`, imagen `60180b9cdb72`), 13:07 CET (`e049c40`, imagen `e0793730de00`), 14:54 CET (`defdfc3`, imagen `5065b26ce8fc`), 16:44 CET (`15bcdb1`), 18:38 CET (`d81e728`, imagen `608d2531d03b`) y 20:35 CET (`50e639f`, imagen `a4dfa9218b02`) y 03:45 CET del 28 (`260bcf4`, imagen `fd5a68749990`), 07:21 CET (`ef9f9a3`, imagen `fcced961f688`) 09:47 CET (`69dd89e`, imagen `34f97aa1d3fd`) 06:01 CET (`7d7546c`, imagen `c59aa2d2dd7a`) 08:10 CET (`89938b2`, imagen `f0587c32d6ca`) 11:30 CET (`5584d3a`, imagen `756acbf02f35`), 18:06 CET (`a7648fb`, imagen `cf673568720c`), 20:26 CET (`ef1ca75`, imagen `953c371b6bbd`) y 00:47 CET del 2026-12-02 (`540743a`, imagen `6d92a3c46ae9`), 04:04 CET del 2026-12-02 (`1478e13`, imagen `6ce3eff4da02`) y 05:02 CET del 2026-12-02 (`4f6a333`, imagen `3e6b7d1068b6`), 07:44 CET del 2026-12-02 (`c20a6fa`, imagen `8ae7cc93d0e8`), 08:36 CET (`237976a`, imagen `2b78b0d8abc2`) y 09:54 CET (`b1eafc3`, imagen `baf10084d0bf`), los veintiuno con exit 0; y con la oleada 10, ≈21:36 CET del 2026-12-02 (`cfaada17`, tras `REHEARSAL OK` y sin log de despliegue guardado: lo prueba su ciclo de las 21:36:20 CET, con cinco workers y 125 filas), 00:40 CET del 2026-12-03 (`aaf06eae`), 01:49 CET del 2026-12-03 (`ad814ec4`) y 05:00 CET del 2026-12-03 (`30c66d28`, imagen `87d689bd5d86`), los tres últimos con exit 0 tras su espera de salud; y el 2026-12-03 a las 15:11:58 CET (`5c115a46`, imagen `1f87990503df`, tras `REHEARSAL OK` a las 14:17:31; 62 s), 16:59:59 (`c9f17988`, imagen `0d70b324b544`) y el 2026-12-04 a las 23:32:01 (`1f33cafd`, imagen `39f3bd5d976e`), los tres con exit 0 tras su espera de salud, `healthy`, md5 de los ficheros cambiados igual al commit y las novedades comprobadas en el navegador de la URL pública (Scavenging, ArXiv, modal de vídeo, búsqueda de News, Knowledge Garden, filtro de idioma y menús desplegables, fechas de Valencia, tarjetas de Ayudas, subtabs y botones a 480 px; y por la tarde-noche «Mi cartera», la exportación a CSV de News, la hora de GCP, el aviso de fuente callada, el texto plano de Knowledge Garden, el paginador de Videos y los tres subtabs de Games; y en la madrugada del 28 el radar, las gráficas de Metrics y de Ayudas, la barra principal, Learning con las credenciales retiradas, el desplegable de Tema de Videos y los subtabs de Scavenging; y en la mañana del 28 Open Source con sus cifras, la subtab Trendshift, los tres trackers de Games, la pestaña Cine con datos, los filtros y el aviso de nuevos de Valencia Events, la columna Retirada de Learning, los títulos de Metrics, el radar sin alias duplicados y Videos con una sola petición; y el 2026-12-01, tras el despliegue de las 06:01 CET, Feeds, Shopping + Scavenging, los siete portales de ayudas, Trendshift, XTeink e «Impresión 3D», Cine plegado, el filtro de Videos con su aviso, el radar, los iconos, las barras que se parten y el móvil a 390 px; y tras el despliegue de las 08:10 CET del 2026-12-01, Skills & MCPs y Precios; y tras el de las 11:30 CET, Valencia Events en sus cuatro vistas —lista, calendario, «Para ti» y el mapa con Leaflet y OpenStreetMap— y el paginador del móvil; y tras el de las 18:06 CET del 2026-12-01, la parte 1 de la oleada 7: «Precios» fuera de la URL pública (20 pestañas, respuesta 204 a quien la nombre), la página en español (`lang` = `es`: Learning, Games, ArXiv, Benchmarks, Metrics, Notifications, 4chan, Markets, Skills & MCPs, Security y el resumen semanal), «Últimos CVE» en Security («Mostrando 17 de 50» con el control de severidad), el aviso «Hay una versión nueva · Recargar» junto al botón de novedades, LinkedIn Learning en Learning (50 filas en su primera página; 470 cursos guardados), el radar sin nombres que se tocan a 1366, 1280, 1100 y 1000 px, el mapa de Valencia con «Ver todos» (72 marcadores, «3 eventos están fuera de esta vista»), Skills & MCPs con una sola tabla («Se muestran 50 de 600 · Página 1 de 12») y Ayudas Públicas sin cambio (1.731 registros de 7 portales)); y tras el de las 20:26 CET del 2026-12-01, la parte 2 de la oleada 7: `Successful: 124 \| Failed: 1` en 1.598 s (20:26:06→20:52:44 CET), BridgeBench «wrote 30 models (http)» en 0,9 s, las convocatorias de la GVA 100 registros en 27 s, 114 entradas de frescura con 107 frescas y 7 críticas, y «8 de 8 portales con datos» en la pestaña de ayudas; y tras el de las 00:47 CET del 2026-12-02, la parte 3: `Successful: 124 \| Failed: 0` en 1.112 s (00:47:06→01:05:48 CET del 2026-12-02), OpenAlex sin clave con 676 registros, el ranking de modelos escrito en 78,3 s (469 modelos, 187 con pesos abiertos; arena de imagen 88; tablero comunitario 122), 116 entradas de frescura con 108 frescas, 1 obsoleta y 7 críticas, y las cinco fuentes de Benchmarks sin problemas en la URL pública; y tras el de las 04:04 CET del 2026-12-02, la parte 3b: `Successful: 123 \| Failed: 1` en 1.088 s (04:04:41→04:22:58 CET del 2026-12-02; el 1 es arXiv, cuya API responde 403 desde las 00:54 CET), 108 frescas, 1 obsoleta y 7 críticas (116 entradas), la paleta del dashboard cambiada y comprobada en la URL pública (pase de Benchmarks 0 problemas, pase de todas las pestañas 0, chequeo estricto 91 de 91, chequeo de red 9 de 9; las casillas del móvil a 20 px en las cinco pestañas); y tras el de las 05:02 CET del 2026-12-02, la oleada 8 de Valencia: `Successful: 123 \| Failed: 1` en 1075,2 s (05:02:14→05:24:18 CET del 2026-12-02; el 1 es arXiv, cuya API sigue con 403), 108 frescas, 1 obsoleta y 7 críticas, la sonda de T-278 en la URL pública 10 de 10, el chequeo estricto de extras de Valencia 18 de 19 (el que falta es anterior a T-278), el pase de todas las pestañas 0 problemas dos veces y ninguna línea «Slow render» en el log del dashboard desde las 00:49; y tras los de las 07:44, 08:36 y 09:54 CET del 2026-12-02, la oleada 9: `Successful: 123 \| Failed: 1` en 1073,7 s (07:44:17→08:02:19 CET), `122 \| 2` en 1080,5 s (08:36:37→08:54:45 CET) y `122 \| 2` en 1105,7 s (09:54:37→10:13:11 CET; `b1eafc3`; el mismo 2) (el 2, arXiv y OpenAlex sin clave), la paleta con 177 atajos en la URL pública (T-337), y pase de Benchmarks 0 problemas, pase de todas las pestañas 0 problemas, chequeo estricto 91 de 91 y chequeo de red 9 de 9, dos veces, y una tercera pasada con los datos del ciclo (10:32–10:37 CET), con el mismo resultado; y tras los de las ≈21:36 CET del 2026-12-02, 00:40 CET del 2026-12-03, 01:49 CET del 2026-12-03 y 05:00 CET del 2026-12-03, la oleada 10: 34 de 34 ficheros idénticos al commit tras el de las 00:40, 20 de 20 tras el de las 01:49 y 2 de 2 tras el de las 05:00; los pools de sus ciclos (ciclo de las 21:36:20 CET del 2026-12-02, 2.771,4 s de pool, 122 de 125; ciclo de las 00:40:13 CET del 2026-12-03, 2.202,9 s de pool, 123 de 125; ciclo de las 01:49:13 CET del 2026-12-03, 1.251,5 s de pool, 125 de 125; ciclo de las 05:00:32 CET del 2026-12-03, 865,7 s de pool, 125 de 125); y en la URL pública (pase de solo lectura de las 07:41 a las 08:10 CET del 2026-12-03, en Chromium): el radar conserva su escala (T-237, T-273 y T-274: 9 de 9 a 1366, 1100 y 1000 px), el móvil a 390 px pasa 14 de 14 (T-316), la paleta de comandos conserva el foco (T-342: 4 de 4), Notifications carga su primera página sin pedir lo que ya trae (T-330: 4 de 4), las reglas públicas no ofrecen botones que no funcionan (T-285: 4 de 4) y la guarda de rendimiento solo cubre cinco tarjetas en las primeras páginas, todas con su altura (T-315: 5 de 5): 40 comprobaciones, ninguna fallida; y tras los tres despliegues de la cola de la oleada 10: 16 de 16 comprobaciones tras el primer despliegue (15:14 del 2026-12-03), 30 de 30 tras el segundo (17:13:01, con la subpestaña de alphaXiv) y 17 de 17 dos veces tras el tercero (23:35 y 23:51 del 2026-12-04), y los 16 estados ocultos leídos antes y después (T-354); y tras el cuarto despliegue, el de T-359 (a las 02:12:33 CET del 2026-12-05; `60fdbfc3`, imagen `983688e4ad03`), también con exit 0 y `healthy`, el md5 de su único fichero cambiado igual al commit y en la URL pública 17 de 17 comprobaciones, a las 02:13 nada más desplegar y a las 02:28 con los datos del primer ciclo (raíz 200, rutas desconocidas 404, los dos `/health`, las siete hojas con sus 368 banderas, la barra de pestañas a 390 px y ninguno de los 66 selectores retirados casando en 20 pestañas), ninguna fallida; y tras el quinto, el de Uneed y de los ETL del navegador remoto (a las 09:59:15 CET del 2026-12-05; `2bff6059`, imagen `1243d92237b2`, con los PR 102 y 103; T-362 y T-363), también con exit 0 y `healthy`, el md5 de sus 6 ficheros cambiados igual al commit, el primer ciclo `126 \| 0` en 897,2 s y en la URL pública 12 de 12 comprobaciones de ese despliegue (10:18 CET: la fila de cada fuente nueva en `/api/v1/freshness`, 100 elementos de Replicate en `/api/v1/ai-platforms`, la subpestaña «Uneed» con 24 filas, la subpestaña «LiveBench» con 45 modelos y la tarjeta de frescura con 114 frescas, 1 caducada y 7 críticas) y 17 de 17 las del pase de todas las pestañas (10:20 CET), ninguna fallida; y la subpestaña «Uneed» a 1366 y a 390 px, sin desbordar la página. |

Dos cosas de esa columna conviene no olvidarlas al leerla: las copias de
seguridad viven en el mismo disco que `data/` — desde el 2026-11-27 sale una
verificada al día y se conservan 7, pero no hay ninguna fuera del servidor, así
que no protegen de un fallo del disco (T-106, cerrada con ese límite) —, y
ninguna clave API llega al contenedor porque ninguna está configurada —
`deploy.py` reenvía desde el 2026-11-26 las que haya en `.env`, y solo esas
(T-107, cerrada).

## 2. Gaps y oportunidades

Los IDs remiten a `docs/TASK_BOARD.md`. El orden dentro de cada bloque es el de
prioridad del board.

### A. Producción sin red de seguridad

El despliegue funciona, pero a su alrededor quedan huecos. El primero, el de
las copias, se cerró el 2026-11-27: `run_backup.py` viaja en el contenedor con
su propio volumen y saca una copia verificada al día de `data/` y `logs/`
(primer archivo: 793.1 MiB, 59137 archivos, a las 17:35 CET), con el límite
dicho arriba — mismo disco que los datos, ninguna copia fuera del servidor.
→ **T-106 (P1, cerrada 2026-11-27)**. Ninguna clave API llega al contenedor:
los ETLs que la necesitan corren sin ella. Es una decisión, no un fallo; desde
el 2026-11-26 `deploy.py` reenvía las claves que haya en `.env` (lista cerrada
`CONTAINER_ENV_KEYS` + `--env-file`), y hoy no hay ninguna configurada.
→ **T-107 (P1, cerrada 2026-11-26)**. Hay dos recetas de imagen que compilan distinto y `deploy.py`
nunca refresca la etiqueta base del servidor. → **T-109 (P2, cerrada 2026-12-02)**. Dos cosas
menores: la capa de Playwright se reconstruye en cada despliegue porque está
después de `COPY . .`. → **T-123 (P3, cerrada 2026-12-02)**. La prueba real llegó con el despliegue de las 05:02 CET del 2026-12-02 (el de la parte 3b, a las 04:04 CET, la reconstruyó, y es correcto: la parte toca `pyproject.toml`): la capa de Playwright (`RUN .venv/bin/playwright install --with-deps chromium`, paso 7 de 13) salió `CACHED`, igual que la de `uv sync`: un despliegue de solo código no vuelve a bajar Chromium y la compilación duró 52 s (la de la parte 3b la reconstruyó en 170,9 s porque toca `pyproject.toml`, y es lo correcto). Y el ensayo que destapó tres fallos
de imagen invisibles para CI vive fuera del repo. → **T-117 (P3, cerrada 2026-12-02)**.

### B. "Éxito" no significa "datos escritos"

El orquestador da por bueno un script que sale con 0 aunque no haya hecho nada:
`shoppy_etl.py` está registrado sin bloque `__main__`. Y no se sabe qué escribió
cada uno de los 109 en el último ciclo. → **T-110 (P2, cerrada 2026-11-25)**.
El watcher de frescura está marcado "MUST BE LAST" pero compite en el mismo
pool. → **T-111 (P2, cerrada 2026-11-25)**. El minero de Udemy importa cuatro
librerías que no están en el lock. → **T-113 (P3, cerrada 2026-11-25)**. Hay
dos planificadores con listas distintas (44 y 102 scripts). → **T-114 (P3, cerrada 2026-12-02)**.
Un ETL sin consumidor no entra al ciclo: `linkedin_learning_etl.py` esperó a
que algo leyera su salida. → **T-124 (P2, cerrada 2026-12-01)**. Y el caso
contrario: tres fuentes de News llevaban meses sin publicar nada (Ben's Bites,
Indie Hackers, FutureTools) y el ciclo las daba por buenas porque el script
salía con 0. → **T-176 (P1, cerrada 2026-11-27)**: Ben's Bites lee el feed de
Substack y vuelve a publicar, el watcher de frescura juzga los 21 ficheros de
News por la antigüedad de su entrada más nueva y la pestaña avisa de la fuente
callada; lo que queda de cada fuente sigue en su fila (T-153, T-129). El mismo
vicio costó en Games cuatro meses de ofertas sin leer (→ **T-192, cerrada**) y
sigue en tres scripts registrados que no producen nada (→ **T-196 (P2)**). Con
el mismo vicio, Open Source estuvo siete meses congelado (→ **T-204, cerrada
2026-11-28**: el ETL vuelve a leer la web, su fichero entra en el watcher y
los tres scripts antiguos que corrían sin clave ni consumidor salen del
ciclo); que varios ciclos seguidos a 0 registros cuenten como fallo sigue
abierto (→ **T-214 (P2)**), y 12 de los 14 ficheros de Knowledge Garden aún
no los vigila el watcher (→ **T-213 (P2)**).

### C. Calidad que se cree a sí misma

La suite está verde, pero `test_base_etl.py` escribe en `data/` real y borra
circuit breakers. → **T-108 (P2, cerrada 2026-11-25)**. El hook de push corre
la suite entera (≈8 min por push) y, por SSH, el push muere al terminar si la
sesión no lleva keepalive. → **T-116 (P3, cerrada 2026-11-25)**. GitHub avisa de
134 vulnerabilidades en `main` (recontado el 2026-11-27 sobre `b1841c2`: 8
críticas, 64 altas, 55 moderadas, 7 bajas; las 133 contadas el 2026-11-26
tenían parche), y el job de
seguridad de Dependabot termina sin abrir PR porque cree que ya hay uno; los
bumps de T-103 cubren parte. → **T-120 (P2, cerrada 2026-12-02)**: doce paquetes suben y el suelo de Python pasa a 3.11.5; el mensaje del push de la parte 3 decía que GitHub contaba 134 vulnerabilidades de dependencias en `main` antes de la fusión (8 críticas, 64 altas, 55 moderadas y 7 bajas). El timeout del orquestador no mata al hijo en Windows.
→ **T-112 (P3, cerrada 2026-11-25)**.

### D. Seguridad e higiene

Los orígenes CORS por defecto contenían direcciones de LAN en un fichero de un
repo público. → **T-115 (P2, cerrada 2026-12-01)**. Sin `LICENSE`,
`CODE_OF_CONDUCT` ni plantilla de PR; scripts y ramas que ya no sirven. →
**T-119 (P3, cerrada 2026-12-02)**. En el servidor, la
carpeta de la app guarda aún una copia del repo de la época compose y un `.env`
legible por todos desde mayo. → **T-125 (P2, abierta el 2026-11-26 y cerrada el 2026-12-02 por decisión del usuario: se queda como está)**.

### E. Producto

Momentum por tecnología (TR-F2): la historia de 4 semanas ya existe.
→ **T-048 (P2, cerrada 2026-11-25)**. BridgeBench vía browserless: el servicio vuelve a responder.
→ **T-047 (P3, cerrada 2026-12-02)**: la V3 renderiza en el servidor y el ETL la lee con un solo GET. La paleta Ctrl+K no buscaba en la URL pública porque la API
vive en otro hostname; desde la oleada 7 la página lleva su nombre público y la
paleta lo lee. → **T-121 (P3, cerrada 2026-12-01)**.

**Libreta del usuario (triajeada el 2026-11-26, T-126…T-161; primera oleada
en producción el 2026-11-27).** Fuera del camino y comprobado en la URL
pública: las fuentes de baja calidad de News, Knowledge Garden y Learning
(→ **T-126, T-127, T-128, cerradas**) y Lobsters en Knowledge Garden (→
**T-130, cerrada**). Knowledge Garden abre con 3 peticiones y 169 KiB en vez de
62 (→ **T-136, cerrada**). Arregladas igualmente: los eventos de hoy en
Valencia Events (→ **T-160**), Humble Books con sus 451 libros (→ **T-149**),
Audible con ventana móvil, 500 novedades y paginación (→ **T-150**) y MS Learn en dos
subtabs (→ **T-144**). Arreglado el 2026-12-01 (PR #55, desplegado y comprobado
en la URL pública): Indie Hackers lee su propia web (→ **T-153, cerrada**) y
las ayudas públicas vienen de siete portales, Burjassot y Godella entre ellos
(→ **T-142 y T-216, cerradas**). Arreglado
el 2026-11-27 por la noche y comprobado en la URL pública: Ben's Bites y el
aviso de fuente callada (→ **T-176, cerrada**), las columnas de Games y, detrás,
cuatro meses de ofertas sin leer y las fechas inventadas de Humble (→ **T-155,
T-192, T-193, T-194 y T-195, cerradas**), «Mi cartera» y la exportación a CSV
de News, que no funcionaban (→ **T-186 y T-187, cerradas**), los resúmenes en
texto plano (→ **T-164, cerrada**) y los callbacks que corrían sin clic (→
**T-162, cerrada**). En producción desde la mañana del 2026-11-28 y
comprobado en la URL pública: trendshift.io en Knowledge Garden (→ **T-134,
cerrada**), tres trackers de juegos sin clave (→ **T-139, cerrada en parte**,
y **T-140, cerrada**), la pestaña «🎬 Cine» con 12 cines (→ **T-151,
cerrada**) y Valencia Events con trece agendas, filtros y «Nuevos desde tu
última visita» (→ **T-143, cerrada**); Open Source vuelve a tener datos (→
**T-204, cerrada**). En producción desde el 2026-12-01 y comprobado en la URL
pública (PR #55): la subtab «AI News» con FutureTools leyendo su página de
noticias (→ **T-129, cerrada**), la pestaña «Feeds» (→ **T-131, cerrada**),
«Shopping + Scavenging» con Lifetimo y Product Hunt (→ **T-148 y T-132,
cerradas**), la subtab de XTeink (→ **T-133, cerrada**), los tres periodos de
Trendshift (→ **T-224, cerrada**), los trackers de Games con los yenes en
euros (→ **T-225 y T-196, cerradas**), Cine con los cines de la ciudad y
«Estrenos de la semana» (→ **T-223, cerrada**) e «Impresión 3D» con
Printables y MakerWorld (→ **T-152, cerrada**). En producción desde las 08:10 CET
del 2026-12-01 y comprobado en la URL pública (PR #57): la pestaña «Skills &
MCPs» con seis fuentes sin clave (→ **T-141, cerrada**) y «Precios» con su estado
vacío (→ **T-145, cerrada**; la lista de productos aún no existe, T-251); y tras
el despliegue de las 11:30 CET del 2026-12-01, Valencia Events con
calendario, «Para ti», mapa y dieciséis agendas (→ **T-219, cerrada**). Y desde las
18:06 CET del 2026-12-01, la parte 1 de la oleada 7 (PR 62): «Precios» fuera
de la URL pública y sus reglas fuera de Notifications (→ **T-251, cerrada**), el
dashboard en español (→ **T-248, cerrada**), «Últimos CVE» en Security (→ **T-261,
cerrada**), el aviso de versión nueva (→ **T-238, cerrada**), el radar sin nombres
que se tocan (→ **T-268, cerrada**), el mapa de Valencia con «Ver todos» y la ficha
del evento (→ **T-265, T-262 y T-264, cerradas**), Skills & MCPs con una sola tabla
(→ **T-250, cerrada**), LinkedIn Learning en Learning (→ **T-124, cerrada**) y la
caché de Metrics (la mitad de T-180). Lo que falta de la libreta: solo las claves
que el usuario aún no ha puesto (ABTorrents, Fanatical, IsThereAnyDeal y el token
de GitHub).

Y desde las 20:26 CET del 2026-12-01 y las 00:47 CET del 2026-12-02, las partes 2 y 3
de la oleada 7 (PR 64 y PR 65): BridgeBench V3 en la pestaña con sus tres rankings (→ **T-047, cerrada**), las
convocatorias de la GVA, el octavo portal de ayudas (→ **T-245, cerrada**), YouTube
en cuatro grupos (→ **T-174, cerrada** el 2026-12-02 con la oleada 10, PR 80: `aa-dev` en dos grupos y cinco workers) y 27 canales fuera de la lista (→ **T-247,
cerrada**), el ranking de modelos sin clave —OpenRouter, models.dev y LMArena— como
quinta fuente de Benchmarks (→ **T-038, cerrada**), las tablas con cabecera y cuerpo
(→ **T-296, cerrada**), el radar en el móvil desplazándose dentro de su tarjeta (→
**T-272, cerrada**) y la API que dice qué agente envía un script (→ **T-271,
cerrada**). `Successful: 124 \| Failed: 0` en 1.112 s (00:47:06→01:05:48 CET del 2026-12-02), OpenAlex sin clave con 676 registros, el ranking de modelos escrito en 78,3 s (469 modelos, 187 con pesos abiertos; arena de imagen 88; tablero comunitario 122), 116 entradas de frescura con 108 frescas, 1 obsoleta y 7 críticas, y las cinco fuentes de Benchmarks sin problemas en la URL pública

Y desde las 04:04 CET del 2026-12-02, la parte 3b de la oleada 7 (PR 67): la hoja
`style.css` sin sus reglas universales —cambia la paleta del dashboard (→ **T-253,
cerrada**; de las 983 banderas `!important` que dejó, 615 retiradas en tres PR tras auditarlas dos
veces y a seis anchuras, → **T-331, T-351 y T-354, cerradas** el 2026-12-04)—, importar `src` sin crear
carpetas (→ **T-207, cerrada**), la carpeta temporal
del log borrada de verdad (→ **T-241, cerrada**), `utcnow()` fuera del código (→ **T-243,
cerrada**), la convención del logger en `AGENTS.md` (→ **T-096, cerrada**; los 94 módulos que aún no la seguían, → **T-333, cerrada** el 2026-12-03), detect-secrets
sin pararse por una palabra en mayúsculas (→ **T-267, cerrada**), la suite sin avisos (→
**T-263, cerrada**) y las casillas del móvil a 20 px (→ **T-298, cerrada**). `Successful: 123 \| Failed: 1` en 1.088 s (04:04:41→04:22:58 CET del 2026-12-02; el 1 es arXiv: su API responde 403 desde las 00:54 CET, ajena al repo). Y desde las 05:02 CET, la oleada 8 de Valencia (PR 68):
«Todas las fechas» lista lo terminado y «Fuente» sigue al rango (→ **T-278, cerrada**), los
premios y galas con su categoría (→ **T-279, cerrada**), las fechas sin los minutos del
reloj (→ **T-280, cerrada**), el lugar una vez en el popup (→ **T-281, cerrada**), el campus
de Vera en Algirós (→ **T-282, cerrada**), el mapa con un encaje que respeta su suelo (→
**T-284, cerrada**) y el watcher de arXiv que conserva su estado ante una avería de la
fuente (→ **T-335, cerrada**). `Successful: 123 \| Failed: 1` en 1075,2 s (05:02:14→05:24:18 CET del 2026-12-02, con la copia diaria; el 1 es arXiv, cuya API sigue con 403); en la URL pública, pase de Benchmarks 0 problemas, pase de todas las pestañas a 1366 y 390 px 0 problemas, chequeo estricto 91 de 91 y chequeo de red 9 de 9, dos veces: tras el despliegue (05:03–05:08 CET) y con los datos del ciclo nuevo (05:30–05:36 CET; `p7/p3prod_now_*.log` y `p7/p3prod_cycle_*.log`). Y con el PR 70 (fusionado a las 06:03 CET, sin despliegue): la CI cachea los navegadores de Playwright (→ **T-332, cerrada**) y `/api/v1/sources` documenta que sus nombres son datos (→ **T-295, cerrada**); la línea llegó al `/docs` de producción con el despliegue de las 07:44 CET.

Y desde las 07:44, 08:36 y 09:54 CET del 2026-12-02, la oleada 9 (PR 72, PR 73, PR 74 y PR 75; y los PR 76 y 77, documentos y CI): los CVE «Rejected» fuera de «Últimos CVE» (→ **T-269, cerrada**), la convocatoria no abierta como «Próxima» (→ **T-305, cerrada**), el catálogo de atajos que embarca con el código, once meses viejo en producción (→ **T-337, cerrada**), Ruff y mypy a 3.11 (→ **T-304, cerrada**), los buscadores de cuatro pestañas (→ **T-289, cerrada**), el «Resumen» de KEV, la «Región» de Games y las cifras de Markets en español (→ **T-294, T-297 y T-292, cerradas**), los detalles de un error en Metrics (→ **T-286, cerrada**), la petición que gastaba su apertura (→ **T-290, cerrada**), el paginador del jardín a 390 px (→ **T-293, cerrada**), los colores de actividad de 4chan (→ **T-287, cerrada**), «en 1 día» (→ **T-339, cerrada**), el modal de reglas que se cierra (→ **T-340, cerrada**), el launcher sin sondear la red (→ **T-319, cerrada**), el dashboard que no escribe en el log al importarse (→ **T-322, cerrada**), tres filas de tests (→ **T-288, T-324 y T-277, cerradas**), las librerías de los motores instaladas aparte y como root en la CI (→ **T-338, cerrada**) y sus `.deb` en la caché de Actions (→ **T-341, cerrada**, PR 79), la especificación de Benchmarks al día (→ **T-329, cerrada**) y los tipos de commit documentados (→ **T-311, cerrada**, decisión del agente).

Y desde las ≈21:36 CET del 2026-12-02, 00:40 CET del 2026-12-03, 01:49 CET del 2026-12-03 y 05:00 CET del 2026-12-03, la oleada 10 (PR 80 a PR 87): YouTube con `aa-dev` en dos grupos y cinco workers (→ **T-174 y T-327, cerradas**), el código de salida real de YouTube y sus miniaturas en carga perezosa (→ **T-326, cerrada**), el agregado de ejecuciones bajo candado y sin claves fantasma (→ **T-300 y T-303, cerradas**), LiveBench con su versión y una copia por versión (→ **T-306, cerrada**), un código de salida para los ocho portales de ayudas (→ **T-308, cerrada**), las fechas de Stack Exchange, Trending y València (→ **T-307, cerrada**), un solo reloj en los watchers (→ **T-334, cerrada**), la etiqueta de la API de arXiv (→ **T-336, cerrada**), Kaggle real y sin clave (→ **T-299, cerrada**), un tope de 90 s por tabla de Arena (→ **T-328, cerrada**), el autor de `pyproject.toml` (→ **T-310, cerrada**), `pillow` y `pytesseract` fuera y `httpx2` declarado (→ **T-302 y T-325, cerradas**), la imagen sin el minero vendido ni `Tests/` (→ **T-317, cerrada**), el camino viejo de despliegue borrado (→ **T-318, cerrada**), `.env.example` con lo que el código lee (→ **T-312, cerrada**), el ensayo publicado solo en `127.0.0.1` (→ **T-314, cerrada**), los datos de NLTK horneados (→ **T-301, cerrada**; en la carpeta que `NLTK_DATA` nombra desde la cola de la oleada 10, → **T-347, cerrada**), una sola raíz de proyecto (→ **T-323, cerrada**), el código muerto fuera (→ **T-309, cerrada**), ningún idioma de Pydantic 1 (→ **T-313, cerrada**), la deduplicación por id (→ **T-240, cerrada**), los tests sin reloj real, la e2e sobre una raíz temporal y las corrutinas por un ayudante (→ **T-320, T-275 y T-321, cerradas**), el radar que conserva su escala (→ **T-237, T-273 y T-274, cerradas**), el móvil (→ **T-316, cerrada**), la guarda de rendimiento (→ **T-315, cerrada**), la primera página dibujada (→ **T-330, cerrada**), las reglas que actúan y la gestionada que se pausa (→ **T-285 y T-291, cerradas**), el pliegue de «Precios» (→ **T-257, cerrada**) y el lector con caché del dashboard (→ **T-180, cerrada**); abiertas y cerradas en la misma oleada, el foco de la paleta de comandos (→ **T-342, cerrada**), el hook de pre-push en dos mitades (→ **T-343, cerrada**) y la cuota de GitHub (→ **T-344, cerrada**); y cerradas por decisión del usuario, la copia heredada del servidor (→ **T-125**) y los eventos sin coordenadas (→ **T-283**).

Y desde las 15:11:58 y 16:59:59 CET del 2026-12-03, las 23:32:01 del 2026-12-04 y las 02:12:33 del
2026-12-05, la cola de la oleada 10 (PR 89 a 97 y el PR 99, cuatro despliegues entre ciclos, con
ensayo en el servidor antes del primero): 615 banderas `!important` retiradas de 983 tras
auditarlas dos veces y a seis anchuras (→ **T-331, T-351 y T-354, cerradas**), el 404 para las
rutas que no existen bajo el nombre del dashboard (→ **T-348, cerrada**), los 94 módulos restantes
en `get_logger` (→ **T-333, cerrada**), los datos de NLTK donde `NLTK_DATA` dice (→ **T-347,
cerrada**), la construcción larga aceptada por escrito (→ **T-349, cerrada**) y el archivo del
despliegue sin lo que git ignora (→ **T-350, cerrada**); abiertas y cerradas en la misma oleada,
el recuento de papers de un evento de arXiv (→ **T-345**), los enlaces de GitHub seguidos de un
punto (→ **T-346**), la sesión HTTP de `BaseETL`, una por ejecución y cerrada al terminar (→
**T-353**), la rotación del log común entre procesos, una sola por turno (→ **T-352**), el
renombrado de un fichero que otro proceso está leyendo, que en Windows se intenta de nuevo (→
**T-357**) y alphaXiv como fuente sin clave (→ **T-355**); y en el cuarto despliegue, un ETL que
pisaba el `run()` de la clase base y se tragaba sus errores (→ **T-359**).

### F. Rendimiento del dashboard y del ciclo

Medido en la URL pública el 2026-11-27 (clic → primer pintado, con el reloj
de la propia página): 0,05–0,73 s en las 18 pestañas y 0,7 s hasta la primera
tabla al cargar. News pasó de 18 peticiones a 3 (→ **T-163, cerrada**) y ArXiv
abre con una sola categoría (→ **T-172, cerrada**). Cerradas el 2026-11-28
con el despliegue de la madrugada, medidas en la URL pública: Scavenging abre
con 135 KiB frente a 3,9 MB (→ **T-170**), Learning con 2 peticiones frente a
7 (→ **T-177**), Tech Radar con una petición de 69 KiB frente a 617 + 608
(→ **T-179**) y los cuatro ETLs de News guardan texto plano (→ **T-190**); por
el camino aparecieron los gráficos tapados desde el 2025-08 (→ **T-199**) y la
caché de los repositorios, que no miraba el fichero (→ **T-197**). Cerrada
también el 2026-11-28 por la mañana la mitad de Videos de la repintada al
abrir (una petición de 176 KB; → **T-211**) y la hoja de estilos final, que
llegaba dos veces (→ **T-205**). Cerrado el 2026-12-01 (PR #55, visto en la URL
pública): la barra de «vistos» y «más tarde» de Videos (→ **T-220**), la lista
de un día de Cine, de 31.000 a 2.489 píxeles en «Todo el día» (→ **T-222**), las barras
de subtabs que se parten (→ **T-206**), Deals, que ya no existe como pestaña
(→ **T-211**), el coste por respuesta del jardín (→ **T-168**) y la recarga
tras un despliegue, solo con la pestaña oculta (→ **T-191**). Queda: dos
paradas de ≈4,3 s sin causa asignada, con la caché de Metrics hecha ya en la
parte 1 de la oleada 7 (carga fría de 52,0 a 27,7 ms;
→ **T-180, cerrada** el 2026-12-02 con un lector con caché para el dashboard, PR 84; medido durante un ciclo entero el 2026-12-01 sin reproducirlas, y el vigía de renders lentos, desplegado: cuatro avisos en todo el log del dashboard desde el 2026-12-01, el último a las 00:53:30 CET del 2026-12-03, y ninguno desde el despliegue de las 01:49 CET del 2026-12-03) y, en el ciclo, el ETL
de YouTube, que desde T-138 baja los cinco temas principales en cada ciclo y
los otros once una vez al día: primer ciclo con el código final, 2.804 s, y los siguientes, tras el despliegue de las 08:10 CET, 2.391 s y, con solo los cinco temas de YouTube, 1.754 s; el primero con la parte 3, 1.788 s (→ **T-174, cerrada** el 2026-12-02 con la oleada 10, PR 80: `aa-dev` en dos grupos y cinco workers; antes de ella, en régimen, 1.075–1.112 s con `aa-dev` solo en 987 s; después, 865,7–1.006,8 s de pool, con `main_2` (cuatro temas) el grupo más lento en 760–787 s y los dos de `aa-dev` en 487–594 s, y 1.251,5 s el día de los temas diarios, que era de ≈1.540 s). Las estrellas no gastan peticiones (T-189, medido y
cerrado). Con la oleada 10 se cerraron también el coste del motor de deduplicación (→ **T-240**), la carga de las miniaturas de Videos (→ **T-326**) y las peticiones que se disparaban al montar la página (→ **T-330**).

## 3. Anti-backlog (evaluado y descartado, con motivo)

| Propuesta | Motivo del descarte |
| :--- | :--- |
| Google News tech RSS | Duplicaría la cobertura de las fuentes del radar |
| Papers With Code | API muerta (302 → HF); sustituido por HF Daily Papers (T-040) |
| Twitter/X, LinkedIn, APIs financieras premium, Semantic Scholar, Ticketmaster | Requieren API key — contra la restricción keyless del usuario |
| DeepLearning.AI scrape con Playwright | Implementado vía sitemap estático (T-069), sin navegador; toda la fuente se retiró de Learning el 2026-11-26 (T-128) |
| Epic free games | Endpoint comunitario muerto (NXDOMAIN global) |
| BridgeBench scrape estático | Migró a client-side rendering; su V3 vuelve a renderizar en el servidor y el ETL la lee con un GET, browserless solo de respaldo (T-047, cerrada 2026-12-01) |
| Artificial Analysis sin clave | La API v2 responde 401 sin una clave de pago; sustituida por el ranking sin clave de OpenRouter, models.dev y LMArena (T-038, cerrada 2026-12-02) |
| `ghcr.io/astral-sh/uv:python3.11-*` como imagen base | El registro no la reconstruye con cada parche de Python: el 2026-11-24 seguía en 3.11.14 sobre Debian 12. Base `python:3.11-slim` + uv fijado (T-099) |
| Incluir `run_backup.py` sin volumen de backups | Comprimiría ~3 GB de datos en la capa del contenedor; primero el volumen (T-106) |

## 4. Reglas de trabajo (cómo seguimos)

1. **Keyless-first**: ninguna fuente nueva que exija API key salvo decisión
   explícita del usuario.
2. **Board discipline**: una tarea in-progress, cierre solo con evidencia
   (comando + output + validación visual en producción).
3. **Loop de feedback**: `docs/FEEDBACK.md` se lee al inicio de cada sesión y
   se triajea a tareas T-NNN.
4. **Loop de validación**: suite + ruff + pre-commit → CI verde → deploy →
   health → ciclo de ETLs en el contenedor → inspección visual (Playwright) →
   cierre en board.
5. **Ensayar antes de desplegar** lo que toque `deployment/Dockerfile`,
   `pyproject.toml` o `uv.lock`: construir el archivo en el servidor con una
   etiqueta desechable. "CI lo construyó" no prueba que el servidor pueda.
6. **Comprobar el cuerpo, no solo el código HTTP.** En la URL pública del
   dashboard, `/api/v1/*` devuelve 200 con HTML; la API pública es otro
   hostname. Verificar JSON contra el contenedor o contra ese hostname.
7. **Compactación**: las filas done se archivan íntegras en
   `TASK_BOARD_ARCHIVE.md`; el changelog del board conserva dos meses.

## 5. Horizontes

> Refrescado 2026-12-05 (oleadas 7, 8, 9 y 10). Fuente de ejecución: `docs/TASK_BOARD.md`.

| Horizonte | Tareas |
| :--- | :--- |
| **Ahora (P1)** | Nada de la libreta: sus filas P1 (T-129, T-131, T-138 y T-153) se cerraron el 2026-12-01 con el PR #55. **Hallazgos abiertos de P1:** ninguno. Cerradas antes: T-137 (skills y agentes), T-199 (los gráficos tapados), T-204 (Open Source congelado desde el 29 de abril) |
| **Después (P2)** | **Libreta:** toda en producción (las tres partes de la oleada 6, PR #55, #57 y #59). **Oleada 7, completa, y oleada 8 de Valencia:** en producción (PR 62, PR 64, PR 65, PR 67 y PR 68). **Oleada 9:** en producción (PR 72, PR 73, PR 74 y PR 75; los PR 76 y 77 son documentos y CI). **Oleada 10:** en producción (PR 80 a PR 87). **Hallazgos:** T-362 Uneed: el ETL volvía vacío sin avisar y nada leía su salida (el arreglo, su subpestaña y su entrada en el vigilante de frescura están desplegados desde el PR 102, a las 09:59:15 CET del 2026-12-05; abierta hasta ver varios ciclos seguidos limpios) · T-363 Replicate Explore y LiveBench con el navegador de la imagen en vez del remoto, y Lifetimo, el radar de Product Hunt y LiveBench en el vigilante de frescura (PR 103, desplegado con el anterior; abierta hasta ver varios ciclos seguidos limpios) · T-260 Reddit por una «app» gratuita propia (el código está desde el PR 64; la app la crea el usuario; sus seis ficheros siguen en crítico, a las 423 h el 2026-12-05) · T-259 OpenAlex con clave gratuita (el código está; la clave la pide el usuario si la quiere: sin ella el ETL trae registros en los ciclos tras medianoche UTC y falla a lo largo del día —el 2026-12-02 desde el ciclo de las 19:09 CET, y bien otra vez desde el de las 01:49 CET del 2026-12-03—; hipótesis del agente: el presupuesto diario sin clave se reinicia a medianoche UTC y se agota a lo largo del día). **Anteriores:** T-125, cerrada el 2026-12-02 por decisión del usuario (la copia vieja del repo y el `.env` de root del servidor se quedan como están) |
| **Más adelante (P3)** | T-356 alphaXiv con clave: el feed «Hot» de 30 días, a la espera de la clave del usuario en su `.env` · T-358 GitHub con token: la cuota anónima se gasta entre los ETL que lo consultan y `opensource_projects_etl` acaba vacío, a la espera de un token del usuario en su `.env` · T-360 el ETL de ADHD tras su arreglo: tres decisiones del usuario — un correo de contacto para NCBI, acotar lo que descarga en cada ciclo y entrar o no en la vigilancia de frescura · T-361 los cuatro PR de dependabot (#51 a #54): que el usuario decida si se dejan, se llevan en PR propios con su bloqueo actualizado o se cierran |
| **Bloqueado** | Ninguna: T-038 se cerró el 2026-12-02 con la fuente sin clave |

Cerradas entre el 2026-11-24 y el 2026-12-05: T-038, T-047, T-096, T-109,
T-114, T-115, T-117, T-119…T-121, T-123…T-125, T-129, T-131…T-133, T-135,
T-138, T-141, T-145, T-148, T-152…T-154, T-157, T-158, T-167…T-169, T-174,
T-180, T-191, T-196, T-202, T-206, T-207, T-209, T-211, T-213…T-235, T-237,
T-238, T-240…T-258, T-261…T-355, T-357, T-359. Sus filas
íntegras están en `docs/TASK_BOARD_ARCHIVE.md`.

Fuera del board y pendiente del usuario: las claves que quiera añadir a su
`.env`, y un redespliegue para que lleguen al contenedor: `OPENALEX_API_KEY`
(OpenAlex; el código está desde el PR 64 y sin la clave el ETL trae registros
tras medianoche UTC y falla a lo largo del día, T-259), las de Reddit
(`REDDIT_CLIENT_ID` y `REDDIT_CLIENT_SECRET`, con una «app» tipo script suya;
sin ellas Reddit sigue sin responder, T-260), la de alphaXiv (variable `ALPHAXIV_API_KEY` en el mismo fichero, para el feed «Hot» de 30 días por su API oficial: T-356, abierta el 2026-12-03 tras la fuente sin clave) y la de GitHub (variable `GITHUB_TOKEN`, que ya viaja al contenedor: T-358, abierta el 2026-12-04 tras tres ejecuciones vacías seguidas de `opensource_projects_etl`) y, si algún día las quiere,
`ABTORRENTS_RSS_URL`, `FANATICAL_API_KEY`, `API_ITAD_KEY` o `GITHUB_TOKEN`
(sin ellas esos ETL no piden nada; con un `GITHUB_TOKEN` la cuota de GitHub
sería de 5.000 peticiones por hora y el arreglo de T-344 no haría falta). El
usuario respondió el 2026-12-02 a las doce preguntas que había abiertas (ver
`docs/FEEDBACK.md`): Kaggle sin clave (T-299, cerrada), la página pública sin
botones que cambian reglas (T-285 y T-291, cerradas), las cuatro filas de
«hacer si crece» hechas ya (T-237, T-240, T-257 y T-291), `aa-dev` en dos
procesos y cinco workers (T-327, cerrada), la paleta nueva, el titular y el
buzón de `pyproject.toml` (T-310, cerrada), la dirección del repositorio en el
User-Agent de arXiv (T-336, cerrada) y la limpieza del volumen (la copia vieja
del catálogo de atajos y los tres ficheros de BridgeBench V2, ausentes a las
07:13 CET del 2026-12-03). T-125 (la copia vieja del repo y el `.env` de root
en el servidor) se queda como está y T-283 se cerró, ambas por decisión del
usuario. Falta una respuesta suya, y no bloquea: **reescribir la historia de
`main`** (607 de sus 1.031 commits llevan la identidad de la configuración
global de git, la del trabajo, y el primero es del 2026-07-14). Le dijo que sí
a reescribirla; está preparada y ensayada en seco, y se ejecuta solo cuando lo
confirme de forma explícita, porque cambia el hash de esos commits y obliga a
reapuntar cada rama y clon.

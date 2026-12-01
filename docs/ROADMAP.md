# Watchtower — Roadmap

> Horizonte priorizado de trabajo, derivado del valor entregado y de los gaps
> observados. La ejecución vive en `docs/TASK_BOARD.md`; el historial en
> `docs/TASK_BOARD_ARCHIVE.md`; el feedback del usuario en `docs/FEEDBACK.md`.
>
> Estado al 2026-12-01, a mediodía (tras el despliegue de la parte 3 de la
> oleada 6, a las 11:30 CET, se actualizaron las filas Pipeline,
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
| **Pipeline** | 119 entradas en el orquestador (116 ETLs, 2 watchers, 1 miner) más el watcher de frescura tras el pool: **120 scripts por ciclo** desde la parte 2 de la oleada 6 (2026-12-01: siete entradas nuevas sobre las 112 de la madrugada, seis ETL de Skills & MCPs y el watch de precios), en producción desde el despliegue de las 08:10 CET; cada 2 horas, 4 workers | Tras el despliegue de las 11:30 CET del 2026-12-01 (`5584d3a`): `Successful: 119 \| Failed: 1` en el primer ciclo (11:29:58→11:59:54 CET, 1.788 s, `Found 119 ETL scripts`): YouTube bajó solo sus cinco temas principales y volvió a marcar la duración (1.673,8 s); los otros 118 scripts terminaron a las 11:42:49 CET y el pool lo esperó 16 min y 57 s. Antes: `120 \| 0` tras el despliegue de las 08:10 CET (`89938b2`, 08:10:48→08:54:55 CET, 2.391 s), `113 \| 0` tras el de las 06:01 CET (`7d7546c`, 06:01:24→06:48:17 CET, 2.804 s) y `104 \| 0` tras el del 2026-11-28 a las 09:47 CET (`69dd89e`, 09:46:55→10:33:24 CET, 2780,5 s). Los anteriores: `108 \| 0` en 2799 s (2026-11-26) y `109 \| 0` en 2813 s (2026-11-24) |
| **Fuentes tech** | Tech Radar de 23 fuentes y feed unificado «Todas»; News con 11 subtabs; la pestaña «Feeds» con siete (T-131, cerrada el 2026-12-01) | `/api/v1/radar` → JSON 200; `/api/v1/news` → 857 items de 22 fuentes (2026-12-01, datos del ciclo de las 06:01:24) |
| **Investigación** | ArXiv por categorías, HF Daily Papers con citas (OpenAlex, CrossRef de respaldo), tab de benchmarks | `/api/v1/benchmarks` → 146 modelos; BridgeBench y Artificial Analysis siguen sin datos propios (T-047, T-038) |
| **Mercados** | Tab 📈 Markets con las 50 primeras monedas de CoinGecko y cartera local que añade y borra posiciones (T-186) | 50 monedas; en la URL pública (2026-11-27) «💼 Mi cartera» añade una posición con su valor al precio actual y la elimina — Añadir y Eliminar no hacían nada desde el 2026-09-10 — y «BTC Dominance» sale sin signo (58.75%, T-188) |
| **Comunidad** | Pulso reddit por RSS; Knowledge Garden con Trendshift en tres periodos (T-134, T-224), XTeink (T-133) e «Impresión 3D» con Printables y MakerWorld (T-152), las cifras de GitHub bajo cada fila de Open Source (T-204) y una sola tabla en la página (T-168); la pestaña «Skills & MCPs» con skills.sh, Linkly, Smithery, mcp.so, el registro MCP de GitHub y Artifacta (T-141, cerrada el 2026-12-01) | `/api/v1/knowledge-garden` → JSON 200 con 12.774 registros de 22 fuentes, pero sin filtrar se corta en 10.000 (T-246). En la URL pública (2026-12-01): «Trendshift» 25 filas en cada periodo, «XTeink» 15, «Impresión 3D» 44 + 44; «Open Source» «Mostrando 50 de N»; tras el despliegue de las 08:10 CET, Skills & MCPs 50 filas en cada subtab («Se muestran 50 de 600 · Página 1 de 12» en skills.sh, «50 de 100 · Página 1 de 2» en las demás) y 30 en GitHub MCP |
| **Seguridad** | CISA KEV, 3 feeds RSS, advisories OSV del propio stack y EOL del stack (endoflife.date) | 130 items (60 KEV, 70 noticias), 33 advisories OSV de severidad alta o crítica |
| **Territorio** | Eventos en València con dieciséis agendas y cuatro vistas —lista, calendario del mes, «Para ti» y mapa con Leaflet y OpenStreetMap—, filtros y «Nuevos desde tu última visita» (T-143, T-219, cerrada el 2026-12-01), la franja «Hoy en València» y las ofertas permanentes escondidas; la cartelera del día de los 11 cines de la ciudad en «🎬 Cine» (T-151, T-223); ayudas públicas de siete portales con filtro de territorio (T-142, T-216) | `/api/v1/valencia/events` → JSON 200 (`count` 815, 200 `items` como mucho, 109 con coordenadas; generado a las 11:33 CET del 2026-12-01); `/api/v1/spanish-aid/records` → 1.731 registros de 7 portales. En la URL pública tras el despliegue de las 11:30 CET: Valencia Events con la franja «Hoy en València» (14 eventos hoy, 95 en los próximos 7 días, 22 nuevos desde ayer) y «Ver hoy»; Ayudas Públicas: 28 convocatorias abiertas, 1.096 subvenciones concedidas, 72.369.977,24 € y 7 de 7 portales con datos («Mostrando 1–25 de 1.731 · Página 1 de 70») y el filtro de territorio (Godella: 543); Cine, 29 días en 2 filas y «Todo el día» con 47 películas plegadas |
| **Juegos y cursos** | Ofertas, paquetes y regalos de IsThereAnyDeal y paquetes de Humble con fecha y recuento reales (T-192, T-193 y T-195); tres trackers en su subtab (T-139, T-140): la eShop japonesa en yenes y en euros al tipo del BCE del día (T-225), la selección diaria de Instant Gaming y tarjetas regalo con España por defecto; Fanatical con la clave del usuario; Metacritic y GOG fuera (T-196); cursos de varios proveedores; «Precios», el watch de precios sobre Chollometro, Amazon (camelcamelcamel) y ShopMania (T-145, cerrada el 2026-12-01; sin lista de productos todavía, T-251) | `/api/v1/games` → 474 items (2026-12-01). En la URL pública: Key Shops 16 filas, Gift Cards 8, Nintendo eShop JP 88 (de 180 ofertas, a 50 % o más); tras el despliegue de las 08:10 CET, «Precios» abre con una petición y su estado vacío («Aún no hay productos que vigilar») |
| **API** | FastAPI con 21 rutas GET (20 bajo `/api/v1` y `/health`), documentación in-app; `/api/v1/spanish-aid/records` desde el 2026-12-01 (T-142) | Las rutas GET contestan JSON 200 contra la API pública (2026-12-01; `/api/v1/search` pide `q` y contesta 422 sin él); `/api/v1/spanish-aid/records` → 1.731 registros de 7 portales con la atribución de la BDNS |
| **Observabilidad** | DataFreshnessWatcher + card 🩺 en Metrics; retención de snapshots (`keep_last=30`); vigila las 21 fuentes de News, los feeds de Games, Open Source, Trendshift, los trackers, el cine, Valencia y, desde el 2026-12-01, todos los ficheros de Knowledge Garden y de Feeds, Epic free, los siete portales de ayudas, STL y el estado de YouTube (T-176, T-192, T-204, T-213) y, desde las 08:10 CET, las seis fuentes de Skills & MCPs y la entrada condicionada del watch de precios (`requires`: solo se juzga cuando existe la lista del usuario); los otros 23 ficheros de fuentes siguen fuera (T-234) | 81 frescas, 0 obsoletas y 7 críticas (2026-12-01, tras el primer ciclo con la parte 3, 11:29:58→11:59:54 CET). A las 08:54 eran 81 frescas, 0 obsoletas y 7 críticas; a las 06:48, 72 / 0 / 7; el 2026-11-28, 45 / 0 / 5 y el 2026-11-24, 20 / 0 / 3, con listas más cortas |
| **Calidad** | Suite de 3.810 tests, Ruff, mypy, hooks de commit y push, CI que construye la imagen desplegada; `board_check.py` revisa los documentos de tareas antes de cada commit (T-137); desde el 2026-12-01 el guard de T-218 en la suite y la suite sin esperas de reintento (T-235) | `3802 pasados y 8 saltados en 1:52` en Windows (2026-12-01, sobre `54ebea3`) y otra vez en el hook de push del PR #59; CI en Linux `3802 pasados y 8 saltados` (PR #59, `ci` en 2m0s y `build` en 1m04s); `uv run mypy src` limpio sobre 315 ficheros (PR #59); CI y `Docker Build` en verde sobre `main` (`5584d3a`) |
| **Despliegue** | `deploy.py` con etiqueta `previous`, espera de salud, rollback y reenvío de claves por lista cerrada; imagen sobre `python:3.11-slim` + uv fijado; archivo normalizado a LF; copia diaria verificada de `data/` y `logs/` en un volumen propio desde el 2026-11-27 (T-106) | Contenedor `healthy`, `latest` y `previous` disponibles, rollback probado con SSH falso. Entre el 2026-11-27 y el 2026-12-01, trece despliegues desde `main` entre ciclos: 01:36 CET (`b928fa1`, imagen `4c2e2732e449`), 10:49 CET (`b1841c2`, imagen `60180b9cdb72`), 13:07 CET (`e049c40`, imagen `e0793730de00`), 14:54 CET (`defdfc3`, imagen `5065b26ce8fc`), 16:44 CET (`15bcdb1`), 18:38 CET (`d81e728`, imagen `608d2531d03b`) y 20:35 CET (`50e639f`, imagen `a4dfa9218b02`) y 03:45 CET del 28 (`260bcf4`, imagen `fd5a68749990`), 07:21 CET (`ef9f9a3`, imagen `fcced961f688`) 09:47 CET (`69dd89e`, imagen `34f97aa1d3fd`) 06:01 CET (`7d7546c`, imagen `c59aa2d2dd7a`) 08:10 CET (`89938b2`, imagen `f0587c32d6ca`) y 11:30 CET (`5584d3a`, imagen `756acbf02f35`), los trece con exit 0, `healthy`, md5 de los ficheros cambiados igual al commit y las novedades comprobadas en el navegador de la URL pública (Scavenging, ArXiv, modal de vídeo, búsqueda de News, Knowledge Garden, filtro de idioma y menús desplegables, fechas de Valencia, tarjetas de Ayudas, subtabs y botones a 480 px; y por la tarde-noche «Mi cartera», la exportación a CSV de News, la hora de GCP, el aviso de fuente callada, el texto plano de Knowledge Garden, el paginador de Videos y los tres subtabs de Games; y en la madrugada del 28 el radar, las gráficas de Metrics y de Ayudas, la barra principal, Learning con las credenciales retiradas, el desplegable de Tema de Videos y los subtabs de Scavenging; y en la mañana del 28 Open Source con sus cifras, la subtab Trendshift, los tres trackers de Games, la pestaña Cine con datos, los filtros y el aviso de nuevos de Valencia Events, la columna Retirada de Learning, los títulos de Metrics, el radar sin alias duplicados y Videos con una sola petición; y el 2026-12-01, tras el despliegue de las 06:01 CET, Feeds, Shopping + Scavenging, los siete portales de ayudas, Trendshift, XTeink e «Impresión 3D», Cine plegado, el filtro de Videos con su aviso, el radar, los iconos, las barras que se parten y el móvil a 390 px; y tras el despliegue de las 08:10 CET del 2026-12-01, Skills & MCPs y Precios; y tras el de las 11:30 CET, Valencia Events en sus cuatro vistas —lista, calendario, «Para ti» y el mapa con Leaflet y OpenStreetMap— y el paginador del móvil) |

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
nunca refresca la etiqueta base del servidor. → **T-109 (P2)**. Dos cosas
menores: la capa de Playwright se reconstruye en cada despliegue porque está
después de `COPY . .`. → **T-123 (P3)**. Y el ensayo que destapó tres fallos
de imagen invisibles para CI vive fuera del repo. → **T-117 (P3)**.

### B. "Éxito" no significa "datos escritos"

El orquestador da por bueno un script que sale con 0 aunque no haya hecho nada:
`shoppy_etl.py` está registrado sin bloque `__main__`. Y no se sabe qué escribió
cada uno de los 109 en el último ciclo. → **T-110 (P2, cerrada 2026-11-25)**.
El watcher de frescura está marcado "MUST BE LAST" pero compite en el mismo
pool. → **T-111 (P2, cerrada 2026-11-25)**. El minero de Udemy importa cuatro
librerías que no están en el lock. → **T-113 (P3, cerrada 2026-11-25)**. Hay
dos planificadores con listas distintas (44 y 102 scripts). → **T-114 (P3)**.
Un ETL sin consumidor no entra al ciclo: `linkedin_learning_etl.py` espera a
que algo lea su salida. → **T-124 (P2, abierta 2026-11-26)**. Y el caso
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
bumps de T-103 cubren parte. → **T-120 (P2)**. El timeout del orquestador no mata al hijo en Windows.
→ **T-112 (P3, cerrada 2026-11-25)**.

### D. Seguridad e higiene

Los orígenes CORS por defecto contienen direcciones de LAN en un fichero de un
repo público. → **T-115 (P2)**. Sin `LICENSE`, `CODE_OF_CONDUCT` ni plantilla
de PR; scripts y ramas que ya no sirven. → **T-119 (P3)**. En el servidor, la
carpeta de la app guarda aún una copia del repo de la época compose y un `.env`
legible por todos desde mayo. → **T-125 (P2, abierta 2026-11-26)**.

### E. Producto

Momentum por tecnología (TR-F2): la historia de 4 semanas ya existe.
→ **T-048 (P2, cerrada 2026-11-25)**. BridgeBench vía browserless: el servicio vuelve a responder.
→ **T-047 (P3)**. La paleta Ctrl+K no busca en la URL pública porque la API
vive en otro hostname. → **T-121 (P3)**.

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
calendario, «Para ti», mapa y dieciséis agendas (→ **T-219, cerrada**). Lo que
falta de la libreta: solo las claves que el usuario aún no ha puesto (ABTorrents,
Fanatical, IsThereAnyDeal y el token de GitHub).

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
paradas de ≈4,3 s sin causa asignada (→ **T-180 (P3)**) y, en el ciclo, el ETL
de YouTube, que desde T-138 baja los cinco temas principales en cada ciclo y
los otros once una vez al día: primer ciclo con el código final, 2.804 s, y los siguientes, tras el despliegue de las 08:10 CET, 2.391 s y, con solo los cinco temas de YouTube, 1.754 s; el primero con la parte 3, 1.788 s (→ **T-174 (P2)**: en régimen el ciclo dura lo que YouTube: 1.754 s con el ETL en 1.672 s, y el pool lo esperó 16 min; el primero con la parte 3, 1.788 s). Las estrellas no gastan peticiones (T-189, medido y
cerrado).

## 3. Anti-backlog (evaluado y descartado, con motivo)

| Propuesta | Motivo del descarte |
| :--- | :--- |
| Google News tech RSS | Duplicaría la cobertura de las fuentes del radar |
| Papers With Code | API muerta (302 → HF); sustituido por HF Daily Papers (T-040) |
| Reddit OAuth | RSS + pacing adaptativo cubre la necesidad; OAuth añade complejidad sin beneficio |
| Twitter/X, LinkedIn, APIs financieras premium, Semantic Scholar, Ticketmaster | Requieren API key — contra la restricción keyless del usuario |
| DeepLearning.AI scrape con Playwright | Implementado vía sitemap estático (T-069), sin navegador; toda la fuente se retiró de Learning el 2026-11-26 (T-128) |
| Epic free games | Endpoint comunitario muerto (NXDOMAIN global) |
| BridgeBench scrape estático | Migró a client-side rendering; solo queda la vía browserless (T-047) |
| Artificial Analysis sin clave | La API v2 responde 401 sin una clave de pago; bloqueado hasta que el usuario aporte una (T-038) |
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

> Refrescado 2026-12-01 (parte 3). Fuente de ejecución: `docs/TASK_BOARD.md`.

| Horizonte | Tareas |
| :--- | :--- |
| **Ahora (P1)** | Nada de la libreta: sus filas P1 (T-129, T-131, T-138 y T-153) se cerraron el 2026-12-01 con el PR #55. **Hallazgos abiertos de P1:** ninguno. Cerradas antes: T-137 (skills y agentes), T-199 (los gráficos tapados), T-204 (Open Source congelado desde el 29 de abril) |
| **Después (P2)** | **Libreta:** toda en producción (las tres partes de la oleada 6, PR #55, #57 y #59). **Hallazgos:** T-260 Reddit sin vía sin clave desde el 2026-11-17 (espera decisión) · T-251 Precios es pública (espera decisión) · T-259 OpenAlex sin clave: presupuesto diario compartido agotado (espera decisión) · T-174 duración del ciclo (en régimen el ciclo dura lo que YouTube: 1.754 s con el ETL en 1.672 s, y el pool lo esperó 16 min; el primero con la parte 3, 1.788 s) · T-234 los otros 23 ficheros de fuentes sin vigilar. **Anteriores:** T-109 receta de imagen única · T-115 CORS sin direcciones de LAN · T-120 alerts de Dependabot · T-124 LinkedIn Learning con consumidor · T-125 copia heredada y `.env` viejo en el servidor |
| **Más adelante (P3)** | T-047 BridgeBench vía browserless · T-096 convención de logging · T-114 dos planificadores · T-117 ensayo en el repo · T-119 higiene · T-121 paleta pública · T-123 capa de Playwright · T-158 docs caducadas · T-180 paradas de 4 s · T-207 importar `src` crea carpetas · T-237 límite del radar · T-238 recarga ociosa: ampliaciones · T-240 coste del motor de deduplicación · T-241 errata `WATCHTOWER__LOGS_DIR` · T-242 los siete ETL de portales comparten `name` · T-243 `utcnow()` obsoleto · T-244 deduplicación sin la consulta del enlace · T-245 convocatorias de la GVA sin leer · T-246 `/api/v1/knowledge-garden` cortado a 10.000 · T-247 canales de YouTube no encontrados · T-248 lo que sigue en inglés (espera decisión) · T-249 el fichero de Reddit de XTeink no existe · T-250 Skills & MCPs con seis tablas montadas · T-253 las reglas universales `!important` de `style.css` · T-254 la barra del paginador de Precios tras una búsqueda · T-255 Notifications con `rules.json` relativo al directorio de trabajo · T-256 reglas de precio rehechas cada ciclo · T-257 la tarjeta de «por debajo del objetivo» sin tope · T-261 la salida de NVD sin consumidor (espera decisión) · T-262 la categoría de Visit València por palabras del título · T-263 el aviso de Starlette en cada pytest · T-264 el feed de cultura de la UPV, agenda opcional · T-265 Valencia: eventos sin coordenadas y el zoom inicial del mapa · T-266 cobertura de navegador solo Chromium · T-267 el patrón de Artifactory de detect-secrets · T-268 Tech Radar: dos nombres de un renglón se tocan a 1100 y 1000 px |
| **Bloqueado** | T-038 Artificial Analysis (clave del usuario) |

Cerradas entre el 2026-11-24 y el 2026-12-01: T-129, T-131…T-133, T-135,
T-138, T-141, T-145, T-148, T-152…T-154, T-157, T-167…T-169, T-191, T-196,
T-202, T-206, T-209, T-211, T-213…T-233, T-235, T-239, T-252, T-258. Sus filas
íntegras están en `docs/TASK_BOARD_ARCHIVE.md`.

Fuera del board y pendiente del usuario: añadir a `.env` las claves que quiera
(hoy solo están las tres variables de despliegue: sin `ABTORRENTS_RSS_URL`,
`FANATICAL_API_KEY`, `API_ITAD_KEY` y `GITHUB_TOKEN` esos ETL no piden nada) y
redesplegar para que lleguen al contenedor; decidir sobre T-251 (la pestaña
Precios es pública: la lista de productos se verá en la URL pública en cuanto
exista; ¿se queda así?), T-260 (Reddit sin vía sin clave desde el 2026-11-17:
una «app» gratuita propia o esconder sus fuentes), T-261 (la salida de NVD
CVE, que ya trae registros: una sección en Security o retirar el ETL), T-125
(limpiar la carpeta de la app en el servidor: la copia vieja del repo, el
`.env` de root y los ficheros heredados de `data/scavenging/`) y decir qué
hacer con T-248 (traducir lo que sigue en inglés: cabecera de la página,
cabeceras de Learning, Games, ArXiv y Benchmarks, Metrics entera,
Notifications, 4chan Generals y media de Markets), T-259 (clave gratuita de
OpenAlex o retirar su ETL), T-247 (los 27 canales de YouTube que el ETL no
encuentra) y las Dependabot #51–#54 (134 vulnerabilidades; `openai` 2→3 es un
salto de versión mayor).

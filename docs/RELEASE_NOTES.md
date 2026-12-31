# Notas de versión — RPG Maker Library (escritorio)

## 0.15.0 — Ocho temas de color (2026-12-31, ADR-029)
- **Temas nuevos:** Blood Vein, Crimson Archive, Obsidian Gold, Blackened Brass, Amethyst Void, Esper Frost, Spira Sun y Chocobo Grove, en el selector de la cabecera y en la paleta de comandos (`Ctrl+K`). Los temas anteriores siguen disponibles.
- **Estados:** «Empezado» pasa de ámbar a azul en todos los temas, y «Sin empezar» es gris también en Noche. Los estados ya no comparten color con los avisos.
- **Corrección:** la estrella de un juego favorito no se veía en la ficha (tenía el mismo color que su fondo).
- **Corrección:** el campo «Descripción» del formulario usaba el gris del navegador en vez de los colores del tema.

## 0.14.0 — URLs con Unicode, identificadores multiplataforma y estado «Buggeado» (2026-12-30, ADR-028)
- **Importar desde Ryuugames:** se puede pegar la URL con el texto que la rodea (emojis, paréntesis, comillas, Markdown, puntuación, caracteres invisibles). Ya funcionan los slugs con símbolos o japonés (`idol☆…`), que antes se rechazaban, y su portada.
- **Más identificadores:** el primer RJ (aunque haya varios), otros códigos de DLsite (RE/VJ/BJ), el último enlace de VNDB (`RY-v11992`, `RY-r174492`), Steam y FANZA (`RY-d_…`). Los demás identificadores de la publicación también detectan duplicados. Sin ninguno, el juego se sigue agregando con el código pendiente.
- **Estado «Buggeado»** para juegos empezados que no se pueden continuar por errores: en el formulario, los filtros, el orden y con su propia insignia. La sugerencia del día lo excluye. Sin migración: no cambia ningún juego existente.
- Los editores Python legacy conocen el nuevo estado y ya no lo sustituyen por «Sin empezar» al guardar.

## 0.13.0 — Importar Otomi Games (2026-12-11, ADR-027)
- **Herramientas → Importar Otomi Games…**: analiza una carpeta (con subcarpetas) buscando `otomi-games.com_<código>.rar|zip|7z` y carpetas con ese nombre. Solo lee nombres: no extrae ni modifica nada. Muestra los archivos repetidos, los juegos que ya están en la biblioteca y los nombres que no se pudieron interpretar.
- Busca los juegos seleccionados en otomi-games.com (API REST de WordPress), uno cada 1,5 s, con progreso y cancelación. Una publicación solo se acepta si enlaza exactamente ese archivo: si no hay ninguna es «No encontrado» y si hay varias es «Dudoso». Las consultas se recuerdan durante la sesión.
- Vista previa con el título y la descripción originales (sin traducir) y la portada. Al importar se usa página `Otome`, idioma `Japonés`, tipo `Otro`, tag `otomi`, código `OT-RJ…` (u `OT-<código>`) y como ruta el archivo local. Cada juego va en su propia transacción, con backup previo.
- **Duplicados:** bloquean el mismo `OT-…`, el mismo archivo en `ruta` o el mismo RJ. Si el RJ ya vino de Ryuugames (`RY-RJ…`) o hay un título idéntico, se pide confirmación. Nunca se modifican juegos existentes.
- **Seguridad:** solo https de otomi-games.com, sin seguir redirecciones. Si el sitio bloquea (403/429/503), el lote se detiene.
- La importación desde Ryuugames no cambia.

## 0.12.0 — Etiquetas e importación sin código (2026-12-10, ADR-026)
- Buscador de etiquetas en la barra lateral, con `Favorito` fijado arriba.
- Al importar desde Ryuugames se infieren idioma y tipo a partir de los tags, y se puede importar sin código (duplicados por título).
- Una portada AVIF ya no bloquea la importación. Atajo `Ctrl+I`. Icono propio del instalador NSIS.

## 0.11.0 — Tags al importar desde Ryuugames (2026-12-10, ADR-025)
- La importación por URL trae las etiquetas de la publicación (reutiliza la grafía de la biblioteca) y usa el idioma «Inglés» por defecto.

## 0.10.0 — Importar desde Ryuugames (2026-11-27, ADR-021 a ADR-023)
- **Herramientas → Importar desde Ryuugames (URL)**: agrega un juego nuevo desde la URL de su publicación, con título, descripción, portada y código `RY-…`.

---

## 0.9.0 (candidata)

Primera versión de la aplicación de escritorio **RPG Maker Library** (Tauri 2 + Rust + React + SQLite). Es un catálogo local: sin nube, sin cuenta, sin telemetría y sin autoactualización. Los programas Python siguen intactos y compatibles.

## Novedades por fase
- **Fase 1 — Prototipo:** listado virtualizado, búsqueda con FTS5 (trigram) y respaldo por subcadena, filtros por estado e idioma, 6 órdenes, ficha con portada diferida y el diálogo **«Juego sugerido del día»** (aleatorio entre los juegos no terminados; solo lectura, sin historial).
- **Fase 2 — Búsqueda:** filtro por etiqueta, búsqueda en dos fases (sin leer BLOBs), plegado Unicode en la ruta por subcadena, coincidencia de códigos normalizados y paridad con el legacy (37/38 casos; la diferencia es intencional). Herramientas: DB sintéticas, `bench`, `parity`.
- **Fase 3 — Interfaz:** barra lateral con conteos, galería virtualizada con carga diferida de portadas, temas Sistema/Claro/Oscuro/Noche (contraste AA), paleta de comandos, detección de cambios hechos por otra aplicación.
- **Fase 4 — Alta, edición y baja:** formulario completo, aviso de código duplicado, control de conflictos por revisión, backups automáticos por sesión (rotación de 20), migraciones versionadas y modo solo lectura.
- **Fase 5 — Imágenes:** portada por selector, arrastrar, pegar o quitar; WebP 300×300 q65 como el legacy; protocolo `cover` en lugar de base64.
- **Fase 6 — Importador:** analizador de nombres corregido (el que arrastraba errores del importador Python), vista previa editable, duplicados, importación transaccional con backup, historial y deshacer. Nunca toca los archivos analizados.
- **Fase 7 — Mantenimiento:** 8 detectores, análisis de rutas cancelable, índice de búsqueda (comprobar/reconstruir), lotes con vista previa y deshacer.
- **Fase 8 — Complementos:** estadísticas, favoritos (etiqueta «Favorito»), revisión por tandas, ayuda de atajos, menú Herramientas.
- **Fase 9 — QA y distribución:** pantalla de elección de base en el primer inicio, lista/verificación/restauración de backups, comprobación de la base, exportación CSV/JSON, instaladores NSIS/MSI (Windows, generados en local) y paquetes Linux (deb/rpm/AppImage, mediante el flujo de CI, aún sin ejecutar), guía de Linux, flujo de CI, prueba de coexistencia con Python (`tools/interop_test.py`) y comparativa de rendimiento (`tools/bench_compare.py`, B-003 en `BENCHMARKS.md`).

## Compatibilidad
- Mismo esquema SQLite que `catalogo_rpgmaker-v04.py` y los editores; **sin WAL** (`journal_mode = delete`), sin cambios incompatibles en las tablas existentes.
- Los triggers de la base mantienen el índice de búsqueda aunque escriba una herramienta Python.
- Migraciones solo aditivas y opcionales (hoy: un índice por título).
- Probado con `tools/interop_test.py`: lo escrito por las sentencias de las apps Python lo lee la app y viceversa; con la base bloqueada, la otra parte recibe un error recuperable sin corrupción.
- Recomendación: no editar el mismo juego en las dos aplicaciones a la vez.

## Limitaciones conocidas
- **Linux no se ha compilado ni probado en una máquina real.** El flujo de CI y la guía `BUILD_LINUX.md` están preparados, pero no se han ejecutado. Pendiente una prueba manual en Nobara.
- Los instaladores de Windows **no están firmados** (aviso de SmartScreen probable).
- La aplicación no ignora acentos en la búsqueda (igual que Python). La ordenación por título distingue solo ASCII (`NOCASE`), con posibles diferencias de orden con acentos respecto a Python.
- Una búsqueda de 1–2 caracteres en bibliotecas sintéticas de 50 000 juegos tarda unos 135 ms (p50 medido en B-003), por encima del objetivo de 100 ms. Con la biblioteca real (1160 juegos) las búsquedas medidas están entre 2 y 4 ms.
- La latencia extremo a extremo (pulsación → pintado) y el rendimiento del scroll de la galería no se han medido; las cifras de `BENCHMARKS.md` son del SQL del backend.
- Un GIF animado conserva solo el primer fotograma al usarlo como portada.
- No se puede filtrar por estado o idioma vacío; los conteos de la barra lateral son globales.
- Las flujos de la interfaz (selector nativo de archivos, arrastrar y soltar) se verificaron con tests simulados y un recorrido manual en Windows; no en Linux.
- Sin importar desde CSV (a propósito, para evitar sobrescrituras).

## Antes de usarla con sus datos
Haga una copia de `juegos.db`. La app crea backups automáticos en `backups/`, pero una copia propia fuera de esa carpeta es la mejor garantía. Más detalles en `docs/MANUAL.md`.

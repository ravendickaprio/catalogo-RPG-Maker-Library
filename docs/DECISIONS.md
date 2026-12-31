# Registro de decisiones (ADR)

Formato: contexto → decisión → consecuencias. Fecha de referencia: 2026-11-26.

## ADR-001 — Base de la rama `feature/desktop-modernization-tauri`
**Contexto.** `main` está por detrás de `feature/description-cleanup-phase1`: los 8 commits más recientes (herramienta de descripciones, editor completo, `.gitignore` de DB) solo existen en esa rama.
**Decisión.** La rama de modernización se crea desde el HEAD de `feature/description-cleanup-phase1` (`0d82aed`), para tomar como referencia el legacy más reciente. `main` no se toca.
**Consecuencias.** Al integrar en el futuro, primero habrá que llevar `feature/description-cleanup-phase1` a `main` (decisión del usuario).

## ADR-002 — Acceso a SQLite: `rusqlite` (bundled) en vez de SQLx
**Contexto.** La app es local, monousuario y con una sola DB de ~5 MB (1160 registros). La DB ya usa FTS5 con tokenizer `trigram` y triggers.
**Decisión.** Usar `rusqlite` con la feature `bundled`, que compila SQLite reciente con FTS5 y trigram. Las consultas se ejecutan fuera del hilo de UI con `tauri::async_runtime::spawn_blocking`.
**Por qué no SQLx.** Sus macros en compilación requieren `DATABASE_URL` o modo offline. Su backend SQLite usa igualmente un hilo worker, así que no aporta paralelismo real, y añade más dependencias. rusqlite da control directo de flags de apertura, `query_only`, FTS5 y funciones.
**Consecuencias.** Para las migraciones de la Fase 2+ se evaluará `rusqlite_migration` o SQL versionado propio.

## ADR-003 — Prototipo en modo solo lectura
**Decisión.** En la Fase 1, la DB se abre con `SQLITE_OPEN_READ_ONLY` + `PRAGMA query_only = ON`. No se crean tablas, índices, triggers ni migraciones.
**Guardas.** La ruta se toma de `RPGLIB_DB_PATH`. Si no está definida, se usa `dev-data/juegos.dev.db` (copia ignorada por Git). Se rechaza abrir un archivo llamado `juegos.db` (la DB principal) salvo `RPGLIB_ALLOW_PRIMARY_DB=1`.
**Consecuencias.** No hay riesgo de escritura sobre la biblioteca. Coexistencia segura con la app Python. El CRUD llega en la Fase 4.

## ADR-004 — Búsqueda inicial
**Contexto.** La DB contiene `juegos_busqueda` (tabla espejo mantenida por triggers) y `juegos_fts` (FTS5 `trigram`, content table). Ningún script del repositorio crea estas estructuras (verificado con `git log -S`): proceden de una herramienta externa. La app legacy v04 no las usa y filtra en Python.
**Decisión.**
- Consulta con ≥ 3 caracteres (tras trim) y si `juegos_fts` existe: `juegos_fts MATCH ?` con la frase entrecomillada y escapada, que hace coincidencia por subcadena sin distinguir mayúsculas. Si la consulta normalizada como código (sin espacios, `-`, `_`, NBSP, en minúsculas) tiene ≥ 3 caracteres, se añade `OR codigo_norm : "<norm>"`.
- Consulta con < 3 caracteres, o si no hay FTS: `LIKE '%q%' ESCAPE '\'` sobre `juegos_busqueda` (o sobre `juegos` si esta tampoco existe).
- Los campos buscados son los mismos que en el legacy: título, código, código normalizado, descripción, página, tipo y tags.
**Diferencias conocidas.** El legacy usa `casefold()` de Python. `LIKE` solo pliega mayúsculas en ASCII y trigram pliega Unicode. Ninguno de los dos elimina acentos (igual que el legacy). Hay que validarlo con casos en la Fase 2.
**Riesgo.** Si `juegos_fts` se desincroniza, los resultados divergen. Se verifica `count(juegos) == count(juegos_busqueda)` en `get_library_info` y se informa en la UI.

## ADR-005 — Semántica de "Juego sugerido del día"
**Hechos (DB copia, 2026-11-26).** `estado` ∈ {`Sin empezar` 961, `Terminado` 153, `Empezado` 46}, sin variantes de mayúsculas ni espacios. El legacy define `ESTADOS` y el importador asigna `[F]`→Terminado, `[P]`→Empezado y el resto →Sin empezar.
**Decisión (MVP).**
- Elegible: `lower(trim(coalesce(estado,''))) <> 'terminado'`. Un estado nuevo o vacío cuenta como "no terminado" y se incluye. *(Desde ADR-028 también se excluye «Buggeado».)*
- Ámbito: toda la biblioteca, ignorando búsqueda y filtros activos (es más predecible; respetar filtros queda como opción en la Fase 3).
- Se recalcula en cada pulsación. El parámetro `excludeId` evita repetir la sugerencia inmediatamente anterior si hay más de un candidato.
- No se persiste nada: ni fecha, ni historial, ni cambios de estado. La conexión es de solo lectura, así que una escritura accidental fallaría.
- Sin candidatos: la respuesta trae `game = null` con el conteo y la UI muestra un mensaje.

## ADR-006 — Frontend sin framework CSS en la Fase 1
**Decisión.** Vite + React + TypeScript con CSS propio y variables (tema claro/oscuro según `prefers-color-scheme`). Listas con TanStack Virtual. La elección de Tailwind/shadcn se decide en la Fase 3.
**Motivo.** Mantener el prototipo pequeño y auditable.
**Revisión (Fase 3).** Se mantiene el CSS propio con variables y 4 temas (Sistema, Claro, Oscuro y Noche). No se adopta Tailwind/shadcn: la UI cubre las necesidades actuales sin dependencias extra.

## ADR-007 — Portadas en la Fase 1
**Hechos.** 249/1160 registros tienen `imagen`, todos WebP (magic `RIFF`), con un máximo de 27,8 KB.
**Decisión.** Comando `get_cover(id)` → `{ mime, dataBase64 }`, cargado solo en el detalle o la sugerencia. Los listados nunca leen el BLOB: solo `hasCover`, vía `length(imagen) > 0`. El protocolo personalizado y la caché de miniaturas quedan para la Fase 5.

## ADR-008 — Superficie Tauri mínima
**Decisión.** Sin plugins (ni opener, ni fs, ni shell, ni dialog). Capability `core:default` únicamente. CSP restrictiva (`default-src 'self'; img-src 'self' data:`). Comandos expuestos: `get_library_info`, `search_games`, `get_game`, `get_cover`, `suggest_game`.

## ADR-009 — Estrategia de migraciones (Fase 2: decisión; implementación con el primer cambio de esquema)
**Contexto.** El legacy crea y altera el esquema de forma perezosa (`CREATE IF NOT EXISTS` + `ALTER`) y no usa `user_version` (= 0). Una herramienta externa añadió `app_metadata(busqueda_schema=1)`, `juegos_busqueda`, `juegos_fts` y 9 triggers. Tanto la app Python como los editores escriben sobre la misma DB.
**Decisión.**
- **Versionado propio en `app_metadata`**, clave `desktop_schema_version`. No se usa `user_version`, para no chocar con herramientas que pudieran usarlo, y no se modifica `busqueda_schema`.
- **Solo migraciones aditivas y compatibles con el legacy:** índices (`CREATE INDEX IF NOT EXISTS ix_…`) y tablas nuevas con prefijo `desktop_`. Nunca se renombran, eliminan ni cambian columnas o triggers existentes. Toda migración se prueba antes sobre DB sintéticas y sobre la copia.
- **Proceso:** se ejecuta por acción explícita del usuario, nunca automáticamente al abrir. Pasos:
  1. Backup con la API `backup` de SQLite en `<db>.backup-<AAAAMMDD-HHMMSS>-pre-v<N>`.
  2. Migración dentro de `BEGIN IMMEDIATE … COMMIT`.
  3. Comprobación de `PRAGMA integrity_check`, `foreign_key_check` y `INSERT INTO juegos_fts(juegos_fts) VALUES('integrity-check')`.
  4. Si algo falla, rollback e informe; el backup se conserva.
- **Reparaciones de datos** (p. ej. los 906 títulos `RY …`): son "migraciones de datos" con vista previa, backup y un registro de los cambios para poder revertirlos. Requieren aprobación del usuario caso por caso.
**Consecuencias.** La app Python sigue funcionando sin cambios. No se implementa código de migración hasta que haga falta el primer cambio (índices, si el ADR-011 los justifica, o el CRUD de la Fase 4).

## ADR-010 — Concurrencia con la app Python
**Hechos.** `journal_mode = delete` (rollback journal). Python `sqlite3` usa `timeout = 5 s` por defecto. Los editores hacen commit tras cada guardado.
**Decisión.**
- **Mantener el rollback journal (no WAL)** mientras coexistan las dos apps. WAL es persistente, cambia el formato en disco (`-wal`, `-shm`) y afecta a todas las herramientas. Se reevaluará cuando la app Python se retire.
- Lecturas cortas (consultas paginadas, sin transacciones largas abiertas) y `busy_timeout`: 2 s para lectura y 5 s para escritura cuando exista el CRUD.
- Las escrituras de la Fase 4 usarán transacciones `BEGIN IMMEDIATE`, breves y sin interacción de UI dentro de ellas. Si devuelven `SQLITE_BUSY`, se muestra un error recuperable ("la base está ocupada por otra aplicación").
- **Detección de cambios externos:** al recuperar el foco de la ventana (Fase 3) se consulta `PRAGMA data_version`. Si cambió, se refrescan la lista y el detalle sin perder la selección.
- Recomendación de uso: no editar el mismo juego en ambas apps a la vez. La última escritura gana, y la Fase 4 lo detectará comparando el registro antes de guardar.

## ADR-011 — Rendimiento de consultas sin cambiar el esquema; índice de título diferido (Fase 2)
**Hechos medidos** (sobre la DB sintética de 50k registros; detalle en `BENCHMARKS.md`):
- En `juegos`, la columna `imagen` (BLOB) precede a `ruta`, `codigo`, `pagina`, `tipo` y `puntuacion`. Leer esas columnas recorre las páginas de overflow del BLOB: `count(*) WHERE codigo<>'x'` tarda 119 ms, frente a 29 ms con `estado`.
- `juegos_busqueda` (sin BLOB) es barata: 19 ms.
**Decisión.**
- La búsqueda se hace en dos fases. Primero se obtienen los ids ordenados usando solo columnas anteriores al BLOB o `juegos_busqueda`. Después se leen como mucho 200 filas de la página.
- La sugerencia elige el id en Rust (splitmix64) en lugar de `ORDER BY random()`.
- `library_info` se resuelve con un único `GROUP BY estado, idioma` y se cachea durante la sesión.
- Paridad con el legacy: los empates de `title_desc` se ordenan por `id ASC`. Un código con normalización de 1–2 caracteres usa LIKE sobre `codigo_norm`. Las consultas no ASCII en la ruta LIKE se pliegan con `rpg_fold()`, que aplica el `to_lowercase` de Rust. **No** se replica la coincidencia entre campos concatenados del legacy.
- **Índice `titulo COLLATE NOCASE`:** lleva el orden por título y la paginación profunda de ~60 ms a ~3 ms con 50k registros, pero empeora el orden por código (74 → 189 ms) por el orden de join que elige el planificador. Se **difiere** a la primera migración (Fase 4, ADR-009), junto con un ajuste del join del orden por código y una nueva medición. Los índices de `codigo` e `idioma` se descartan; el de `estado` es opcional.
**Consecuencias.** Con 50k registros, todas las rutas medidas quedan en ≤ ~100 ms sin tocar la DB. Con la biblioteca real (1160), todo está por debajo de 2,1 ms.

## ADR-012 — Escritura sobre la DB real (Fase 4); sustituye las guardas del ADR-003
**Contexto.** El 2026-11-27 el usuario autorizó trabajar directamente sobre `juegos.db`. Mantiene varios backups fuera del repositorio.
**Decisión.**
- Se elimina el rechazo a `juegos.db`. La ruta sale de `RPGLIB_DB_PATH`, luego de los ajustes de la app (`settings.json` en el directorio de configuración de Tauri) y, en último caso, de la copia de desarrollo.
- La app abre en lectura y escritura salvo que se active el modo solo lectura en los ajustes.
- **Salvaguardas que se mantienen:**
  - backup automático antes de la primera escritura de cada sesión, con rotación de 20 en `<dbDir>/backups/`;
  - control de concurrencia optimista mediante `revision`;
  - transacciones `BEGIN IMMEDIATE`;
  - validación de esquema al abrir, sin crear ni alterar nada;
  - no forzar valores desconocidos de estado, idioma o tipo;
  - normalización NFC.
- Los tests y benchmarks se siguen ejecutando sobre copias o DB sintéticas.
**Consecuencias.** La app Python sigue siendo compatible: solo se escriben las columnas existentes y los triggers mantienen la búsqueda. `backups/` se añade a `.gitignore`.

## ADR-013 — Cierre de la Fase 4: migración v1 y ajuste del orden por código
- **v1 implementada:** `ix_juegos_titulo_nocase` + `ANALYZE`. Se registra en `app_metadata('desktop_schema_version')` y solo se aplica cuando el usuario lo pide desde Ajustes, con backup previo (ADR-009).
- **Orden por código:** la consulta de página usa `FROM juegos j NOT INDEXED LEFT JOIN juegos_busqueda bq …`, para que el planificador no recorra el índice de título.
- **Medición** en una copia sintética de 50k registros (p50, sin índice → con índice):
  - orden por código: 73,5 → 49,3 ms (antes del ajuste empeoraba: 72,6 → 207,6 ms);
  - orden por título: 60,8 → 2,9 ms;
  - página profunda: 79,8 → 3,1 ms.
- Ningún escenario empeora más allá del ruido. Con esto se cierra la decisión diferida en el ADR-011.

## ADR-014 — Portadas (Fase 5)
**Hechos.** El legacy (`comprimir_imagen`, v04 L318-336) reduce a un máximo de 300×300, aplana el alfa sobre blanco y guarda WebP calidad 65, con JPEG como alternativa. Las 249 portadas actuales son WebP de 3–28 KB.
**Decisión.**
- **Mismo formato que el legacy:** WebP con pérdida, q = 65, máximo 300×300 conservando la proporción y alfa aplanado sobre blanco. Crates: `image` (decodificación de JPEG, PNG, WebP, GIF y BMP en Rust puro, con límites de dimensiones y memoria) y `webp` (bindings de libwebp para codificar con pérdida). Así ambas apps producen portadas equivalentes y la DB no crece.
- **Entrega al frontend:** protocolo propio `cover` (`http://cover.localhost/<id>?r=<revision>` en Windows y `cover://localhost/<id>?r=…` en Linux) con `Cache-Control: max-age=31536000, immutable`. La revisión invalida la caché. `get_cover` en base64 se mantiene por compatibilidad. La CSP añade ese origen a `img-src`.
- **Entrada:** bytes en bruto por IPC (`InvokeBody::Raw`, sin base64), con un límite de 20 MB y validación por magic bytes. Se aceptan desde selector de archivo, arrastrar y soltar (`dragDropEnabled: false` en la ventana para recibir el evento HTML5) o pegar desde el portapapeles. Sin plugins.
- El procesamiento se hace en `spawn_blocking`. La escritura reutiliza revisión, backup de sesión y `BEGIN IMMEDIATE` (ADR-012).

## ADR-015 — Importador integrado (Fase 6)
**Contexto.** El importador Python (`Importar_Juegos_RPG_Maker_v2.py`) tiene bugs verificados en la auditoría:
- desfase de offsets al quitar corchetes antes del código, que produjo los 906 títulos `RY …`;
- `F`/`P` sueltas en cualquier posición se toman como estado;
- " en " de un título en español se toma como inglés;
- un `_` corta el código (`RY-d_642996` → `RY-D`);
- la deduplicación no normaliza el código.

**Decisión.**
- **Parser nuevo en Rust (`importer::parse_name`), con estas reglas:**
  - El código se elimina del texto **antes** de quitar los corchetes; los offsets se calculan siempre sobre la cadena vigente.
  - Estado: `[F]`/`[P]` entre corchetes en cualquier posición, o `F`/`P` solo si son el **primer** token.
  - Idioma: `EN`/`ES`/`ESP`/`JP`/`JPN` como token delimitado por `_ - . [ ] ( )` o por el final del nombre (sin distinguir mayúsculas), o separado por espacios solo si va **en mayúsculas**. Por defecto, Japonés (como el legacy).
  - Código: `RY[- _]+([A-Z0-9][A-Z0-9_-]*)`, en mayúsculas y sin `-` ni `_` finales.
  - Título vacío → el código, y si tampoco hay código, el nombre original (como el legacy).
- **Validación con datos reales:** sobre la copia, el parser nuevo se aplica al nombre de archivo de cada `ruta` y se compara con el estado y el idioma guardados. Debe igualar o superar al parser legacy (1158/1159 en estado). Los casos de la auditoría se convierten en golden tests, y las diferencias intencionales se documentan.
- **Detección de candidatos:** archivos `.zip`, `.rar` y `.7z` y carpetas cuyo nombre contenga un código. Se omiten `.git`, `__pycache__`, `.venv` y `node_modules`, y no se siguen enlaces simbólicos. El recorrido se puede cancelar y emite progreso por `tauri::ipc::Channel`.
- **Duplicados:** se detectan por código normalizado (la misma expresión que `codigo_norm`) y por ruta (`casefold` y separadores unificados), tanto contra la DB como dentro del propio lote.
- **Vista previa editable:** se puede marcar o desmarcar cada elemento y editar su título, estado e idioma. `pagina` y `tipo` por defecto son configurables; se proponen los valores más frecuentes en la DB.
- **Importación:** un único `BEGIN IMMEDIATE` con backup de sesión previo. Devuelve el resumen y los ids insertados.
- **Historial:** se añade al final de `app_data_dir/import-history.jsonl` (fecha, raíz, conteos e ids). "Deshacer última importación" borra esos ids solo si su revisión no cambió desde que se importaron; los demás se omiten y se informa. No requiere cambios de esquema.
- **Selector de carpeta:** se adopta `tauri-plugin-dialog` con **solo** el permiso `dialog:allow-open` (auditado y mínimo). Es la única forma razonable de obtener una ruta de carpeta en un WebView. También se acepta escribir la ruta como texto.
- El importador **nunca** mueve, renombra, extrae ni modifica archivos.

## ADR-016 — Centro de mantenimiento (Fase 7)
**Decisión.**
- **Detectores (solo lectura, paginados, en el backend):**
  - sin descripción;
  - sin portada;
  - sin tags;
  - códigos duplicados por `codigo_norm` (p. ej. ids 124/1016);
  - código vacío;
  - títulos con el patrón del bug del importador (`^RY\b`);
  - rutas inexistentes (comprobación de existencia en lotes y cancelable; en Linux, una ruta `X:\` se informa como "ruta de Windows");
  - estado inconsistente con la marca `[F]`/`[P]` del nombre de archivo;
  - tags huérfanas;
  - `juegos_busqueda` o `juegos_fts` desincronizados.
- **Acciones por lote** con vista previa:
  - fijar estado, idioma, tipo o página;
  - añadir o quitar una tag;
  - para títulos `RY …`, proponer el título que da el parser nuevo a partir del nombre de archivo de la ruta, solo si mejora (no vacío y sin `RY`);
  - eliminar tags huérfanas;
  - reconstruir FTS (`INSERT INTO juegos_fts(juegos_fts) VALUES('rebuild')` tras resincronizar `juegos_busqueda` desde `juegos`).
- **Seguridad de los lotes:** backup de sesión y `BEGIN IMMEDIATE`. Cada lote guarda un registro de deshacer (valores anteriores e ids, con la revisión posterior) en `app_data_dir/undo/<timestamp>.json`. "Deshacer último lote" restaura solo los registros cuya revisión no cambió desde entonces.
- **Cola de descripciones pendientes:** equivale a `catalogo_rpgmaker-descripciones.py`. Edita uno tras otro con "Guardar y siguiente", usando el `update_game` normal.

## ADR-017 — Funciones complementarias (Fase 8)
**Contexto.** El esquema no guarda fechas ni historial de actividad. El usuario sigue usando las herramientas Python (en especial `catalogo_rpgmaker-editor-completo.py`, que revisa tandas aleatorias de 20 juegos sin descripción editando todos los campos) y quiere que sigan funcionando.
**Decisión.**
- **Sin cambios de esquema en la Fase 8.** Todo lo nuevo es de solo lectura o reutiliza `update_game`.
- **Dashboard:** comando `get_dashboard` de solo lectura, con conteos por estado, idioma, tipo, página, puntuación y estado × idioma, y la cobertura de datos (portada, descripción, tags, ruta). No hay "actividad" porque el esquema no tiene fechas; no se inventa. Gráficos con CSS y tablas accesibles, sin dependencias nuevas.
- **Favoritos = tag reservada `Favorito`.** Un botón ★ en la ficha la añade o la quita con el comando `set_favorite`, que solo toca `juego_tags` y comprueba la revisión. Al principio se hacía con `update_game`, pero la revisión de Haiku vio que eso normalizaba otros campos (un tipo vacío pasaba a `Otro`, se recortaban espacios) y fallaba con valores antiguos fuera de rango. El filtro por tag de la barra lateral ya los muestra. Las apps Python lo ven como una tag normal. **Colecciones = tags existentes**: no se crea una tabla nueva.
- **Revisión por tandas:** equivale al editor Python dentro de la app. Toma una tanda aleatoria de N (20 por defecto) de un detector del centro de mantenimiento (sin descripción, sin portada, sin tags o título `RY`) y permite editar todos los campos con el formulario existente (incluida la portada), con «Guardar y siguiente», «Anterior», «Omitir» y «Nueva tanda». La aleatoriedad está solo en el frontend; no se guarda nada.
- **Atajos:** diálogo de ayuda (`?` o F1) generado desde la misma tabla de atajos que usa el manejador de teclado, para que no se desincronicen. Hay acciones de paleta para todo lo nuevo.

## ADR-018 — QA y distribución (Fase 9)
**Contexto.** Sin ajustes, la app recurría a una ruta compilada (`CARGO_MANIFEST_DIR/../../dev-data/juegos.dev.db`) que solo existe en la máquina de desarrollo. No hay WSL en el equipo de desarrollo, así que Linux no se puede compilar ni probar aquí.
**Decisión.**
- **Primer inicio:** en builds de release, el orden es `RPGLIB_DB_PATH` → `settings.dbPath` → ninguno, y sin base la app muestra la pantalla «Elegir base de datos» (selector de archivos `.db` con `dialog:allow-open`, o ruta escrita), que usa el `set_db_path` existente. La copia de desarrollo solo se usa en builds de debug (`cfg!(debug_assertions)`).
- **Backups y restauración:** `list_backups` (solo la carpeta `backups/` junto a la DB abierta), `verify_backup` y `restore_backup`.
  - Solo se aceptan archivos de esa carpeta, comprobados con `canonicalize` y el prefijo de la carpeta; no hay rutas arbitrarias.
  - Restaurar: verifica el origen (`integrity_check` y validación de esquema) → crea un backup «pre-restauración» de la base actual → copia el origen sobre la conexión abierta con la API de backup de SQLite (transaccional; si otra app tiene el bloqueo → `Busy`) → invalida cachés y vuelve a detectar FTS.
  - `check_database` ejecuta `integrity_check`, `foreign_key_check` y el `integrity-check` de FTS sobre la base abierta, en solo lectura.
- **Exportación:** `export_library { path, format: "csv" | "json" }` con la ruta del diálogo de guardado (se añade **solo** `dialog:allow-save`). Exporta solo metadatos, sin BLOBs: `id, titulo, codigo, estado, idioma, tipo, pagina, puntuacion, ruta, descripcion, tags, tiene_portada`. El CSV es UTF-8 con BOM para Excel. Rechaza escribir sobre la DB abierta o sobre su carpeta `backups/`. No se implementa importar desde CSV, porque el importador de carpetas cubre el alta y un CSV de vuelta podría sobrescribir datos.
- **Instaladores:** Windows con NSIS por usuario (sin admin) y MSI; Linux con `.deb`, `.rpm` y AppImage, generados en CI. Versión `0.9.0` (candidata). El título de la ventana deja de decir «(prototipo)». Sin autoactualización ni telemetría.
- **Linux:** guía `docs/BUILD_LINUX.md` para Nobara/Fedora y un flujo de GitHub Actions (`.github/workflows/build.yml`) que compila en Ubuntu y Fedora. Para subirlo hace falta la aprobación expresa del usuario, porque se ejecuta en GitHub.
- **Coexistencia con Python:** `tools/interop_test.py` comprueba sobre una copia temporal la escritura cruzada en los dos sentidos (Python con las sentencias de `catalogo_rpgmaker-editor-completo.py` → Rust lee; Rust escribe → Python lee) y la concurrencia (Python con el bloqueo de escritura → Rust devuelve `Busy` sin corromper nada).
- **Benchmarks comparativos:** `tools/bench_compare.py` mide la estrategia de búsqueda legacy frente a la de la app (mismas DB sintéticas y mismas consultas). Los resultados van a `BENCHMARKS.md` con el comando exacto para reproducirlos.
- **Documentación:** `docs/MANUAL.md` (usuario), `docs/RELEASE_CHECKLIST.md` y `docs/RELEASE_NOTES.md`. El `README.md` lo mantiene el usuario y no se toca.

## ADR-019 — Contraseñas de descompresión por página
**Contexto.** Algunas páginas (p. ej. Ryuugames) publican sus archivos con una contraseña común. `juegos.pagina` es texto libre (1160 juegos con `ryuugames` en la copia inspeccionada), así que la contraseña pertenece a la página y no al juego. No deben quedar en texto plano en SQLite ni en logs.
**Decisión.**
- **Almacén:** el del sistema mediante `keyring` 3.6 (Administrador de credenciales en Windows; Secret Service por D-Bus en Linux con `zbus` puro Rust, sin `libdbus` en la compilación; Keychain en macOS). Servicio `local.rpgmakerlibrary.desktop.pagina`, usuario = página en `trim` + minúsculas. Se descarta `keyring` 4 (MSRV 1.88 frente a 1.80 del proyecto y API nueva). Sin cifrado propio ni clave en el código.
- **Sin fallback silencioso:** keyring 3 usa un almacén *mock* en memoria si no se activa un backend; cada plataforma objetivo declara el suyo en `Cargo.toml`. Si el almacén no está disponible (p. ej. Linux sin GNOME Keyring/KWallet), el error `SecureStorage` se muestra al usuario y no se guarda nada.
- **Comandos:** `page_passwords_status(paginas) → páginas con contraseña` (el secreto no sale de Rust), `get_page_password` (solo para «Mostrar»), `set_page_password`, `delete_page_password` y `copy_page_password`, que escribe en el portapapeles **desde Rust** con `tauri-plugin-clipboard-manager`. El webview no recibe ningún permiso de portapapeles. Los mensajes de error son fijos y nunca incluyen el secreto (`BadEncoding` lleva sus bytes).
- **SQLite:** no cambia el esquema ni hay migración; `passwords.rs` no usa la conexión. Las herramientas Python no se ven afectadas.
- **UI:** «Herramientas → Contraseñas por página» (y la paleta) lista las páginas de la biblioteca con «Guardada»/«Sin contraseña», y permite añadir, cambiar, eliminar (con confirmación), mostrar/ocultar y copiar. El detalle de un juego muestra «Mostrar»/«Copiar» si su página tiene contraseña. Oculta por defecto.
- **Límites aceptados:** el almacén del sistema no permite listar entradas, así que solo se muestran las páginas que existen en la biblioteca. El portapapeles no se limpia automáticamente.

## ADR-020 — Renovación visual de tarjetas y tipografía Fira
**Contexto.** Se pidió una estética oscura, moderna y «gaming» con tarjetas de portada, un halo de color **solo en la esquina superior izquierda** y un hover sutil. No había imagen de referencia adjunta en la sesión, así que el diseño sigue la especificación escrita.
**Decisión.**
- **Paleta:** se rehace el tema Oscuro (y el oscuro del sistema): fondo `#0b0e17`, superficies `#121726`/`#1a2034`, acento cian `#22d3ee` y secundario violeta `--accent-2` `#a78bfa`. Los temas Claro y Noche se conservan, con su propio `--accent-2`. Radio común `--radius: 14px` en paneles, diálogos y tarjetas.
- **Halo:** pseudo-elemento `.card::before` con `radial-gradient(circle at 0 0, …, transparent 110px)`. Como 110 px < `CARD_MIN_W` (170 px), nunca llega a la esquina superior derecha ni al centro. Opacidad .5, y 1 en hover. Tiene `pointer-events: none` y `border-radius: inherit`, y la tarjeta tiene `overflow: hidden`, así que respeta las esquinas.
- **Hover:** `translateY(-3px)`, borde con el color del acento y sombra. Transiciones de 200 ms solo en `transform`, `opacity`, `box-shadow` y `border-color`: no cambia el layout ni hay estado de React, así que la cuadrícula virtualizada no se vuelve a dibujar. Con `prefers-reduced-motion` no hay transiciones ni desplazamiento.
- **Halo azul en paneles, menús y botones** (según `imgs/estilo_referencia_01.jpg`): capa `background-image` `radial-gradient(circle at 0 0, var(--halo), transparent …)` sobre el color de fondo: 180 px en barra lateral, biblioteca, detalle, diálogos y menú Herramientas, y 34 px en botones (44 px y más intenso en hover). Azul `#2563eb`/`#3b82f6`. Los estados de los botones usan `background-color`, no el atajo `background`, para no borrar el halo. Los elementos de lista transparentes (barra lateral, opciones del menú) no lo llevan.
- **Tarjeta:** chip con la página arriba a la derecha (sin tocar `CARD_INFO_H`, así que la virtualización no cambia).
- **Fuentes:** Fira Sans 400/600 para la interfaz y Fira Code 400 para códigos, rutas y contraseñas. Paquetes `@fontsource/fira-sans` y `@fontsource/fira-code` 5.3.0 (SIL OFL 1.1). Solo se empaquetan tres `woff2` del subconjunto latino (≈72 KB) con `@font-face` propios, sin los `.woff` duplicados. Otros alfabetos (títulos japoneses) usan las fuentes del sistema de la cadena de respaldo. No dependen de fuentes instaladas. **No se usa Nerd Font:** la interfaz no tiene iconos de fuente, así que sería peso sin uso.
- **Compatibilidad:** `color-mix()` requiere WebView2 ≥ 111 / WebKitGTK ≥ 2.40. Si no lo soporta, el halo simplemente no aparece (la declaración se ignora).

## ADR-021 — Recuperación de metadatos desde Ryuugames
**Contexto.** 776 juegos no tienen descripción y 621 son elegibles según la regla `RY-` + `R` (`docs/Nuevo_requerimiento.md`). El requerimiento pide una herramienta Python independiente que no modifique la DB ante cualquier duda.
**Decisión.**
- **Fuente:** API REST pública de WordPress (`/wp-json/wp/v2/posts?search=<código>&_fields=id,link,slug,title,content,featured_media`). El buscador HTML `/?s=` devuelve 403 con desafío de Cloudflare y no se intenta eludirlo. La API trae el título, el contenido y el id de la portada en una sola solicitud, así que no hace falta abrir la página de cada entrada. `title.rendered` es el mismo texto que `<h1 class="entry-title">`. Si la API también se bloquea, la herramienta se detiene y lo informa.
- **Validación conservadora:** es *verificada* si el código aparece como palabra completa (sin letras ni dígitos pegados, sin distinguir mayúsculas) en `slug` o `title` de **exactamente una** entrada. Si hay varias y solo una empieza por `[ENG]`, se elige esa: en la prueba real eran el mismo juego en japonés y en inglés. Es *dudosa* si solo aparece en `content`, hay varias entradas sin una `[ENG]` única, o el código tiene menos de 5 dígitos seguidos (`CSAR`, `PR`, `R1`…). Es *no encontrada* si no hay resultados o ninguno contiene el código. Solo las verificadas con descripción son seleccionables.
- **Título:** se quitan `[…]`, `(V…)`/`(Ver…)` y `(R?…ddd, …)`. Nunca queda vacío. Solo reemplaza títulos provisionales, salvo autorización por fila.
- **Imagen:** `imagen` es un BLOB WebP, no una ruta. Se descarga el original a una caché determinista junto a la DB y se guarda en el BLOB con el mismo tratamiento que el legacy (300×300, WebP q65). Solo se escribe si `imagen` está vacía.
- **Dependencias:** stdlib (`urllib`, `json`, `html.parser`, `sqlite3`, `tkinter`, `unittest`) + Pillow. No se usan requests ni BeautifulSoup, porque la respuesta es JSON y el parsing que queda es acotado.
- **Escritura:** backup con la API de backup de SQLite + `integrity_check`, una transacción, y `WHERE` que vuelve a exigir la descripción vacía (protege frente a ediciones hechas mientras tanto en la app o el editor legacy). Los triggers existentes mantienen FTS. No cambia el esquema.
- **Backup bajo bloqueo:** primero `BEGIN IMMEDIATE` (espera máxima de 5 s), y después el backup con una segunda conexión de solo lectura. Nadie puede escribir entre la copia y los cambios. Además, `Connection.backup()` no puede quedarse reintentando sin límite si otra app escribe: se detectó en las pruebas.
- **Ubicación:** `tools/ryuugames/`, sin dependencia de `desktop/`.

## ADR-022 — Importar un juego nuevo desde una URL de Ryuugames
**Contexto.** Además de rellenar metadatos (ADR-021), se quiere agregar a la biblioteca un juego que aún no existe, a partir de la URL de su publicación.
**Decisión.**
- **Fuente:** API REST por `?slug=` (el HTML puede estar tras Cloudflare y no se raspa). La URL se valida con `urllib.parse`: http(s), `hostname` igual a `ryuugames.com` o subdominio, último segmento `[a-z0-9-]+` y primer segmento fuera de `category`, `tag`, `page`, `author`, `wp-*`. La API debe devolver una entrada con ese mismo slug.
- **Código:** solo `RJ` + 6 u 8 dígitos tomados del slug y del título. El contenido no sirve (es «dudosa» en ADR-021). Si hay varios distintos o ninguno, se bloquea; nunca se inventa. Se guarda como `RY-RJ…`. **Alternativa Steam:** solo si el slug/título no tienen RJ, se usa el id de un único enlace `store.steampowered.com/app/<id>` del contenido (las imágenes `steamstatic` no cuentan); varios ids distintos o ninguno bloquean. Se guarda como `RY-<id>` y se detecta como duplicado igual (`ry<id>` o `<id>`).
- **Duplicados:** por código normalizado igual que la app (minúsculas, sin espacios, `-` ni `_`), contra `ry-rj…` y `rj…` desnudo: bloquea. Por título normalizado exacto (≥ 4 caracteres): advierte y exige confirmación. Se repite bajo `BEGIN IMMEDIATE` antes del `INSERT`. Atajo aceptado: sin coincidencia aproximada.
- **Valores:** `titulo` limpio (ADR-021), `descripcion` (≤ 400), `imagen` BLOB WebP como el legacy, `codigo`, `pagina='ryuugames'`, `tipo='RPG'`; `estado`, `idioma`, `ruta` y `puntuacion` conservan el DEFAULT del esquema. Los triggers existentes mantienen el índice de búsqueda.
- **Imagen:** si existe y falla, se bloquea la importación (no se agrega a medias). La portada solo se descarga si no hay duplicado por código. Se convierte en memoria: no se escriben archivos.
- **Backup:** automático antes de la primera alta de cada sesión (DB abierta), como la app de escritorio, con `crear_backup` bajo `BEGIN IMMEDIATE`. Las altas siguientes no lo repiten: cada una es una fila nueva, aditiva y transaccional.
- **GUI:** diálogo `ImportarURL` en `recuperar_ryuugames.py`, con hilo y cola como el resto. Sin cambios en el esquema ni en `desktop/`.

## ADR-023 — Importar desde Ryuugames en la app de escritorio
**Contexto.** La importación por URL (ADR-022) será una tarea frecuente y el usuario pidió tenerla en la app de escritorio. Es la primera conexión de red de la app, hasta ahora totalmente local.
**Decisión.**
- **Red aprobada por el usuario y acotada:** solo por la acción explícita «Importar desde Ryuugames (URL)» (menú Herramientas y paleta), solo desde Rust, sin tareas en segundo plano, sin reintentos ni elusión de bloqueos (403/429/503 o desafío anti-bot se informan tal cual). El frontend no hace solicitudes ni se amplía la CSP (`connect-src` sigue sin servidores externos; la portada llega como URL `data:`) ni se añade plugin o permiso Tauri.
- **Hosts:** únicamente `GET https://www.ryuugames.com/wp-json/wp/v2/posts?slug=…`, armado con el slug validado (nunca se pide la URL del usuario), y la portada destacada que devuelve esa API (solo https). Límites: 20 s, 8 MB de JSON y 15 MB de imagen. Sin cookies, sin descarga de archivos a disco.
- **Dependencias:** `ureq` 3 (cliente HTTP síncrono con rustls, sin runtime async ni OpenSSL; los comandos ya corren en `spawn_blocking`) y `url` 2 para validar el host (ya era transitiva de Tauri). Se descartó `reqwest` por su peso y por exigir otro runtime. `https_only` evita degradar a http.
- **Paridad con la herramienta Python (ADR-022):** mismas reglas de slug, título, descripción (≤ 400), duplicados (código bloquea y no descarga la portada; título exige confirmar) y `INSERT` único bajo `BEGIN IMMEDIATE` con segunda comprobación; incluye la alternativa Steam. Portada con `images::process_cover` (mismo WebP que el resto de la app); si hay portada y falla, no se agrega.
- **Flujo:** `ryuugames_analyze` guarda el análisis (con la portada ya convertida) en memoria y devuelve un token; `ryuugames_add(token, confirmTitle)` solo usa lo guardado, así que el frontend no reenvía datos. Pasa por el camino de escritura normal: rechazo en solo lectura y backup automático de la sesión.
- **Atajo aceptado:** un `%` en la ruta de la URL se rechaza en vez de decodificarse (un slug real nunca lo lleva).

## ADR-024 — Sincronizar tags desde Ryuugames
**Contexto.** Ryuugames publica etiquetas por juego, y el usuario quiere agregarlas a los juegos ya registrados sin perder sus tags manuales.
**Decisión.**
- **Fuente:** la misma búsqueda REST de ADR-021, con `_embed=wp:term` en lugar de la portada: una solicitud por juego. Solo cuentan los términos con `taxonomy == "post_tag"`, que coinciden exactamente con el bloque visible `TAGS` (`ul.td-tags`) de la página. Se verificó en publicaciones de 2025 y de 2026. Las categorías (`English Translated`, `Japanese (RAW)`…) son otra taxonomía y se ignoran. No se raspa HTML ni se usan selectores CSS. Si la entrada tiene ids de tags pero la respuesta no incluye los términos, se registra como error de parsing y no como «sin tags».
- **Selección:** juegos con `lower(trim(pagina)) = 'ryuugames'`, sin importar si ya tienen descripción. El código se clasifica con `clasificar_codigo` (se quita `RY-` y debe contener `R`). La coincidencia se valida con `validar`: solo las verificadas son aplicables.
- **Normalización:** `html.unescape`, NFC y espacios colapsados. La clave de comparación usa minúsculas solo ASCII, igual que `COLLATE NOCASE` y `write.rs`. Se descartan los nombres vacíos, los que tienen `\0` y los de más de 100 caracteres. Si la clave ya existe en la DB, se reutiliza el tag existente con su grafía.
- **Solo aditivo:** `INSERT OR IGNORE` en `tags` y `juego_tags`, y nunca `UPDATE`/`DELETE` ni escrituras en `juegos`. Cada juego admite como máximo 50 tags, contando los locales y los nuevos, porque la app de escritorio no guarda un juego con más; el excedente se omite y se informa. Los triggers existentes mantienen actualizado el FTS.
- **Aplicación:** `BEGIN IMMEDIATE`, después backup (ADR-021) y una sola transacción. Dentro de ella se vuelven a comprobar el juego, su código, sus tags y los tags globales. Es idempotente. La sesión `<db>_tags_sesion.json` solo guarda resultados web, para reanudar sin repetir solicitudes; la comparación se recalcula siempre con la DB.
- **GUI:** ventana modal «Sincronizar tags…» en `recuperar_ryuugames.py`, para que no coincida con la búsqueda de metadatos. Sin cambios en `desktop/` ni en el esquema.

## ADR-025 — Tags en la importación por URL de escritorio e idioma «Inglés» por defecto
- **Tags:** el análisis pide `_embed=wp:featuredmedia,wp:term` (una sola solicitud) y toma solo los términos `post_tag` (las categorías se ignoran). Reglas portadas de `extraer_tags` (ADR-024): entidades, NFC, espacios colapsados, clave ASCII-minúscula, máximo 50. Si la publicación tiene ids de tags pero la API no los incrusta, el import sigue sin tags y la vista previa avisa.
- **Vista previa:** muestra los tags nuevos y los que ya existen en la biblioteca (con la grafía de la biblioteca); no escribe nada.
- **Alta:** el juego y sus tags se guardan en la misma transacción con `write::save_tags`. Antes, `clasificar_tags` cambia cada nombre por la grafía que ya tiene la biblioteca: la clave ignora mayúsculas ASCII, espacios y forma Unicode, también en los tags que guardó el legacy sin normalizar. Así no se crean tags equivalentes. Si algo falla, no queda ni el juego ni tags huérfanos. Un duplicado por código sigue sin escribir nada.
- **Idioma:** el diálogo ofrece un selector con valor inicial «Inglés» (valor ya existente en la biblioteca y en `write.rs`), y se guarda lo que elija el usuario. No se usa «English» literal: no existe en la biblioteca, y la app Python lo mapearía a «Español» y lo sobrescribiría al editar. El formulario de juego nuevo también propone «Inglés» (si está en el vocabulario). No cambian el importador de carpetas, el DEFAULT del esquema ni las filas existentes.

## ADR-026 — Buscador de etiquetas, idioma/tipo por tags, importación sin código y búsqueda por título
**Contexto.** Inventario real de `juegos.db` (2026-12-10, solo lectura, verificado por Haiku): 1259 juegos, 941 tags, 9458 asociaciones, 748 tags con un solo juego, 0 sin juegos, 279 juegos sin tags (todos de Ryuugames, casi todos con código Steam). No existe `Favoritos`: la etiqueta reservada es `Favorito` (ADR-017, 15 juegos). `ENG` (490) y `RPGM` (846) existen. Idiomas en uso: solo «Inglés» y «Japonés».
**Decisión.**
- **Buscador de etiquetas (barra lateral):** filtra en memoria la lista de `get_library_info` (ya cargada una vez y cacheada): sin SQL por tecla. Coincidencia parcial, sin mayúsculas, con espacios colapsados; Escape limpia; estado vacío. `Favorito` se fija arriba por una regla de interfaz (`findFavoriteTag`), nunca se filtra ni se repite; no se crea `Favoritos`.
- **Idioma/tipo por tags (solo altas nuevas desde la URL de escritorio; decisión del usuario 2026-12-10):** idioma en español, como la biblioteca: un tag de inglés (`ENG`, `EN`, `English`, `English Translated`, `Eng Patch`…) → «Inglés»; si no, «Japonés». Tipo: `VN`/`Visual Novel(s)` → «Visual Novel», con prioridad sobre `RPGM`/`RPG`/`RPG Maker` (+ MV/MZ/VX/VX Ace/XP/2000/2003) → «RPG». La comparación ignora mayúsculas, espacios y signos; los tags se guardan tal cual vienen (`RPGM` sigue siendo un tag). Si los tags no se pudieron leer no se infiere el idioma; sin tag de tipo queda «RPG» (valor anterior). Ambos son selectores editables en la vista previa. Ninguna actualización masiva de juegos existentes.
- **Importación sin código:** si la publicación no tiene RJ ni enlace de Steam, se importa con `codigo = ''` (DEFAULT del esquema), sin inventar códigos. Duplicados sin código: título normalizado idéntico bloquea (no escribe nada); título parecido (≥ 3 palabras y todas las del más corto, o ≥ 70 % de palabras comunes) exige confirmar. Con código se mantiene el comportamiento anterior. Varios códigos distintos siguen siendo un error.
- **Portada AVIF** (como la del ejemplo del usuario): la app no la descarga ni la convierte; solo avisa para que el usuario busque la imagen por su cuenta, y el juego se agrega sin portada. Cualquier otra portada que no se pueda convertir tampoco bloquea. No se añade decodificador AVIF (dependencia nativa).
- **Búsqueda por título (herramienta Python):** opción «Buscar por título los juegos sin tags» en «Sincronizar tags…». Solo juegos sin ninguna asociación con título utilizable. Verificada si el título normalizado es idéntico (sin código contradictorio; varias → la única `[ENG]`) o si la publicación lleva el mismo código; dudosa si el título es parecido (≥ 85 %) o el código difiere; nunca se toma el primer resultado. Misma sesión, aplicación aditiva y backup que ADR-024; al aplicar se comprueba que código y título no cambiaron. No modifica `idioma` ni `tipo`.

## ADR-027 — Importar juegos de Otomi Games desde una carpeta local
**Contexto.** El usuario tiene cientos de archivos `otomi-games.com_<CÓDIGO>.rar`. El código del archivo (p. ej. `GQVEG85NA`) no es el RJ ni la URL. Verificado en el sitio (2026-12-10): es WordPress con la API REST pública; `posts?search=<CÓDIGO>` encuentra la publicación y sus enlaces de descarga se llaman exactamente `otomi-games.com_<CÓDIGO>.rar`. El título lleva `[RJ…] [Círculo]`, la descripción está en `#tab-info-about-content` y la portada en `featured_media`. El esquema no tiene columnas de URL ni de RJ, y aún no había juegos `Otome`.
**Decisión (aprobada por el usuario: A–D).**
- Adaptador propio `otomi.rs`, con el mismo patrón que `ryuugames.rs`: red inyectada para probar sin conexión, red fuera del candado de la DB, `images::process_cover`, `write::in_tx` y `save_tags`. No se crea una capa genérica de «fuentes»: solo hay dos.
- **Correspondencia:** solo es válida si exactamente una publicación enlaza `otomi-games.com_<CÓDIGO>.(rar|zip|7z)`. Con cero publicaciones es «no encontrado»; con varias, o si el RJ del título y el del slug difieren, es «dudoso». No hay coincidencias aproximadas.
- **A.** `codigo = OT-RJ…`, u `OT-<CÓDIGO>` si no hay RJ. `ruta` = la ruta del archivo local. La URL no se guarda (no hay columna y no se cambia el esquema).
- **B.** Si el mismo RJ existe como `RY-RJ…` (otra versión, normalmente en inglés), se pide confirmación en vez de bloquear. Bloquean: `OT-<CÓDIGO>`, el archivo en `ruta` (segmento exacto), y `OT-RJ` o el RJ sin prefijo.
- **C.** `tipo = 'Otro'`, el DEFAULT del esquema, porque «Sin clasificar» no existe. No se infiere el tipo.
- **D.** La descripción se guarda completa (párrafos y saltos de línea, sin la lista de metadatos), sin el recorte de 400 caracteres de Ryuugames. Si el panel no aparece o tiene un `<div>` anidado, se guarda vacía y se avisa.
- **Seguridad:** solo https de `otomi-games.com` sin puerto, **sin seguir redirecciones** (`ryuugames::get_with`; Ryuugames no cambia). Hasta 2 reintentos ante fallos de conexión o 5xx; un bloqueo detiene el lote. Como máximo 500 códigos por llamada, con 1,5 s entre juegos.
- **Estado de la sesión:** en memoria (`AppState.otomi`). Un nuevo escaneo conserva las consultas hechas. No hay sesión en disco: si se cierra la app, el escaneo se repite enseguida y solo las consultas se vuelven a pedir.
**Consecuencias.** Ryuugames y el importador no cambian (`scan_tree` delega en `scan_tree_by` con el mismo predicado). La tabla de la ventana no está virtualizada: va bien con cientos de filas.

## ADR-028 — URLs con Unicode, identificadores de varias plataformas y estado «Buggeado»
**Contexto (2026-12-30).** Algunas importaciones desde Ryuugames fallaban o quedaban sin código. Causas verificadas: (1) `slug_de_url` rechazaba cualquier `%`, pero la API real tiene slugs codificados (`idol%e2%98%86gyaku…`, `%e2%99%aa`, `%ef%bc%9f`, japonés); (2) el campo `type="url"` del diálogo hacía que el WebView bloqueara el texto pegado con paréntesis, comillas o Markdown; (3) `trim()` no quita los caracteres invisibles (U+200B, U+FEFF); (4) la portada de esas publicaciones llega con «☆» sin codificar y el servidor respondía HTTP 400; (5) solo se reconocían RJ (slug/título) y Steam, aunque la biblioteca ya tiene `RY-v…` (78), `RY-r…` (30), `RY-V…` (18) y `RY-d_…` (6) puestos a mano.
**Decisión.**
- **Un solo validador, en Rust.** `url_pegada` quita los caracteres de formato invisibles, toma las URL `http(s)://` del texto, las corta en espacios y en `<>"'`()[]{}«»“”‘’「」|` (un slug nunca los lleva), quita al final la puntuación y los emojis, y prefiere la de ryuugames.com. `slug_de_url` acepta segmentos `[a-z0-9-]` u octetos `%xx` que decodifican a UTF-8 válido de caracteres **no ASCII** visibles: `%2F`, `%20`, `%25`, controles y UTF-8 cortado se siguen rechazando. El slug se compara codificado en minúsculas (como lo guarda WordPress) y se envía decodificado a la API (verificado: devuelve la misma entrada). El frontend usa `type="text"` y envía el texto tal cual. Un espacio termina la URL; la API confirma después que el slug existe.
- **Portada:** `url_imagen` la normaliza con `url::Url` (codifica lo no ASCII y no toca lo ya codificado).
- **Identificadores** (`identificar_juego` devuelve la lista por prioridad; el primero da `RY-<id>`): 1) `RJ`+6/8 dígitos, el primero en slug → título → contenido (cambia ADR-022: varios ya no bloquean y el contenido cuenta, por pedido del usuario); 2) `RE`/`VJ`/`BJ` de DLsite, el primero; 3) VNDB `https://(www.)vndb.org/v<n>` o `/r<n>`, el **último** enlazado, en minúscula; 4) Steam, un único `store.steampowered.com/app/<id>` (varios distintos solo bloquean si no hay nada de más prioridad); 5) FANZA `d_<n>` en el slug/título o en un enlace `dmm.co.jp/…cid=`. Siempre como palabra completa (sin letras ni dígitos pegados): versiones, resoluciones, ids sueltos, imágenes `v11992.jpg`, `vndb.org` sin esquema, `/c123` o `store…/sub/` no cuentan. Una URL de plataforma desconocida no produce código: se importa con el código pendiente, como hasta ahora.
- **Duplicados:** los identificadores no elegidos (`Analysis.alternativos`) también se buscan por código normalizado, en el análisis y otra vez bajo `BEGIN IMMEDIATE`. Así un juego guardado como `RY-<steam>` no se duplica cuando ahora gana `RY-v…`, y `RY-V11992` (legacy) coincide con `RY-v11992`. Prefijos distintos (`v`/`r`/`d_`/`RJ`/números) evitan colisiones entre plataformas.
- **Estado «Buggeado»** (empezado, pero bloqueado por errores): `estado` es texto libre sin CHECK, así que **no hay migración** ni se modifica ningún registro. Se añade al vocabulario (`ESTADOS`) entre Empezado y Terminado, al orden por estado (0–3, otros 4) y a una insignia propia. La sugerencia del día lo **excluye** como a Terminado, porque no se puede continuar. Filtros, contadores, panel y exportación ya eran dinámicos. Los editores Python legacy añaden el valor a su lista porque, al abrir un juego, cambiaban un estado desconocido por «Sin empezar», y al guardar se perdía.
**Consecuencias / pendientes.**
- La herramienta Python `tools/ryuugames` (ADR-022) conserva las reglas anteriores (slug ASCII, RJ/Steam): ya no hay paridad completa. La app de escritorio es la vía recomendada.
- Los 2 juegos actuales sin código no se reparan solos: la URL de origen no se guarda, así que una reparación automática tendría que buscar por título (dudosa, ADR-021). Se asignan a mano, o se reimportan por URL: el duplicado por título lo detecta.
- Un RJ del contenido podría ser el de una obra relacionada. Se acepta porque el slug y el título se miran antes.
- Las estadísticas del legacy v04 cuentan solo los tres estados anteriores.

## ADR-029 — Ocho temas de color sobre las variables CSS existentes
**Contexto (2026-12-31).** Se piden ocho temas oscuros (Blood Vein, Crimson Archive, Obsidian Gold, Blackened Brass, Amethyst Void, Esper Frost, Spira Sun, Chocobo Grove) sin cambiar la arquitectura: variables CSS por `data-theme`, lista `THEMES` y preferencia `rpglib.theme`.
**Decisión.**
- **Sin capa nueva ni renombrado.** Correspondencia con los tokens pedidos: background `--bg`, surface `--surface`, card `--surface-2`, border `--border`, accent `--accent`, text-primary `--text`, text-secondary `--muted`. Se añaden `--accent-hover-text`, `--danger-text`, `--danger` (ver abajo) y `--accent-hover`, que sustituye al `filter: brightness(1.1)` con el mismo color en los temas anteriores.
- **Cada tema declara solo su paleta.** El foco, la selección y los halos se derivan del acento con `color-mix` en una regla común a los ocho. Esper Frost y Spira Sun tienen acentos claros y bajan la mezcla del hover, y Esper Frost también la de la selección (con la común, ese texto quedaba en 3,7–4,2:1). También fijan un secundario propio en el halo de las tarjetas: lavanda y turquesa.
- **Paletas sin ajustes.** El texto sobre el acento es blanco en Blood Vein, Crimson Archive, Amethyst Void y Chocobo Grove, y oscuro en los demás. En hover es oscuro en los ocho (`--accent-hover-text`), porque el blanco no llega a 4,5:1 sobre ningún `Accent Hover`.
- **Los estados no dependen de la paleta.** Oscuro y los ocho temas comparten una sola regla con los pares de estado, error y aviso. «Empezado» pasa de ámbar a azul y «Sin empezar» de Noche a gris, por pedido del usuario, en todos los temas: así un estado no cambia de significado al cambiar de tema.
- **`--danger`** estaba sin definir (se usaba el valor de reserva `#d33`). Ahora es un token; los ocho temas usan `#ff8a80` porque `#d33` no llega a 4,5:1 sobre sus superficies.
**Límites.** El selector es un `<select>` nativo, sin muestras de color. Los bordes de panel son decorativos (1,4–2,6:1), como en los temas anteriores.

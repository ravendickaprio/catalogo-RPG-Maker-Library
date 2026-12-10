# Recuperar metadatos desde Ryuugames

Herramienta independiente (Python + Tkinter) que rellena **descripción**, **título** y **portada** de los juegos sin descripción consultando la API REST pública de WordPress de ryuugames.com. No depende de la app de escritorio. Las decisiones de diseño están en `docs/DECISIONS.md` (ADR-021).

## Aspecto
Usa el tema **Oscuro** y la fuente del catálogo (`legacy/python/catalogo_rpgmaker-v04.py`): la misma paleta, la Nerd Font de la carpeta `fuentes/` o del sistema, la fuente y el tamaño de `config.json`, y la barra de título oscura en Windows. Lo lee directamente del catálogo, así que no hay una copia de la paleta. Si el catálogo no está, la herramienta funciona igual con el estilo por defecto de Tk.

## Requisitos
- Python 3.10 o superior, con Tkinter (Windows: incluido; Fedora/Nobara: `sudo dnf install python3-tkinter`).
- Pillow: `python -m pip install -r tools/ryuugames/requirements.txt`.

## Uso
```
python tools/ryuugames/recuperar_ryuugames.py
```
1. **Seleccionar DB…** muestra el total de registros, los que no tienen descripción, los elegibles, los excluidos y los pendientes.
2. **Buscar (no modifica la DB)** consulta cada código elegible, con una solicitud cada 3 s por defecto (mínimo 1 s). Se puede cancelar en cualquier momento y el progreso se guarda tras cada juego.
3. Revisa la tabla y el panel de detalle (descripción, URL y portada). Marca con clic o Espacio en la columna **Aplicar**. Solo se pueden marcar las coincidencias **verificadas** que tengan descripción.
4. **Aplicar seleccionados…** crea un backup y aplica los cambios en una transacción.

Las sesiones se pueden reanudar: al volver a abrir la misma DB solo se buscan los registros pendientes. Los errores HTTP se reintentan siempre. Los «no encontrado» y los «dudoso» solo se vuelven a buscar si marcas *Volver a buscar no encontrados y dudosos*.

## Reglas
- **Candidatos:** registros con `descripcion` NULL, vacía o solo con espacios.
- **Código:** se quita `RY-` solo para la búsqueda y el código guardado no cambia. Si el resultado no contiene la letra `R` (sin distinguir mayúsculas), el registro se excluye sin hacer ninguna solicitud. Los códigos vacíos o con caracteres raros son «inválidos».
- **Verificada:** el código aparece como palabra completa en la URL o en el título de exactamente una entrada. Si hay varias y solo una es `[ENG]`, se elige esa y se anota el motivo.
- **Dudosa:** el código solo aparece en el contenido, hay varias entradas sin una `[ENG]` única, o el código tiene menos de 5 dígitos seguidos.
- **No encontrado o dudoso:** el registro no se toca.
- **Título:** se limpia de `[ENG]`, versiones `(V1.2)` y códigos `(RJ…)`. Solo sustituye títulos provisionales (`RY 12345`, vacío o igual al código). Para sustituir un título significativo, haz clic en «Reemplazar título» de esa fila.
- **Descripción:** el texto del bloque `DESCRIPTION`, sin HTML, con el idioma original y un máximo de 400 caracteres, cortando por palabra.
- **Portada:** la imagen destacada de la entrada. Se guarda en `imagen` como WebP de 300×300 con calidad 65, el mismo formato que usa la app Python, y **solo si el registro no tiene imagen**.
- No se modifican `codigo`, `estado`, `idioma`, `ruta`, `pagina`, `tipo`, `puntuacion` ni las etiquetas. Si un registro recibió una descripción después de la búsqueda (desde la app o el editor), se omite.
- Si el sitio responde 403/429/503 o con un desafío anti-bot, el proceso **se detiene**. No se intenta eludir.

## Importar un juego desde una URL
**Importar desde URL…** (se activa al elegir una DB) agrega **un** juego nuevo a partir de la URL de su publicación (`ryuugames.com/<slug>/`). Ver ADR-022.
- Se consulta la API REST por *slug*, no el HTML. Solo se aceptan URLs http(s) del dominio `ryuugames.com`; no se aceptan categorías, etiquetas ni páginas.
- El código RJ (6 u 8 dígitos) se toma **solo del slug y del título**, nunca del contenido. Si hay varios distintos o ninguno, no se importa. Se guarda como `RY-RJ…`.
- **Sin RJ:** si el slug y el título no tienen RJ, se usa el id de Steam de un único enlace `store.steampowered.com/app/<id>` del contenido (los enlaces de imágenes `steamstatic` se ignoran). Se guarda como `RY-<id>`; con varios enlaces distintos o ninguno, no se importa.
- **Duplicados:** si el código ya existe (con o sin `RY-`, sin distinguir mayúsculas ni `-`, `_`, espacios) no se agrega y no se descarga la portada. Si hay un título igual (normalizado, de 4 o más caracteres), se pide confirmar que es otro juego. La comprobación se repite dentro de la transacción.
- Debe tener bloque `DESCRIPTION` y, si tiene portada, esta debe ser válida (WebP 300×300 q65, en memoria). Sin portada se agrega sin imagen, con aviso.
- Se inserta una sola fila con `pagina='ryuugames'` y `tipo='RPG'`; el resto de columnas toma el valor por defecto de la tabla (`estado='Sin empezar'`, `idioma='Español'`…). Es un único `INSERT` en una transacción que se revierte ante cualquier error, y no se escriben archivos salvo el backup: como la app de escritorio, se hace un backup automático antes de la primera alta de cada DB abierta.

## Sincronizar tags
**Sincronizar tags…** (se activa al elegir una DB) agrega a cada juego con `pagina='ryuugames'` los tags de su publicación. **Analizar** no modifica la DB; **Aplicar seleccionados…** escribe.
- Solo cuentan las etiquetas (`post_tag`, el bloque TAGS de la página); las categorías se ignoran. Nombres normalizados: entidades HTML, NFC y espacios colapsados; sin duplicados (mayúsculas/minúsculas ASCII como `COLLATE NOCASE`), máx. 100 caracteres.
- Misma validación de coincidencia que arriba; los códigos excluidos o inválidos no hacen ninguna solicitud. Si la publicación tiene etiquetas pero la respuesta no las trae, es un error de parsing, no «sin tags».
- **Solo suma:** reutiliza el tag global si ya existe (con su grafía), crea los que faltan e inserta las asociaciones que no existían. No borra ni modifica tags, asociaciones ni la tabla `juegos`. Máximo 50 tags por juego (como la app): el excedente se omite y se anota.
- Aplicar crea un backup, revalida cada juego bajo bloqueo y es una sola transacción (se revierte entera ante un error). Repetirlo no inserta nada.
- *Volver a consultar* repite no encontrados, dudosos y sin tags; las verificadas no se vuelven a consultar.
- Archivos en `recuperacion_ryuugames/`: `<db>_tags_sesion.json` (reanudar) e `informe_tags_<fecha>.csv` / `.txt` (tras analizar y tras aplicar).

### Buscar por título los juegos sin tags
La casilla **Buscar por título los juegos sin tags** añade una segunda estrategia para los juegos de Ryuugames sin ninguna asociación de tags (también los de código Steam `RY-1092000`, que la búsqueda por código excluye). Una solicitud por juego, con el título limpio (sin `[ENG]`, versión ni códigos); se omiten títulos provisionales, vacíos o de menos de 4 caracteres.
- **Verificada** solo si el título normalizado es idéntico (una sola entrada, o la única `[ENG]`) y el código de la publicación, si lo tiene, no contradice el del juego; o si no hay título idéntico pero el código RJ/Steam de la publicación coincide con el del juego.
- **Dudosa** (no seleccionable, se muestra el enlace para revisarla): título idéntico con otro código, varias entradas idénticas sin una única `[ENG]`, o título muy parecido (similitud >= 85 %). Nunca se acepta el primer resultado sin comprobarlo. Lo demás es **no encontrado**.
- Mismas garantías de siempre: solo suma tags, no toca `idioma`, `tipo` ni otras columnas, y al aplicar se comprueba que código y título sigan igual. Un resultado por código no encontrado/dudoso no impide la búsqueda por título.

## Archivos generados
Junto a la DB:
- `backups/<db>.bak-<fecha>-ryuugames`: copia hecha con la API de backup de SQLite y verificada con `integrity_check`. No sobrescribe backups anteriores.
- `recuperacion_ryuugames/`, con:
  - `cache/<código>.<ext>`: imágenes originales, para no descargarlas dos veces;
  - `<db>_sesion.json`: resultado por registro, que permite reanudar;
  - `informe_<fecha>.txt` y `.csv`: resumen y detalle por registro;
  - `ryuugames_<fecha>.log`.

## Pruebas
```
python -m unittest discover -s tools/ryuugames -v
```
Usan una DB sintética y respuestas de ejemplo, sin red.

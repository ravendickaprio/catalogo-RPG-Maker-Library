# Traducción de descripciones al español

Herramienta independiente: crea una copia traducida de la base de datos y nunca escribe en la original.

## Requisitos

Python 3.9 o posterior. Para el proveedor Google:
python -m pip install deep-translator

El proveedor Google de deep-translator no requiere API key, pero depende de un servicio web de terceros no oficial y puede aplicar límites o cambiar su funcionamiento. También se admite una instancia LibreTranslate propia.

## Uso

Desde la raíz del repositorio:
python tools/traducir_descripciones.py --source juegos.db

Por defecto crea juegos_es.db junto a la base original. Para elegir destino:
python tools/traducir_descripciones.py --source juegos.db --output /ruta/juegos_es.db

Vista previa:
python tools/traducir_descripciones.py --source juegos.db --dry-run

Procesar por tandas:
python tools/traducir_descripciones.py --source juegos.db --limit 25

LibreTranslate:
python tools/traducir_descripciones.py --source juegos.db --provider libretranslate --api-url http://localhost:5000

## Seguridad y reanudación

- La base original se abre en modo solo lectura.
- La copia se crea mediante SQLite backup, conservando tablas, relaciones y BLOB de imágenes.
- Solo se modifica juegos.descripcion en la copia.
- Se añade una tabla auxiliar _traducciones_descripcion para registrar el hash del texto original, la traducción y el proveedor.
- Cada resultado se confirma individualmente; al reanudar se omiten los textos ya traducidos que no cambiaron.
- Si la salida ya existe, no se sobrescribe ni se vuelve a clonar, para conservar el avance.
- Solo se envían al traductor descripciones que contienen caracteres japoneses.
- No se traducen títulos, tags ni otros campos.
- --overwrite fuerza la retraducción de las descripciones japonesas detectadas.

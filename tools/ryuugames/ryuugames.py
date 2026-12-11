"""Recuperación de títulos, descripciones y portadas desde Ryuugames (ADR-021).

Núcleo sin interfaz: filtro de códigos, búsqueda por la API REST pública de
WordPress, validación conservadora, extracción, sesión reanudable, backup y
aplicación transaccional. La GUI está en recuperar_ryuugames.py.
"""
import csv
import difflib
import html
import http.client
import io
import json
import logging
import os
import re
import sqlite3
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path

BASE = "https://www.ryuugames.com"
USER_AGENT = "RPGMakerLibrary-metadata/1.0"
DESC_MAX = 400
IMG_MAX = (300, 300)          # igual que catalogo_rpgmaker-v04.py
IMG_CALIDAD = 65
IMG_MAX_BYTES = 15 * 1024 * 1024
WS = "char(32,9,10,11,12,13,160)"  # espacios que cuentan como «vacío» en SQL
VACIA = f"trim(coalesce(descripcion,''), {WS}) = ''"

log = logging.getLogger("ryuugames")


# ---------------------------------------------------------------- códigos
def clasificar_codigo(codigo):
    """Devuelve (código de búsqueda | None, 'elegible' | 'excluido' | 'invalido')."""
    if codigo is None or not str(codigo).strip():
        return None, "invalido"
    c = str(codigo).strip()
    if c[:3].upper() == "RY-":
        c = c[3:].strip()
    if not c or not re.fullmatch(r"[A-Za-z0-9_-]+", c):
        return None, "invalido"
    return (c, "elegible") if "R" in c.upper() else (c, "excluido")


def es_titulo_provisional(titulo, codigo, codigo_busqueda):
    t = (titulo or "").strip()
    if not t or re.fullmatch(r"RY[\s_-]+\S+", t, re.I):
        return True
    return t.upper() in {str(codigo or "").strip().upper(), (codigo_busqueda or "").upper()}


# ---------------------------------------------------------------- DB (lectura)
def conectar_ro(db_path):
    return sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)


def leer_candidatos(db_path):
    """Registros sin descripción, clasificados. No lee BLOBs."""
    con = conectar_ro(db_path)
    try:
        total = con.execute("SELECT count(*) FROM juegos").fetchone()[0]
        filas = con.execute(
            "SELECT id, codigo, titulo, (imagen IS NULL OR length(imagen) = 0) "
            f"FROM juegos WHERE {VACIA} ORDER BY id").fetchall()
    finally:
        con.close()
    regs = []
    for id_, codigo, titulo, sin_img in filas:
        busq, clase = clasificar_codigo(codigo)
        regs.append({"id": id_, "codigo": codigo, "codigo_busqueda": busq, "clase": clase,
                     "titulo": titulo or "", "sin_imagen": bool(sin_img),
                     "titulo_provisional": es_titulo_provisional(titulo, codigo, busq)})
    return total, regs


# ---------------------------------------------------------------- HTTP
class Bloqueado(Exception):
    """El sitio limita o bloquea: se detiene todo el proceso."""


class ErrorHttp(Exception):
    pass


class Cancelado(Exception):
    pass


class Cliente:
    """Solicitudes secuenciales con intervalo, timeout y reintentos limitados."""

    def __init__(self, intervalo=3.0, timeout=20, reintentos=2, cancel=None, abrir=None):
        self.intervalo, self.timeout, self.reintentos = intervalo, timeout, reintentos
        self.cancel = cancel or threading.Event()
        self.abrir = abrir or urllib.request.urlopen
        self._ultimo = 0.0
        self.solicitudes = 0

    def _esperar(self, segundos):
        if self.cancel.wait(max(0.0, segundos)):
            raise Cancelado()

    def get(self, url, max_bytes=IMG_MAX_BYTES):
        for intento in range(self.reintentos + 1):
            self._esperar(self._ultimo + self.intervalo - time.monotonic())
            self._ultimo = time.monotonic()
            self.solicitudes += 1
            try:
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                with self.abrir(req, timeout=self.timeout) as r:
                    datos = r.read(max_bytes + 1)
                if len(datos) > max_bytes:
                    raise ErrorHttp(f"respuesta mayor de {max_bytes} bytes")
                if b"Just a moment" in datos[:4096] and b"<html" in datos[:4096].lower():
                    raise Bloqueado("desafío anti-bot (Cloudflare)")
                return datos
            except urllib.error.HTTPError as e:
                if e.code in (403, 429, 503):
                    raise Bloqueado(f"HTTP {e.code}") from e
                if e.code < 500 or intento == self.reintentos:
                    raise ErrorHttp(f"HTTP {e.code}") from e
            except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
                if intento == self.reintentos:
                    raise ErrorHttp(f"conexión: {getattr(e, 'reason', e)}") from e
            log.warning("reintento %d: %s", intento + 1, url)
            self._esperar(self.intervalo * 2 ** intento)
        raise AssertionError("inalcanzable")


def url_busqueda(codigo, embed="wp:featuredmedia"):
    q = urllib.parse.urlencode({
        "search": codigo, "per_page": 10, "_embed": embed,
        "_fields": "id,link,slug,title,content,featured_media,tags,_links,_embedded"})
    return f"{BASE}/wp-json/wp/v2/posts?{q}"


# ---------------------------------------------------------------- validación y extracción
def _contiene_codigo(texto, codigo):
    return re.search(rf"(?<![a-z0-9]){re.escape(codigo.lower())}(?![a-z0-9])", (texto or "").lower()) is not None


def validar(codigo, posts):
    """Devuelve (validación, post | None, motivo)."""
    if not posts:
        return "no_encontrado", None, "la búsqueda no devolvió resultados"
    titulo = lambda p: html.unescape((p.get("title") or {}).get("rendered", ""))
    buenos = [p for p in posts if _contiene_codigo(p.get("slug"), codigo) or _contiene_codigo(titulo(p), codigo)]
    if buenos and not re.search(r"\d{5,}", codigo):
        return "dudosa", None, "código demasiado corto (menos de 5 dígitos): no identifica un juego de forma fiable"
    if len(buenos) == 1:
        return "verificada", buenos[0], ""
    if len(buenos) > 1:
        # mismo juego publicado en japonés y en inglés: se prefiere la única entrada [ENG]
        eng = [p for p in buenos if re.match(r"\s*\[ENG\]", titulo(p), re.I)]
        if len(eng) == 1:
            return "verificada", eng[0], f"{len(buenos)} entradas con el código; se eligió la versión [ENG]"
        return "dudosa", None, f"{len(buenos)} entradas con el código en título/URL"
    if any(_contiene_codigo((p.get("content") or {}).get("rendered"), codigo) for p in posts):
        return "dudosa", None, "el código solo aparece en el contenido, no en título ni URL"
    return "no_encontrado", None, f"{len(posts)} resultado(s) sin el código"


def limpiar_titulo(raw):
    """Quita [ENG] y similares, versiones «(V1.2)» y códigos «(RJ0123, RA45)»."""
    t = html.unescape(raw or "")
    t = re.sub(r"\[[^\]]*\]", " ", t)
    t = re.sub(r"\(\s*v(?:er(?:sion)?)?\.?\s*\d[^)]*\)", " ", t, flags=re.I)
    t = re.sub(r"\(\s*R[A-Z]?\d{3,}(?:\s*[,/&;-]\s*R[A-Z]?\d{3,})*\s*\)", " ", t, flags=re.I)
    t = re.sub(r"\s+", " ", t).strip(" -–|")
    return t if re.search(r"\w", t) else ""  # solo etiquetas: no se propone título


class _Descripcion(HTMLParser):
    FIN = {"h1", "h2", "h3", "h4", "h5", "h6", "script", "iframe"}
    SALTO = {"p", "br", "div", "li"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.en_titulo = 0
        self.estado = "antes"   # antes → dentro → fin
        self.partes = []

    def handle_starttag(self, tag, attrs):
        if self.estado == "antes" and tag in {"h1", "h2", "h3", "h4", "h5", "h6", "strong", "b"}:
            self.en_titulo += 1
        elif self.estado == "dentro":
            # las capturas siguen a la descripción: una imagen la cierra si ya hay texto
            if (tag in self.FIN or "ryuu-sl" in (dict(attrs).get("class") or "")
                    or (tag == "img" and "".join(self.partes).strip())):
                self.estado = "fin"
            elif tag in self.SALTO:
                self.partes.append(" ")

    def handle_endtag(self, tag):
        if self.estado == "antes" and self.en_titulo and tag in {"h1", "h2", "h3", "h4", "h5", "h6", "strong", "b"}:
            self.en_titulo -= 1

    def handle_data(self, data):
        if self.estado == "antes" and self.en_titulo and re.fullmatch(r"DESCRIPTION\s*:?", data.strip(), re.I):
            self.estado = "dentro"
        elif self.estado == "dentro":
            if re.match(r"\s*LINK DOWNLOAD", data):  # a veces es un <span>, no un encabezado
                self.estado = "fin"
            else:
                self.partes.append(data)


def recortar(texto, n=DESC_MAX):
    if len(texto) <= n:
        return texto
    corte = texto[:n]
    if texto[n] != " " and " " in corte:
        corte = corte.rsplit(" ", 1)[0]
    return corte.rstrip(" ,;:-")


def extraer_descripcion(contenido_html):
    p = _Descripcion()
    p.feed(contenido_html or "")
    texto = re.sub(r"\s+", " ", "".join(p.partes)).strip()
    return recortar(texto)


def url_imagen(post):
    """Portada destacada; si no hay, la primera imagen wp-image del contenido."""
    for m in (post.get("_embedded") or {}).get("wp:featuredmedia") or []:
        if isinstance(m, dict) and str(m.get("source_url", "")).startswith("https://"):
            return m["source_url"]
    h = (post.get("content") or {}).get("rendered") or ""
    for tag in re.findall(r"<img\b[^>]*>", h):
        if re.search(r"\bwp-image-\d+", tag):
            m = re.search(r"""\bsrc=["'](https://[^"']+)["']""", tag)
            if m:
                return html.unescape(m.group(1))
    return ""


# ---------------------------------------------------------------- imágenes
def a_webp(datos):
    """Valida la imagen y la convierte como el legacy: 300×300, fondo blanco, WebP q65."""
    from PIL import Image
    Image.open(io.BytesIO(datos)).verify()
    img = Image.open(io.BytesIO(datos))
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        img = img.convert("RGBA")
        fondo = Image.new("RGB", img.size, (255, 255, 255))
        fondo.paste(img, mask=img.split()[3])
        img = fondo
    else:
        img = img.convert("RGB")
    img.thumbnail(IMG_MAX, Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "WEBP", quality=IMG_CALIDAD, method=6)
    return buf.getvalue()


def ruta_cache(carpeta, codigo, url):
    ext = Path(urllib.parse.urlparse(url).path).suffix.lower()
    ext = ext if ext in {".jpg", ".jpeg", ".png", ".webp", ".gif"} else ".img"
    seguro = re.sub(r"[^A-Za-z0-9_-]", "_", codigo)
    return Path(carpeta) / "cache" / f"{seguro}{ext}"


def descargar_imagen(cliente, url, destino):
    """Descarga a la caché si no hay ya una copia válida. Devuelve la ruta."""
    destino = Path(destino)
    if destino.exists():
        try:
            a_webp(destino.read_bytes())
            return destino
        except Exception:
            log.warning("caché inválida, se descarga de nuevo: %s", destino)
    datos = cliente.get(url)
    a_webp(datos)  # lanza si no es una imagen válida; no se guarda nada
    destino.parent.mkdir(parents=True, exist_ok=True)
    tmp = destino.with_suffix(destino.suffix + ".tmp")
    tmp.write_bytes(datos)
    os.replace(tmp, destino)
    return destino


# ---------------------------------------------------------------- sesión
def carpeta_trabajo(db_path):
    return Path(db_path).resolve().parent / "recuperacion_ryuugames"


def ruta_sesion(db_path, sufijo=""):
    return carpeta_trabajo(db_path) / f"{Path(db_path).stem}{sufijo}_sesion.json"


def cargar_sesion(db_path, sufijo=""):
    p = ruta_sesion(db_path, sufijo)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def guardar_sesion(db_path, sesion, sufijo=""):
    p = ruta_sesion(db_path, sufijo)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(sesion, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def seleccionable(r):
    return r.get("validacion") == "verificada" and bool(r.get("descripcion")) and not r.get("aplicado")


# ---------------------------------------------------------------- búsqueda
def procesar_registro(cliente, reg, carpeta):
    """Busca un registro elegible. Nunca toca la DB."""
    r = {"id": reg["id"], "codigo": reg["codigo"], "codigo_busqueda": reg["codigo_busqueda"],
         "titulo_actual": reg["titulo"], "titulo_provisional": reg["titulo_provisional"],
         "sin_imagen": reg["sin_imagen"], "titulo_encontrado": "", "url": "", "descripcion": "",
         "imagen_url": "", "imagen_archivo": "", "estado_busqueda": "", "validacion": "",
         "extraccion": "", "motivo": "", "aplicado": False}
    try:
        posts = json.loads(cliente.get(url_busqueda(reg["codigo_busqueda"]), max_bytes=8 * 1024 * 1024))
        if not isinstance(posts, list):
            raise ValueError("la API no devolvió una lista")
    except ErrorHttp as e:
        r.update(estado_busqueda="error_http", motivo=str(e))
        return r
    except ValueError as e:
        r.update(estado_busqueda="error_parsing", motivo=f"JSON inválido: {e}")
        return r
    r["estado_busqueda"] = "con_resultados" if posts else "sin_resultados"
    r["validacion"], post, r["motivo"] = validar(reg["codigo_busqueda"], posts)
    if not post:
        return r
    try:
        r["url"] = post.get("link", "")
        r["titulo_encontrado"] = limpiar_titulo((post.get("title") or {}).get("rendered", ""))
        r["descripcion"] = extraer_descripcion((post.get("content") or {}).get("rendered", ""))
        r["imagen_url"] = url_imagen(post)
    except Exception as e:  # HTML inesperado: el registro queda intacto
        r.update(estado_busqueda="error_parsing", validacion="", motivo=f"parsing: {e}")
        return r
    faltas = []
    if not r["descripcion"]:
        faltas.append("sin bloque DESCRIPTION")
    if reg["sin_imagen"]:
        if not r["imagen_url"]:
            faltas.append("sin imagen")
        else:
            try:
                destino = ruta_cache(carpeta, reg["codigo_busqueda"], r["imagen_url"])
                r["imagen_archivo"] = str(descargar_imagen(cliente, r["imagen_url"], destino))
            except ErrorHttp as e:
                faltas.append(f"imagen: {e}")
            except (Bloqueado, Cancelado):
                raise
            except Exception as e:
                faltas.append(f"imagen inválida: {e}")
    r["extraccion"] = "ok" if not faltas else "; ".join(faltas)
    if not r["descripcion"]:
        r["motivo"] = "coincidencia verificada pero sin descripción extraíble"
    return r


FINALES = {"verificada", "dudosa", "no_encontrado"}


def pendientes(regs, sesion, reintentar=False):
    """Elegibles que hay que (re)buscar.

    Se reintentan siempre los errores HTTP/parsing y las verificadas con extracción
    incompleta; las dudosas y no encontradas solo con `reintentar`.
    """
    out = []
    for reg in regs:
        if reg["clase"] != "elegible":
            continue
        prev = sesion.get(str(reg["id"]))
        if prev and prev.get("codigo") == reg["codigo"] and prev.get("validacion") in FINALES:
            if prev["validacion"] == "verificada":
                if prev.get("extraccion") == "ok":
                    continue
            elif not reintentar:
                continue
        out.append(reg)
    return out


def buscar(db_path, cliente, reintentar=False, progreso=None):
    """Dry run: busca los pendientes y guarda la sesión tras cada registro.

    Devuelve (sesion, motivo_parada | None). No modifica la DB.
    """
    carpeta = carpeta_trabajo(db_path)
    _, regs = leer_candidatos(db_path)
    sesion = cargar_sesion(db_path)
    cola = pendientes(regs, sesion, reintentar)
    for i, reg in enumerate(cola, 1):
        if progreso:
            progreso(i - 1, len(cola), reg["codigo_busqueda"])
        try:
            r = procesar_registro(cliente, reg, carpeta)
        except Cancelado:
            return sesion, "cancelado por el usuario"
        except Bloqueado as e:
            log.error("detenido por el sitio: %s", e)
            return sesion, f"el sitio bloqueó o limitó las solicitudes ({e}); proceso detenido"
        log.info("%s → %s %s %s", reg["codigo_busqueda"], r["estado_busqueda"], r["validacion"], r["motivo"])
        sesion[str(reg["id"])] = r
        guardar_sesion(db_path, sesion)
    if progreso:
        progreso(len(cola), len(cola), "")
    return sesion, None


# ---------------------------------------------------------------- backup y aplicación
def crear_backup(db_path):
    """Copia con la API de backup de SQLite + integrity_check.

    Se llama con el bloqueo RESERVED ya tomado (BEGIN IMMEDIATE en otra conexión): nadie
    más puede escribir, así que la copia es exactamente el estado al que se aplicarán los
    cambios, y `backup()` (que reintenta sin límite ante BUSY) no puede quedarse esperando.
    """
    db_path = Path(db_path).resolve()
    carpeta = db_path.parent / "backups"
    carpeta.mkdir(exist_ok=True)
    base = f"{db_path.name}.bak-{datetime.now():%Y%m%d-%H%M%S}-ryuugames"
    destino, n = carpeta / base, 1
    while destino.exists():
        destino, n = carpeta / f"{base}-{n}", n + 1
    src, dst = conectar_ro(db_path), sqlite3.connect(destino)
    try:
        src.backup(dst)
        ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        dst.close()
        src.close()
    if ok != "ok":
        raise RuntimeError(f"el backup no pasó integrity_check: {ok}")
    return destino


def aplicar(db_path, sesion, ids, reemplazar_titulo=()):
    """Aplica los registros `ids` (solo los seleccionables) en una transacción.

    Devuelve dict con backup, actualizados, omitidos (id → motivo), imagenes, imagenes_fallidas.
    """
    elegidos = [sesion[str(i)] for i in ids if str(i) in sesion and seleccionable(sesion[str(i)])]
    res = {"backup": None, "actualizados": [], "omitidos": {}, "imagenes": 0, "imagenes_fallidas": 0}
    if not elegidos:
        return res
    webps = {}
    for r in elegidos:  # conversión fuera de la transacción
        if r.get("imagen_archivo"):
            try:
                webps[r["id"]] = a_webp(Path(r["imagen_archivo"]).read_bytes())
            except Exception as e:
                log.warning("imagen %s no aplicable: %s", r["codigo_busqueda"], e)
                res["imagenes_fallidas"] += 1
    reemplazar = {int(i) for i in reemplazar_titulo}
    con = sqlite3.connect(db_path, isolation_level=None, timeout=5)
    try:
        con.execute("BEGIN IMMEDIATE")  # si la DB está bloqueada, el error real llega intacto
    except BaseException:
        con.close()
        raise
    try:
        res["backup"] = str(crear_backup(db_path))
        for r in elegidos:
            fila = con.execute(f"SELECT titulo, {VACIA} FROM juegos WHERE id=? AND codigo IS ?",
                               (r["id"], r["codigo"])).fetchone()
            if not fila:
                res["omitidos"][r["id"]] = "el registro ya no existe o cambió su código"
                continue
            if not fila[1]:
                res["omitidos"][r["id"]] = "la descripción ya no está vacía"
                continue
            con.execute(f"UPDATE juegos SET descripcion=? WHERE id=? AND {VACIA}", (r["descripcion"], r["id"]))
            autorizado = r["id"] in reemplazar and fila[0] == r["titulo_actual"]  # no si se editó entretanto
            if r["titulo_encontrado"] and (autorizado or
                                           es_titulo_provisional(fila[0], r["codigo"], r["codigo_busqueda"])):
                con.execute("UPDATE juegos SET titulo=? WHERE id=?", (r["titulo_encontrado"], r["id"]))
            if r["id"] in webps:
                cur = con.execute("UPDATE juegos SET imagen=? WHERE id=? AND (imagen IS NULL OR length(imagen)=0)",
                                  (webps[r["id"]], r["id"]))
                res["imagenes"] += cur.rowcount
            res["actualizados"].append(r["id"])
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:  # SQLite pudo revertir sola (p. ej. disco lleno)
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()
    for i in res["actualizados"]:
        sesion[str(i)]["aplicado"] = True
    guardar_sesion(db_path, sesion)
    return res


# ---------------------------------------------------------------- informes
CSV_CAMPOS = [("codigo", "Código original"), ("codigo_busqueda", "Código utilizado"),
              ("titulo_actual", "Título original"), ("titulo_encontrado", "Título recuperado"),
              ("url", "URL"), ("estado_busqueda", "Estado de búsqueda"), ("validacion", "Estado de validación"),
              ("extraccion", "Resultado de la extracción"), ("motivo", "Motivo de omisión o error"),
              ("aplicado", "Aplicado")]


def filas_informe(regs, sesion):
    """Una fila por registro sin descripción: excluidos/inválidos + resultados de sesión."""
    filas = []
    for reg in regs:
        if reg["clase"] != "elegible":
            filas.append({"codigo": reg["codigo"], "codigo_busqueda": reg["codigo_busqueda"] or "",
                          "titulo_actual": reg["titulo"], "estado_busqueda": "no_buscado",
                          "validacion": reg["clase"],
                          "motivo": "código inválido" if reg["clase"] == "invalido" else "sin «R» tras quitar RY-"})
        else:
            filas.append(sesion.get(str(reg["id"]), {"codigo": reg["codigo"], "codigo_busqueda": reg["codigo_busqueda"],
                                                     "titulo_actual": reg["titulo"], "estado_busqueda": "pendiente"}))
    return filas


def resumen(total, regs, sesion, aplicacion=None):
    rs = [sesion[str(r["id"])] for r in regs if str(r["id"]) in sesion]
    cuenta = lambda f: sum(1 for r in rs if f(r))
    ap = aplicacion or {}
    return {
        "Total de registros": total,
        "Registros sin descripción": len(regs),
        "Registros elegibles": sum(r["clase"] == "elegible" for r in regs),
        "Excluidos por no contener R": sum(r["clase"] == "excluido" for r in regs),
        "Código inválido": sum(r["clase"] == "invalido" for r in regs),
        "Procesados": len(rs),
        "Coincidencias verificadas": cuenta(lambda r: r.get("validacion") == "verificada"),
        "Coincidencias dudosas": cuenta(lambda r: r.get("validacion") == "dudosa"),
        "No encontrados": cuenta(lambda r: r.get("validacion") == "no_encontrado"),
        "Errores HTTP": cuenta(lambda r: r.get("estado_busqueda") == "error_http"),
        "Errores de parsing": cuenta(lambda r: r.get("estado_busqueda") == "error_parsing"),
        "Imágenes descargadas": cuenta(lambda r: bool(r.get("imagen_archivo"))),
        "Imágenes fallidas": cuenta(lambda r: "imagen" in (r.get("extraccion") or "")),
        "Registros actualizados (total en sesión)": cuenta(lambda r: r.get("aplicado")),
        "Actualizados en esta aplicación": len(ap.get("actualizados", [])),
        "Omitidos en esta aplicación": len(ap.get("omitidos", {})),
    }


def _escribir_informe(db_path, prefijo, cabecera, filas, lineas):
    carpeta = carpeta_trabajo(db_path)
    carpeta.mkdir(parents=True, exist_ok=True)
    sello = f"{datetime.now():%Y%m%d-%H%M%S}"
    csv_path, txt_path = carpeta / f"{prefijo}_{sello}.csv", carpeta / f"{prefijo}_{sello}.txt"
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(cabecera)
        w.writerows(filas)
    txt_path.write_text("\n".join(lineas) + "\n", encoding="utf-8")
    return csv_path, txt_path


def escribir_informes(db_path, total, regs, sesion, aplicacion=None):
    lineas = [f"{k}: {v}" for k, v in resumen(total, regs, sesion, aplicacion).items()]
    if aplicacion and aplicacion.get("backup"):
        lineas.append(f"Backup: {aplicacion['backup']}")
    return _escribir_informe(db_path, "informe", [t for _, t in CSV_CAMPOS],
                             ([fila.get(k, "") for k, _ in CSV_CAMPOS] for fila in filas_informe(regs, sesion)), lineas)


# ---------------------------------------------------------------- sincronizar tags
TAGS_MAX_JUEGO = 50    # igual que write.rs validate_input
TAGS_MAX_LONG = 100
FINALES_TAGS = {"verificada", "sin_tags", "no_encontrado", "dudosa"}
_MINUS_ASCII = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def norm_tag(nombre):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", html.unescape(nombre or ""))).strip()


def clave_tag(nombre):
    """Minúsculas solo ASCII, como el COLLATE NOCASE de SQLite."""
    return norm_tag(nombre).translate(_MINUS_ASCII)


def extraer_tags(post):
    """Nombres de las etiquetas (post_tag) de la publicación; las categorías no cuentan."""
    grupos = (post.get("_embedded") or {}).get("wp:term") or []
    terminos = [t for g in grupos if isinstance(g, list) for t in g
                if isinstance(t, dict) and t.get("taxonomy") == "post_tag"]
    if post.get("tags") and not terminos:
        raise ValueError("la publicación tiene etiquetas pero la respuesta no las incluye")
    vistos, out = set(), []
    for t in terminos:
        n = norm_tag(t.get("name"))
        if n and "\x00" not in n and len(n) <= TAGS_MAX_LONG and clave_tag(n) not in vistos:
            vistos.add(clave_tag(n))
            out.append(n)
    return out


def leer_juegos_tags(db_path):
    """(total, regs de Ryuugames, {juego_id: [tags]}, {clave: (tag_id, nombre)}). Solo lectura, sin BLOBs."""
    con = conectar_ro(db_path)
    try:
        total = con.execute("SELECT count(*) FROM juegos").fetchone()[0]
        filas = con.execute("SELECT id, codigo, titulo FROM juegos "
                            "WHERE lower(trim(coalesce(pagina,''))) = 'ryuugames' ORDER BY id").fetchall()
        locales = {}
        for j, nombre in con.execute("SELECT jt.juego_id, t.nombre FROM juego_tags jt JOIN tags t ON t.id = jt.tag_id"):
            locales.setdefault(j, []).append(nombre)
        globales = {}
        for id_, nombre in con.execute("SELECT id, nombre FROM tags ORDER BY id"):
            globales.setdefault(clave_tag(nombre), (id_, norm_tag(nombre)))
    finally:
        con.close()
    regs = []
    for id_, codigo, titulo in filas:
        busq, clase = clasificar_codigo(codigo)
        regs.append({"id": id_, "codigo": codigo, "titulo": titulo or "", "codigo_busqueda": busq, "clase": clase})
    return total, regs, locales, globales


def elegible_por_nombre(reg, locales):
    """Juego de Ryuugames sin ninguna asociación de tags y con un título utilizable para buscar."""
    t = reg["titulo"]
    return (reg["id"] not in locales and bool(limpiar_titulo(t))
            and not es_titulo_provisional(t, reg["codigo"], reg["codigo_busqueda"]) and len(_norm_titulo(t)) >= 4)


def validar_nombre(reg, posts):
    """Como `validar`, pero por título (conservador). Devuelve (estado, post | None, motivo).

    «dudosa» puede traer el post candidato para que el usuario lo revise; nunca se aplica.
    """
    if not posts:
        return "no_encontrado", None, "la búsqueda por título no devolvió resultados"
    titulo = lambda p: html.unescape((p.get("title") or {}).get("rendered", ""))
    cb = (reg.get("codigo_busqueda") or "").lower()

    def ident(p):
        try:
            return identificar_juego(p)[0].lower()
        except ValueError:
            return ""
    loc = _norm_titulo(reg["titulo"])
    exactos = [p for p in posts if _norm_titulo(titulo(p)) == loc]
    if len(exactos) == 1:
        p = exactos[0]
        if cb and ident(p) and ident(p) != cb:
            return "dudosa", p, f"el título coincide, pero la publicación tiene otro código ({ident(p).upper()})"
        return "verificada", p, "título idéntico"
    if exactos:
        eng = [p for p in exactos if re.match(r"\s*\[ENG\]", titulo(p), re.I)]
        if len(eng) == 1 and not (cb and ident(eng[0]) and ident(eng[0]) != cb):
            return "verificada", eng[0], f"{len(exactos)} entradas con el mismo título; se eligió la versión [ENG]"
        return "dudosa", None, f"{len(exactos)} entradas con el mismo título"
    if cb:
        por_codigo = [p for p in posts if ident(p) == cb]
        if len(por_codigo) == 1:
            return "verificada", por_codigo[0], "coincide por código (el título difiere)"
        if por_codigo:
            return "dudosa", None, f"{len(por_codigo)} entradas con el código"
    esp = lambda x: re.sub(r"\s+", " ", limpiar_titulo(x).lower())
    mejor = max(posts, key=lambda p: difflib.SequenceMatcher(None, esp(reg["titulo"]), esp(titulo(p))).ratio())
    ratio = difflib.SequenceMatcher(None, esp(reg["titulo"]), esp(titulo(mejor))).ratio()
    if ratio >= 0.85:
        return "dudosa", mejor, f"título parecido ({ratio:.0%}): revisa la publicación"
    return "no_encontrado", None, f"{len(posts)} resultado(s) sin título coincidente"


def procesar_tags(cliente, reg, por_nombre=False):
    """Una búsqueda por juego (por código o, con `por_nombre`, por título). Nunca toca la DB."""
    r = {"id": reg["id"], "codigo": reg["codigo"], "codigo_busqueda": reg["codigo_busqueda"],
         "titulo": reg["titulo"], "url": "", "tags_web": [], "estado": "", "motivo": ""}
    try:
        if por_nombre:
            r.update(por_nombre=True, busqueda=limpiar_titulo(reg["titulo"]))
        posts = json.loads(cliente.get(url_busqueda(r["busqueda"] if por_nombre else reg["codigo_busqueda"], "wp:term"),
                                       max_bytes=8 * 1024 * 1024))
        if not isinstance(posts, list):
            raise ValueError("la API no devolvió una lista")
        validacion, post, r["motivo"] = (validar_nombre(reg, posts) if por_nombre
                                         else validar(reg["codigo_busqueda"], posts))
        if post:
            r["url"] = post.get("link", "")
        if validacion != "verificada":
            r["estado"] = validacion
            return r
        r["tags_web"] = extraer_tags(post)
    except ErrorHttp as e:
        r.update(estado="error_http", motivo=str(e))
        return r
    except ValueError as e:
        r.update(estado="error_parsing", motivo=f"parsing: {e}")
        return r
    r["estado"] = "verificada" if r["tags_web"] else "sin_tags"
    if not r["tags_web"]:
        r["motivo"] = "la publicación no tiene etiquetas"
    return r


def analizar_tags(db_path, cliente, reconsultar=False, progreso=None, por_nombre=False):
    """Dry run: consulta los juegos pendientes y guarda la sesión tras cada uno. No modifica la DB.

    Devuelve (sesion, motivo_parada | None). `reconsultar` repite también no encontrados, dudosos y sin tags.
    Con `por_nombre` la cola son los juegos sin tags buscados por título (ver `validar_nombre`).
    """
    _, regs, locales, _ = leer_juegos_tags(db_path)
    sesion = cargar_sesion(db_path, "_tags")

    def pendiente(reg):
        prev = sesion.get(str(reg["id"]))
        if not prev or prev.get("codigo") != reg["codigo"] or prev.get("estado") not in FINALES_TAGS:
            return True
        if por_nombre and not prev.get("por_nombre") and prev["estado"] != "verificada":
            return True  # un resultado por código fallido no impide la búsqueda por título
        if por_nombre and prev.get("por_nombre") and prev.get("titulo") != reg["titulo"]:
            return True
        return reconsultar and prev["estado"] != "verificada"
    if por_nombre:
        cola = [r for r in regs if elegible_por_nombre(r, locales) and pendiente(r)]
    else:
        cola = [r for r in regs if r["clase"] == "elegible" and pendiente(r)]
    for i, reg in enumerate(cola, 1):
        if progreso:
            progreso(i - 1, len(cola), reg["codigo_busqueda"] or reg["titulo"])
        try:
            r = procesar_tags(cliente, reg, por_nombre)
        except Cancelado:
            return sesion, "cancelado por el usuario"
        except Bloqueado as e:
            log.error("detenido por el sitio: %s", e)
            return sesion, f"el sitio bloqueó o limitó las solicitudes ({e}); proceso detenido"
        log.info("%s → %s %s", reg["codigo_busqueda"] or reg["titulo"], r["estado"], r["motivo"])
        sesion[str(reg["id"])] = r
        guardar_sesion(db_path, sesion, "_tags")
    if progreso:
        progreso(len(cola), len(cola), "")
    return sesion, None


def comparar(resultado, tags_locales, globales):
    """Qué cambiaría para un juego verificado. Los nuevos usan la grafía global si el tag ya existe."""
    locales = {clave_tag(t) for t in tags_locales}
    existentes, candidatos = [], []
    for t in resultado["tags_web"]:
        (existentes if clave_tag(t) in locales else candidatos).append(t)
    hueco = max(0, TAGS_MAX_JUEGO - len(locales))
    nuevos = [globales[clave_tag(t)][1] if clave_tag(t) in globales else t for t in candidatos[:hueco]]
    de_globales = [clave_tag(t) in globales for t in candidatos[:hueco]]
    return {"existentes": existentes, "nuevos": nuevos,
            "reutilizados": [n for n, g in zip(nuevos, de_globales) if g],
            "creados": [n for n, g in zip(nuevos, de_globales) if not g],
            "recortados": len(candidatos) - len(nuevos)}


def filas_tags(regs, sesion, tags_por_juego, globales):
    """Una fila de vista previa por juego de Ryuugames."""
    textos = {"no_encontrado": "No encontrado", "dudosa": "Coincidencia dudosa", "sin_tags": "Sin tags encontrados",
              "error_http": "Error HTTP", "error_parsing": "Error de parsing"}
    filas = []
    for reg in regs:
        f = {"id": reg["id"], "codigo": reg["codigo"] or "", "titulo": reg["titulo"], "url": "", "tags_web": [],
             "existentes": [], "nuevos": [], "creados": [], "estado": "", "motivo": "", "seleccionable": False}
        r = sesion.get(str(reg["id"]))
        vigente = bool(r) and r.get("codigo") == reg["codigo"] and (not r.get("por_nombre") or r.get("titulo") == reg["titulo"])
        if not vigente and reg["clase"] != "elegible":
            f.update(resultado="Excluido", motivo="código inválido" if reg["clase"] == "invalido" else "sin «R» tras quitar RY-")
        elif not vigente:
            f["resultado"] = "Pendiente"
        else:
            f.update(url=r["url"], tags_web=r["tags_web"], estado=r["estado"], motivo=r["motivo"])
            if r["estado"] != "verificada":
                f["resultado"] = textos[r["estado"]]
            else:
                c = comparar(r, tags_por_juego.get(reg["id"], []), globales)
                f.update(existentes=c["existentes"], nuevos=c["nuevos"], creados=c["creados"])
                if c["recortados"]:
                    f["motivo"] = f"{c['recortados']} tags omitidos por el límite de {TAGS_MAX_JUEGO} por juego"
                f["seleccionable"] = bool(c["nuevos"])
                f["resultado"] = f"Agregar {len(c['nuevos'])} tags" if c["nuevos"] else "Actualizado"
            if r.get("por_nombre"):
                f["motivo"] = "; ".join(x for x in (f["motivo"], "por título") if x)
        filas.append(f)
    return filas


def aplicar_tags(db_path, sesion, ids):
    """Agrega tags y asociaciones en una transacción. Solo INSERT: nunca borra ni toca `juegos`."""
    elegidos = [sesion[str(i)] for i in ids if sesion.get(str(i), {}).get("estado") == "verificada"
                and sesion[str(i)]["tags_web"]]
    res = {"backup": None, "juegos_actualizados": 0, "tags_creados": 0, "tags_reutilizados": 0,
           "asociaciones": 0, "omitidos": {}}
    if not elegidos:
        return res
    con = sqlite3.connect(db_path, isolation_level=None, timeout=5)
    con.execute("PRAGMA foreign_keys=ON")
    try:
        con.execute("BEGIN IMMEDIATE")
    except BaseException:
        con.close()
        raise
    try:
        res["backup"] = str(crear_backup(db_path))
        globales = {}
        for id_, nombre in con.execute("SELECT id, nombre FROM tags ORDER BY id"):
            globales.setdefault(clave_tag(nombre), (id_, norm_tag(nombre)))
        for r in elegidos:
            # por título también debe seguir igual el título buscado
            if not con.execute("SELECT 1 FROM juegos WHERE id=? AND codigo IS ?" + (" AND titulo IS ?" if r.get("por_nombre") else ""),
                               (r["id"], r["codigo"]) + ((r["titulo"],) if r.get("por_nombre") else ())).fetchone():
                res["omitidos"][r["id"]] = "el registro ya no existe o cambió su código" + (" o título" if r.get("por_nombre") else "")
                continue
            locales = [n for (n,) in con.execute(
                "SELECT t.nombre FROM juego_tags jt JOIN tags t ON t.id = jt.tag_id WHERE jt.juego_id=?", (r["id"],))]
            nuevos = comparar(r, locales, globales)["nuevos"]
            if not nuevos:
                res["omitidos"][r["id"]] = "no hay tags nuevos que agregar"
                continue
            asoc = 0
            for nombre in nuevos:
                k = clave_tag(nombre)
                if k in globales:
                    tag_id = globales[k][0]
                    res["tags_reutilizados"] += 1
                else:
                    res["tags_creados"] += con.execute("INSERT OR IGNORE INTO tags(nombre) VALUES (?)", (nombre,)).rowcount
                    tag_id = con.execute("SELECT id FROM tags WHERE nombre=? COLLATE NOCASE", (nombre,)).fetchone()[0]
                    globales[k] = (tag_id, nombre)
                asoc += con.execute("INSERT OR IGNORE INTO juego_tags(juego_id, tag_id) VALUES (?,?)",
                                    (r["id"], tag_id)).rowcount
            res["asociaciones"] += asoc
            res["juegos_actualizados"] += asoc > 0
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:  # SQLite pudo revertir sola (p. ej. disco lleno)
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()
    return res


CSV_TAGS = ["Código", "Título", "URL consultada", "Tags encontrados", "Tags existentes", "Tags nuevos",
            "Resultado", "Motivo de omisión o error"]


def resumen_tags(total, regs, filas, aplicacion=None):
    ap = aplicacion or {}
    n = lambda f: sum(1 for x in filas if f(x))
    return {
        "Total de juegos registrados": total,
        "Juegos de Ryuugames": len(regs),
        "Con código válido": sum(r["clase"] == "elegible" for r in regs),
        "Excluidos": sum(r["clase"] == "excluido" for r in regs),
        "Publicaciones encontradas": n(lambda x: x["estado"] in ("verificada", "sin_tags")),
        "No encontradas": n(lambda x: x["estado"] == "no_encontrado"),
        "Coincidencias dudosas": n(lambda x: x["estado"] == "dudosa"),
        "Sin tags": n(lambda x: x["estado"] == "sin_tags"),
        "Tags extraídos (total)": sum(len(x["tags_web"]) for x in filas),
        "Tags que ya existían (asociados)": sum(len(x["existentes"]) for x in filas),
        "Tags por agregar (previstos)": sum(len(x["nuevos"]) for x in filas),
        "Tags nuevos creados": ap.get("tags_creados", 0),
        "Asociaciones nuevas": ap.get("asociaciones", 0),
        "Juegos ya actualizados": n(lambda x: x["resultado"] == "Actualizado"),
        "Errores HTTP": n(lambda x: x["estado"] == "error_http"),
        "Errores de parsing": n(lambda x: x["estado"] == "error_parsing"),
        "Errores de SQLite": ap.get("errores_sqlite", 0),
    }


def escribir_informe_tags(db_path, filas, resumen, backup=None):
    """`resumen` es el dict de resumen_tags."""
    lineas = [f"{k}: {v}" for k, v in resumen.items()]
    if backup:
        lineas.append(f"Backup: {backup}")
    j = "; ".join
    return _escribir_informe(
        db_path, "informe_tags", CSV_TAGS,
        ([f["codigo"], f["titulo"], f["url"], j(f["tags_web"]), j(f["existentes"]), j(f["nuevos"]),
          f["resultado"], f["motivo"]] for f in filas), lineas)


def configurar_log(db_path):
    carpeta = carpeta_trabajo(db_path)
    carpeta.mkdir(parents=True, exist_ok=True)
    for h in list(log.handlers):
        log.removeHandler(h)
        h.close()
    h = logging.FileHandler(carpeta / f"ryuugames_{datetime.now():%Y%m%d}.log", encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(h)
    log.setLevel(logging.INFO)
    return h.baseFilename


# ---------------------------------------------------------------- importación individual (ADR-022)
class Duplicado(Exception):
    def __init__(self, por_codigo, por_titulo):
        super().__init__("el juego ya existe" if por_codigo else "posible duplicado por título")
        self.por_codigo, self.por_titulo = por_codigo, por_titulo


_NO_POST = {"category", "tag", "page", "author", "wp-json", "wp-content", "wp-admin"}
# misma regla que write.rs `norm_expr`: minúsculas y sin espacio, tab, LF, CR, VT, FF, «-», «_» ni NBSP
_NORM_CODIGO = "lower(coalesce(codigo,''))"
for _c in (32, 9, 10, 13, 11, 12, 45, 95, 160):
    _NORM_CODIGO = f"replace({_NORM_CODIGO},char({_c}),'')"


def slug_de_url(url):
    try:
        if "\\" in (url or ""):  # los navegadores lo tratan como «/»: otro host del que se validó
            raise ValueError
        u = urllib.parse.urlparse((url or "").strip())
        host = u.hostname or ""
        _ = u.port  # valida el puerto
    except ValueError:
        raise ValueError("la URL no es válida") from None
    if u.scheme not in ("http", "https") or not (host == "ryuugames.com" or host.endswith(".ryuugames.com")):
        raise ValueError("la URL debe ser http(s) de ryuugames.com")
    if "%" in u.path:  # igual que la app: un slug real nunca lo lleva
        raise ValueError("la URL no es válida")
    partes = [p.lower() for p in u.path.split("/") if p]
    if not partes or partes[0] in _NO_POST or not re.fullmatch(r"[a-z0-9-]+", partes[-1]):
        raise ValueError("la URL no es la de una publicación de Ryuugames")
    return partes[-1]


def url_post(slug):
    q = urllib.parse.urlencode({
        "slug": slug, "_embed": "wp:featuredmedia",
        "_fields": "id,link,slug,title,content,featured_media,_links,_embedded"})
    return f"{BASE}/wp-json/wp/v2/posts?{q}"


def identificar_juego(post):
    """(identificador, fuente): RJ del slug/título; solo si no hay, el id de Steam enlazado."""
    # el contenido no cuenta para el RJ: es «dudosa» según las reglas del módulo
    textos = [post.get("slug") or "", html.unescape((post.get("title") or {}).get("rendered", ""))]
    codigos = {m.upper() for t in textos
               for m in re.findall(r"(?<![a-z0-9])(rj(?:\d{8}|\d{6}))(?![a-z0-9])", t, re.I)}
    if len(codigos) > 1:
        raise ValueError(f"varios códigos RJ ({', '.join(sorted(codigos))}): revisa la publicación")
    if codigos:
        return codigos.pop(), "RJ"
    contenido = (post.get("content") or {}).get("rendered", "")
    # solo enlaces a la tienda: las imágenes de steamstatic también llevan /apps/<id>/
    steam = set(re.findall(r"https?://store\.steampowered\.com/app/(\d{1,10})(?!\d)", contenido))
    if len(steam) > 1:
        raise ValueError(f"varios enlaces de Steam ({', '.join(sorted(steam))}): revisa la publicación")
    if steam:
        return steam.pop(), "Steam"
    extra = (" (el contenido menciona códigos, pero no se usan)"
             if re.search(r"rj\d{6}", contenido, re.I) else "")
    raise ValueError("no fue posible identificar el código del juego" + extra)


def codigo_ry(id_juego):
    return "RY-" + id_juego


def _norm_titulo(t):
    return re.sub(r"\W", "", limpiar_titulo(t).lower())


def buscar_duplicados(con, id_juego, titulo):
    """(por_codigo, por_titulo) como listas de dicts. No lee `imagen`."""
    campos = ("id", "titulo", "codigo", "estado")
    fila = lambda r: dict(zip(campos, r))
    rj = id_juego.lower()
    por_codigo = [fila(r) for r in con.execute(
        f"SELECT id, titulo, codigo, estado FROM juegos WHERE {_NORM_CODIGO} IN (?, ?)", ("ry" + rj, rj))]
    ids = {r["id"] for r in por_codigo}
    nt = _norm_titulo(titulo)
    # shortcut: solo coincidencia exacta normalizada; títulos de menos de 4 caracteres (genéricos) se ignoran
    por_titulo = [fila(r) for r in con.execute("SELECT id, titulo, codigo, estado FROM juegos")
                  if len(nt) >= 4 and r[0] not in ids and _norm_titulo(r[1] or "") == nt]
    return por_codigo, por_titulo


def analizar_url(db_path, url, cliente):
    """Descarga y valida la publicación; no escribe nada (ni en disco ni en la DB)."""
    slug = slug_de_url(url)
    posts = json.loads(cliente.get(url_post(slug), max_bytes=8 * 1024 * 1024))
    if not isinstance(posts, list) or not posts:
        raise ValueError("publicación inexistente")
    post = posts[0]
    if not isinstance(post, dict) or post.get("slug") != slug:
        raise ValueError("la API devolvió otra publicación")
    titulo = limpiar_titulo((post.get("title") or {}).get("rendered", ""))
    if not titulo:
        raise ValueError("la publicación no tiene un título utilizable")
    descripcion = extraer_descripcion((post.get("content") or {}).get("rendered", ""))
    if not descripcion:
        raise ValueError("sin bloque DESCRIPTION")
    id_juego, fuente = identificar_juego(post)
    con = conectar_ro(db_path)
    try:
        por_codigo, por_titulo = buscar_duplicados(con, id_juego, titulo)
    finally:
        con.close()
    r = {"url": url, "slug": slug, "titulo": titulo, "descripcion": descripcion,
         "id_juego": id_juego, "fuente": fuente, "codigo": codigo_ry(id_juego), "imagen_url": "", "imagen_webp": None, "aviso_imagen": "",
         "por_codigo": por_codigo, "por_titulo": por_titulo}
    if por_codigo:
        return r
    r["imagen_url"] = url_imagen(post)
    if not r["imagen_url"]:
        r["aviso_imagen"] = "la publicación no tiene portada; se agregará sin imagen"
        return r
    try:
        r["imagen_webp"] = a_webp(cliente.get(r["imagen_url"]))
    except ErrorHttp as e:
        raise ValueError(f"imagen: {e}") from e
    except (Bloqueado, Cancelado):
        raise
    except Exception as e:
        raise ValueError(f"imagen: no es una imagen válida ({e})") from e
    return r


def agregar_juego(db_path, datos, confirmar_titulo=False, backup=False):
    """Inserta un juego nuevo y devuelve su id. Solo un INSERT: el resto de columnas usa el DEFAULT."""
    if not (datos.get("titulo") and datos.get("descripcion")
            and re.fullmatch(r"RY-(RJ\d{6}|RJ\d{8}|\d{1,10})", str(datos.get("codigo", ""))) and not datos.get("por_codigo")):
        raise ValueError("datos incompletos o duplicado por código")
    con = sqlite3.connect(db_path, isolation_level=None, timeout=5)
    try:
        con.execute("BEGIN IMMEDIATE")
    except BaseException:
        con.close()
        raise
    try:
        if backup:
            log.info("backup previo a la alta: %s", crear_backup(db_path))
        # se vuelve a comprobar bajo bloqueo: la app pudo agregarlo desde el análisis
        por_codigo, por_titulo = buscar_duplicados(con, datos["codigo"][3:], datos["titulo"])
        if por_codigo or (por_titulo and not confirmar_titulo):
            raise Duplicado(por_codigo, por_titulo)
        id_ = con.execute(
            "INSERT INTO juegos (titulo, descripcion, imagen, codigo, pagina, tipo) VALUES (?,?,?,?, 'ryuugames', 'RPG')",
            (datos["titulo"], datos["descripcion"], datos.get("imagen_webp"), datos["codigo"])).lastrowid
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:  # SQLite pudo revertir sola (p. ej. disco lleno)
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()
    log.info("importado id %s %s (%s)", id_, datos["codigo"], datos["titulo"])
    return id_

"""Pruebas sin red: DB sintética, respuestas JSON de ejemplo y un opener falso.

Ejecutar:  py -3.14 -m unittest discover -s tools/ryuugames -v
"""
import hashlib
import io
import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
from pathlib import Path

import ryuugames as rg
from PIL import Image

ESQUEMA = """
CREATE TABLE juegos (id INTEGER PRIMARY KEY AUTOINCREMENT, titulo TEXT NOT NULL, descripcion TEXT DEFAULT '',
  estado TEXT DEFAULT 'Sin empezar', idioma TEXT DEFAULT 'Español', imagen BLOB, ruta TEXT DEFAULT '',
  codigo TEXT DEFAULT '', pagina TEXT DEFAULT '', tipo TEXT DEFAULT 'Otro', puntuacion REAL DEFAULT 0);
CREATE TABLE tags (id INTEGER PRIMARY KEY AUTOINCREMENT, nombre TEXT NOT NULL COLLATE NOCASE UNIQUE);
CREATE TABLE juego_tags (juego_id INTEGER NOT NULL, tag_id INTEGER NOT NULL, PRIMARY KEY (juego_id, tag_id));
"""
# id, titulo, descripcion, codigo, imagen
FILAS = [
    (1, "RY 1001", None, "RY-RJ01000001", None),        # verificada, título provisional
    (2, "Mi título bueno", "  \t\n", "RY-RA25000002", None),  # verificada, título significativo
    (3, "RY 1003", "", "RY-RJ01000003", None),          # no encontrado
    (4, "RY 1004", "", "RY-RJ01000004", None),          # dudosa (solo en contenido)
    (5, "RY 1005", "", "RY-12345678", None),            # excluido
    (6, "RY 1006", "", "RY-ABC123456", None),           # excluido
    (7, "RY 1007", "", "", None),                       # inválido
    (8, "Con descripción", "ya tiene", "RY-RJ01000008", None),  # no candidato
    (9, "RY 1009", "", "rj01000009", b"IMAGEN-EXISTENTE"),  # sin RY-, con imagen
]


def png(color=(200, 30, 30)):
    buf = io.BytesIO()
    Image.new("RGB", (640, 480), color).save(buf, "PNG")
    return buf.getvalue()


def post(id_, slug, titulo, descripcion, img=None, codigo_contenido=""):
    contenido = (f'<p>Original Title : algo {codigo_contenido}</p>'
                 f'<h4 class="ryuuline">DESCRIPTION</h4>'
                 f'<p>{descripcion}</p><p><img src="https://img.example/shot.jpg"></p>'
                 f'<h4 class="ryuuline">LINK DOWNLOAD ( 1 MB )</h4><script>var x=1;</script>')
    p = {"id": id_, "link": f"https://www.ryuugames.com/{slug}/", "slug": slug,
         "title": {"rendered": titulo}, "content": {"rendered": contenido}, "featured_media": 9}
    if img:
        p["_embedded"] = {"wp:featuredmedia": [{"source_url": img}]}
    return p


RESPUESTAS = {
    "RJ01000001": [post(1, "juego-uno-rj01000001", "[ENG] Juego Uno (V1.2) (V26.08.15) (RJ01000001)",
                        "Primera &#8216;historia&#8217;.<br />Segunda línea.", img="https://img.example/uno.jpg")],
    "RA25000002": [post(2, "eng-dos-ra25000002", "[ENG] Juego Dos Uncensored (072Project) (RA25000002)",
                        "Texto dos.", img="https://img.example/dos.png")],
    "RJ01000003": [],
    "RJ01000004": [post(4, "otra-cosa-rj09999999", "Otra cosa (RJ09999999)", "x", codigo_contenido="RJ01000004")],
    "rj01000009": [post(9, "nueve-rj01000009", "Nueve (RJ01000009)", "Desc nueve.", img="https://img.example/nueve.jpg")],
}


class Opener:
    """Sustituye a urllib.request.urlopen y registra cada URL pedida."""

    def __init__(self, respuestas=RESPUESTAS, imagenes=None, errores=None):
        self.respuestas, self.urls = respuestas, []
        self.imagenes = imagenes if imagenes is not None else {
            "https://img.example/uno.jpg": png(), "https://img.example/dos.png": png((0, 0, 255)),
            "https://img.example/nueve.jpg": png()}
        self.errores = errores or {}

    def __call__(self, req, timeout=None):
        url = req.full_url
        self.urls.append(url)
        e = self.errores.get(url)
        if isinstance(e, list):  # errores de una sola vez, luego responde normal
            e = e.pop(0) if e else None
        if e:
            raise e
        if url in self.imagenes:
            return io.BytesIO(self.imagenes[url])
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        return io.BytesIO(json.dumps(self.respuestas.get(q["search"][0], [])).encode())


def cliente(opener, **kw):
    return rg.Cliente(intervalo=0, abrir=opener, **kw)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "prueba.db"
        con = sqlite3.connect(self.db)
        con.executescript(ESQUEMA)
        con.executemany("INSERT INTO juegos (id, titulo, descripcion, codigo, imagen, estado, idioma, ruta, pagina, tipo, puntuacion)"
                        " VALUES (?,?,?,?,?,'Jugando','Inglés','C:/j','ryuugames','RPG',4.5)", FILAS)
        con.execute("INSERT INTO tags (nombre) VALUES ('t')")
        con.execute("INSERT INTO juego_tags VALUES (1, 1)")
        con.commit()
        con.close()

    def tearDown(self):
        self.tmp.cleanup()

    def filas(self):
        con = sqlite3.connect(self.db)
        try:
            return {r[0]: r for r in con.execute("SELECT * FROM juegos ORDER BY id")}
        finally:
            con.close()

    def sha(self):
        return hashlib.sha256(self.db.read_bytes()).hexdigest()


class Codigos(unittest.TestCase):
    def test_prefijo_y_regla_r(self):
        casos = {"RY-RJ01234567": ("RJ01234567", "elegible"), "RY-R12345678": ("R12345678", "elegible"),
                 "RY-12345678": ("12345678", "excluido"), "RY-ABC123456": ("ABC123456", "excluido"),
                 "RJ01234567": ("RJ01234567", "elegible"), "ry-rj1704529": ("rj1704529", "elegible"),
                 "RY-RA25078923": ("RA25078923", "elegible")}
        for cod, esperado in casos.items():
            self.assertEqual(rg.clasificar_codigo(cod), esperado, cod)

    def test_invalidos(self):
        for cod in (None, "", "   ", "RY-", "RY- ", "RJ 123", "RJ/1", "RY-RJ1;DROP"):
            self.assertEqual(rg.clasificar_codigo(cod)[1], "invalido", cod)

    def test_titulo_provisional(self):
        self.assertTrue(rg.es_titulo_provisional("RY 42996", "RY-D", "D"))
        self.assertTrue(rg.es_titulo_provisional("", "RY-RJ1", "RJ1"))
        self.assertTrue(rg.es_titulo_provisional("RJ01", "RY-RJ01", "RJ01"))
        self.assertFalse(rg.es_titulo_provisional("Tropical Junction", "RY-RJ1", "RJ1"))


class Extraccion(unittest.TestCase):
    def test_limpiar_titulo(self):
        self.assertEqual(rg.limpiar_titulo("[ENG] Tropical Junction (V2.2) (V26.08.15) (RJ01389169)"), "Tropical Junction")
        self.assertEqual(rg.limpiar_titulo("[ENG] Elena&#8217;s Lewd Service Uncensored (072Project) (RA25101529)"),
                         "Elena’s Lewd Service Uncensored (072Project)")
        self.assertEqual(rg.limpiar_titulo("JD to Goblin Yashiki (RJ395613)"), "JD to Goblin Yashiki")
        self.assertEqual(rg.limpiar_titulo("Juego (Ver1.02b) (RJ0123, RJ0456)"), "Juego")
        self.assertEqual(rg.limpiar_titulo("[ENG] (V1.0)"), "")  # solo etiquetas: no se propone título

    def test_descripcion(self):
        h = RESPUESTAS["RJ01000001"][0]["content"]["rendered"]
        self.assertEqual(rg.extraer_descripcion(h), "Primera ‘historia’. Segunda línea.")
        self.assertEqual(rg.extraer_descripcion("<p>sin bloque</p>"), "")
        anidada = '<h4>DESCRIPTION</h4><div><div class="vndetails"><p>Uno.</p><p>Dos.</p></div></div><h4>X</h4>'
        self.assertEqual(rg.extraer_descripcion(anidada), "Uno. Dos.")
        img_inicial = '<h4>DESCRIPTION</h4><p><img src="https://x/a.jpg"></p><p>Uno.</p><p><img src="https://x/b.jpg"></p><p>pie</p>'
        self.assertEqual(rg.extraer_descripcion(img_inicial), "Uno.")
        span = '<h4>DESCRIPTION</h4><p>Uno.</p><p><span style="x">LINK DOWNLOAD ( 397 MB )</span></p>'
        self.assertEqual(rg.extraer_descripcion(span), "Uno.")

    def test_limite_400(self):
        largo = "<h4>DESCRIPTION</h4><p>" + "palabra " * 100 + "</p>"
        d = rg.extraer_descripcion(largo)
        self.assertLessEqual(len(d), 400)
        self.assertTrue(d.endswith("palabra"))
        self.assertEqual(rg.recortar("a" * 450), "a" * 400)

    def test_imagen(self):
        self.assertEqual(rg.url_imagen(RESPUESTAS["RJ01000001"][0]), "https://img.example/uno.jpg")
        sin_embed = {"content": {"rendered": '<img src="https://x/no.jpg"><img class="alignnone wp-image-5" src="https://x/si.jpg">'}}
        self.assertEqual(rg.url_imagen(sin_embed), "https://x/si.jpg")
        self.assertEqual(rg.url_imagen({"content": {"rendered": '<img src="https://x/no.jpg">'}}), "")
        self.assertEqual(rg.url_imagen({"content": {"rendered": "<img class='wp-image-5' src='https://x/s.jpg'>"}}), "https://x/s.jpg")
        self.assertEqual(rg.url_imagen({"_embedded": {"wp:featuredmedia": [{"source_url": "http://x/inseguro.jpg"}]}}), "")

    def test_validacion(self):
        self.assertEqual(rg.validar("RJ1", [])[0], "no_encontrado")
        self.assertEqual(rg.validar("RJ01000001", RESPUESTAS["RJ01000001"])[0], "verificada")
        self.assertEqual(rg.validar("RJ01000004", RESPUESTAS["RJ01000004"])[0], "dudosa")
        # prefijo de otro código no cuenta: RJ0100000 ≠ RJ01000001
        self.assertEqual(rg.validar("RJ0100000", RESPUESTAS["RJ01000001"])[0], "no_encontrado")
        dos = RESPUESTAS["RJ01000001"] * 2
        self.assertEqual(rg.validar("RJ01000001", dos)[0], "dudosa")
        jp = post(7, "juego-uno-jp-rj01000001", "Juego Uno JP (RJ01000001)", "x")
        v, p, motivo = rg.validar("RJ01000001", [jp] + RESPUESTAS["RJ01000001"])
        self.assertEqual((v, p["id"]), ("verificada", 1))
        self.assertIn("[ENG]", motivo)
        # código como parte de una palabra: «PR» no coincide con «prepare»
        brat = [post(8, "you-little-brat-prepare-yourself-rj01", "You little brat, prepare yourself! (RJ01)", "x")]
        self.assertEqual(rg.validar("PR", brat)[0], "no_encontrado")
        self.assertEqual(rg.validar("RJ0", [post(9, "a-rj0b", "A (RJ0B)", "x")])[0], "no_encontrado")
        # código sin dígitos nunca se verifica
        self.assertEqual(rg.validar("CSAR", [post(10, "csar", "CSAR", "x")])[0], "dudosa")
        self.assertEqual(rg.validar("R1", [post(11, "mecha-r1-ver2", "Mecha R1 Ver2", "x")])[0], "dudosa")

    def test_webp(self):
        w = rg.a_webp(png())
        self.assertEqual(w[:4], b"RIFF")
        self.assertLessEqual(max(Image.open(io.BytesIO(w)).size), 300)
        with self.assertRaises(Exception):
            rg.a_webp(b"<html>no es imagen</html>")


class Cliente_(unittest.TestCase):
    def test_reintentos_limitados(self):
        url = "https://h/x"
        err = urllib.error.HTTPError(url, 500, "x", {}, None)
        op = Opener(errores={url: err})
        with self.assertRaises(rg.ErrorHttp):
            cliente(op, reintentos=2).get(url)
        self.assertEqual(len(op.urls), 3)

    def test_respuesta_cortada_se_reintenta(self):
        import http.client
        url = "https://h/x"
        op = Opener(imagenes={url: b"ok"}, errores={url: [http.client.IncompleteRead(b"")]})
        self.assertEqual(cliente(op).get(url), b"ok")

    def test_429_detiene(self):
        url = "https://h/x"
        op = Opener(errores={url: urllib.error.HTTPError(url, 429, "x", {}, None)})
        with self.assertRaises(rg.Bloqueado):
            cliente(op).get(url)
        self.assertEqual(len(op.urls), 1)

    def test_desafio_cloudflare(self):
        url = "https://h/x"
        op = Opener(imagenes={url: b"<!DOCTYPE html><html><title>Just a moment...</title>"})
        with self.assertRaises(rg.Bloqueado):
            cliente(op).get(url)

    def test_conexion_interrumpida_se_recupera(self):
        url = "https://h/x"
        op = Opener(imagenes={url: b"ok"}, errores={url: [urllib.error.URLError("reset")]})
        self.assertEqual(cliente(op).get(url), b"ok")

    def test_cancelacion(self):
        ev = threading.Event()
        ev.set()
        with self.assertRaises(rg.Cancelado):
            rg.Cliente(intervalo=5, cancel=ev, abrir=Opener()).get("https://h/x")


class Flujo(Base):
    def test_candidatos(self):
        total, regs = rg.leer_candidatos(self.db)
        self.assertEqual(total, 9)
        por = {r["id"]: r["clase"] for r in regs}
        self.assertEqual(por, {1: "elegible", 2: "elegible", 3: "elegible", 4: "elegible", 5: "excluido",
                               6: "excluido", 7: "invalido", 9: "elegible"})

    def test_dry_run_no_modifica_y_excluidos_sin_http(self):
        antes = self.sha()
        op = Opener()
        sesion, parada = rg.buscar(self.db, cliente(op))
        self.assertIsNone(parada)
        self.assertEqual(self.sha(), antes)
        buscados = [urllib.parse.parse_qs(urllib.parse.urlparse(u).query)["search"][0] for u in op.urls if "wp-json" in u]
        self.assertEqual(sorted(buscados), sorted(["RJ01000001", "RA25000002", "RJ01000003", "RJ01000004", "rj01000009"]))
        self.assertNotIn("https://img.example/nueve.jpg", op.urls)  # ya tiene imagen: no se descarga
        self.assertEqual(sesion["1"]["validacion"], "verificada")
        self.assertEqual(sesion["1"]["titulo_encontrado"], "Juego Uno")
        self.assertTrue(Path(sesion["1"]["imagen_archivo"]).exists())
        self.assertEqual(sesion["3"]["validacion"], "no_encontrado")
        self.assertEqual(sesion["4"]["validacion"], "dudosa")
        self.assertFalse(rg.seleccionable(sesion["3"]) or rg.seleccionable(sesion["4"]))

    def test_reanudacion_y_cache(self):
        rg.buscar(self.db, cliente(Opener()))
        op = Opener()
        rg.buscar(self.db, cliente(op))
        self.assertEqual(op.urls, [])  # todo resuelto: ninguna solicitud
        op = Opener()
        rg.buscar(self.db, cliente(op), reintentar=True)
        self.assertEqual(len(op.urls), 2)  # solo no encontrado + dudosa

    def test_error_http_se_reintenta_en_la_siguiente_ejecucion(self):
        url = rg.url_busqueda("RJ01000003")
        op = Opener(errores={url: urllib.error.HTTPError(url, 404, "x", {}, None)})
        sesion, _ = rg.buscar(self.db, cliente(op))
        self.assertEqual(sesion["3"]["estado_busqueda"], "error_http")
        op = Opener()
        rg.buscar(self.db, cliente(op))
        self.assertEqual(len(op.urls), 1)

    def test_bloqueo_detiene_sin_perder_progreso(self):
        url = rg.url_busqueda("RA25000002")
        op = Opener(errores={url: urllib.error.HTTPError(url, 403, "x", {}, None)})
        sesion, parada = rg.buscar(self.db, cliente(op))
        self.assertIn("bloqueó", parada)
        self.assertIn("1", rg.cargar_sesion(self.db))
        self.assertNotIn("2", sesion)

    def test_aplicar(self):
        antes = self.filas()
        sesion, _ = rg.buscar(self.db, cliente(Opener()))
        res = rg.aplicar(self.db, sesion, [1, 2, 3, 4, 9])
        self.assertEqual(sorted(res["actualizados"]), [1, 2, 9])
        self.assertTrue(Path(res["backup"]).exists())
        bk = sqlite3.connect(res["backup"])
        self.assertEqual(bk.execute("SELECT descripcion FROM juegos WHERE id=1").fetchone()[0], None)
        bk.close()
        despues = self.filas()
        # 1: título provisional reemplazado, descripción e imagen nuevas
        self.assertEqual(despues[1][1], "Juego Uno")
        self.assertEqual(despues[1][2], "Primera ‘historia’. Segunda línea.")
        self.assertEqual(despues[1][5][:4], b"RIFF")
        # 2: título significativo conservado
        self.assertEqual(despues[2][1], "Mi título bueno")
        self.assertEqual(despues[2][2], "Texto dos.")
        # 9: imagen existente intacta
        self.assertEqual(despues[9][5], b"IMAGEN-EXISTENTE")
        # no encontrados, dudosos, excluidos y con descripción: idénticos
        for i in (3, 4, 5, 6, 7, 8):
            self.assertEqual(despues[i], antes[i], i)
        # otros campos intactos
        for i in (1, 2, 9):
            self.assertEqual(despues[i][3:5] + despues[i][6:], antes[i][3:5] + antes[i][6:], i)
        con = sqlite3.connect(self.db)
        self.assertEqual(con.execute("SELECT * FROM juego_tags").fetchall(), [(1, 1)])
        con.close()
        self.assertTrue(rg.cargar_sesion(self.db)["1"]["aplicado"])

    def test_reemplazar_titulo_autorizado(self):
        sesion, _ = rg.buscar(self.db, cliente(Opener()))
        rg.aplicar(self.db, sesion, [2], reemplazar_titulo=[2])
        self.assertEqual(self.filas()[2][1], "Juego Dos Uncensored (072Project)")

    def test_titulo_autorizado_pero_editado_entretanto_se_conserva(self):
        sesion, _ = rg.buscar(self.db, cliente(Opener()))
        con = sqlite3.connect(self.db)
        con.execute("UPDATE juegos SET titulo='Editado a mano' WHERE id=2")
        con.commit()
        con.close()
        rg.aplicar(self.db, sesion, [2], reemplazar_titulo=[2])
        self.assertEqual(self.filas()[2][1:3], ("Editado a mano", "Texto dos."))

    def test_db_bloqueada_no_cambia_nada_y_muestra_el_error_real(self):
        sesion, _ = rg.buscar(self.db, cliente(Opener()))
        antes = self.filas()
        otro = sqlite3.connect(self.db, isolation_level=None)
        otro.execute("BEGIN EXCLUSIVE")
        try:
            with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                rg.aplicar(self.db, sesion, [1])
        finally:
            otro.execute("ROLLBACK")
            otro.close()
        self.assertEqual(self.filas(), antes)

    def test_no_sobrescribe_descripcion_escrita_entretanto(self):
        sesion, _ = rg.buscar(self.db, cliente(Opener()))
        con = sqlite3.connect(self.db)
        con.execute("UPDATE juegos SET descripcion='manual' WHERE id=1")
        con.commit()
        con.close()
        res = rg.aplicar(self.db, sesion, [1])
        self.assertEqual(res["actualizados"], [])
        self.assertIn(1, res["omitidos"])
        self.assertEqual(self.filas()[1][1:3], ("RY 1001", "manual"))

    def test_imagen_invalida_no_cambia_imagen(self):
        op = Opener(imagenes={"https://img.example/uno.jpg": b"basura", "https://img.example/dos.png": png()})
        sesion, _ = rg.buscar(self.db, cliente(op))
        self.assertIn("imagen inválida", sesion["1"]["extraccion"])
        self.assertTrue(rg.seleccionable(sesion["1"]))  # la descripción sí es aplicable
        rg.aplicar(self.db, sesion, [1])
        self.assertIsNone(self.filas()[1][5])

    def test_informes(self):
        total, regs = rg.leer_candidatos(self.db)
        sesion, _ = rg.buscar(self.db, cliente(Opener()))
        csv_path, txt_path = rg.escribir_informes(self.db, total, regs, sesion)
        lineas = csv_path.read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(len(lineas), 1 + len(regs))
        self.assertTrue(lineas[0].startswith("Código original,Código utilizado"))
        r = rg.resumen(total, regs, sesion)
        self.assertEqual((r["Registros elegibles"], r["Excluidos por no contener R"], r["Código inválido"]), (5, 2, 1))
        self.assertEqual((r["Coincidencias verificadas"], r["Coincidencias dudosas"], r["No encontrados"]), (3, 1, 1))
        self.assertIn("Total de registros: 9", txt_path.read_text(encoding="utf-8"))


class OpenerSlug(Opener):
    """Responde a ?slug=…; el resto (imágenes) como el Opener base."""

    def __init__(self, posts, **kw):
        super().__init__(**kw)
        self.posts = posts

    def __call__(self, req, timeout=None):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
        if "slug" in q:
            self.urls.append(req.full_url)
            return io.BytesIO(json.dumps(self.posts.get(q["slug"][0], [])).encode())
        return super().__call__(req, timeout)


NUEVO = post(50, "juego-nuevo-rj01000050", "[ENG] Juego Nuevo (V1.0) (RJ01000050)", "Una historia.",
             img="https://img.example/nuevo.jpg")
URL_NUEVO = "https://www.ryuugames.com/juego-nuevo-rj01000050/"


def opener_nuevo(**kw):
    kw.setdefault("imagenes", {"https://img.example/nuevo.jpg": png()})
    return OpenerSlug({"juego-nuevo-rj01000050": [NUEVO]}, **kw)


class Importacion(Base):
    def test_slug_de_url(self):
        self.assertEqual(rg.slug_de_url("https://www.ryuugames.com/x-rj01234567/"), "x-rj01234567")
        self.assertEqual(rg.slug_de_url("http://ryuugames.com/x/"), "x")
        for mala in ("https://evilryuugames.com/x/", "https://ryuugames.com.evil.com/x/",
                     "https://ryuugames.com@evil.com/x/", "https://evil.com\@www.ryuugames.com/x/", "https://evil.com@ryuugames.com.evil.com/x/",
                     "ftp://www.ryuugames.com/x/", "https://www.ryuugames.com/", "https://www.ryuugames.com",
                     "https://www.ryuugames.com/category/x/", "https://www.ryuugames.com/x%2Fy/", "https://www.ryuugames.com/%63ategory/x/", "https://www.ryuugames.com/tag/x/", ""):
            with self.assertRaises(ValueError, msg=mala):
                rg.slug_de_url(mala)

    def test_codigo_rj(self):
        self.assertEqual(rg.identificar_juego({"slug": "a-rj01234567", "title": {"rendered": "A"}}), ("RJ01234567", "RJ"))
        self.assertEqual(rg.identificar_juego({"slug": "a", "title": {"rendered": "A (RJ01234567)"}}), ("RJ01234567", "RJ"))
        self.assertEqual(rg.identificar_juego({"slug": "a-rj395613", "title": {"rendered": "A (RJ395613)"}}), ("RJ395613", "RJ"))
        for p in ({"slug": "a-rj01234567", "title": {"rendered": "A (RJ01234568)"}},
                  {"slug": "a", "title": {"rendered": "A"}},
                  {"slug": "a-rj123", "title": {"rendered": "A (RJ123)"}},
                  {"slug": "a", "title": {"rendered": "A"}, "content": {"rendered": "RJ01234567"}}):
            with self.assertRaises(ValueError):
                rg.identificar_juego(p)
        self.assertEqual(rg.codigo_ry("RJ01234567"), "RY-RJ01234567")

    def test_identificar_steam(self):
        def p(contenido, slug="eng-kameko", titulo="[ENG] Kameko (V26.11.30) Uncensored"):
            return {"slug": slug, "title": {"rendered": titulo}, "content": {"rendered": contenido}}
        tienda = '<a href="https://store.steampowered.com/app/4135050/">Steam</a>'
        estatica = '<img src="https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/4135050/x.jpg">'
        self.assertEqual(rg.identificar_juego(p(estatica + tienda + tienda)), ("4135050", "Steam"))
        self.assertEqual(rg.codigo_ry("4135050"), "RY-4135050")
        self.assertEqual(rg.identificar_juego(p(tienda, slug="a-rj01234567")), ("RJ01234567", "RJ"))  # RJ gana
        with self.assertRaisesRegex(ValueError, "varios enlaces de Steam"):
            rg.identificar_juego(p(tienda + "http://store.steampowered.com/app/99/"))
        with self.assertRaisesRegex(ValueError, "identificar"):
            rg.identificar_juego(p(estatica))

    def test_steam_id_largo_y_norm_codigo(self):
        largo = {"slug": "a", "title": {"rendered": "A"}, "content": {"rendered": "https://store.steampowered.com/app/12345678901/"}}
        with self.assertRaises(ValueError):
            rg.identificar_juego(largo)
        con = sqlite3.connect(self.db)
        con.execute("UPDATE juegos SET codigo='RY-RJ01000003	' WHERE id=3")
        con.execute("UPDATE juegos SET codigo='RY-RA25000002 ' WHERE id=2")
        con.commit()
        con.close()
        self.assertEqual([r["id"] for r in self.duplicados("RJ01000003", "x")[0]], [3])
        self.assertEqual([r["id"] for r in self.duplicados("RA25000002", "x")[0]], [2])

    def test_duplicados_steam(self):
        con = sqlite3.connect(self.db)
        con.execute("INSERT INTO juegos (titulo, codigo) VALUES ('S1', 'RY-4135050'), ('S2', '4135050')")
        con.commit()
        con.close()
        self.assertEqual(len(self.duplicados("4135050", "x")[0]), 2)

    def test_agregar_steam(self):
        d = dict(self.nuevo(), codigo="RY-4135050", id_juego="4135050", fuente="Steam")
        id_ = rg.agregar_juego(self.db, d)
        self.assertEqual(self.filas()[id_][7], "RY-4135050")

    def duplicados(self, rj, titulo):
        con = rg.conectar_ro(self.db)
        try:
            return rg.buscar_duplicados(con, rj, titulo)
        finally:
            con.close()

    def test_duplicados(self):
        self.assertEqual([r["id"] for r in self.duplicados("RJ01000001", "x")[0]], [1])  # «RY-RJ01000001»
        self.assertEqual([r["id"] for r in self.duplicados("RJ01000009", "x")[0]], [9])  # «rj01000009» sin RY-
        con = sqlite3.connect(self.db)
        con.execute("UPDATE juegos SET codigo=' ry_RJ 01000003 ' WHERE id=3")
        con.commit()
        con.close()
        self.assertEqual([r["id"] for r in self.duplicados("RJ01000003", "x")[0]], [3])
        self.assertEqual(self.duplicados("RJ01999999", "x"), ([], []))
        por_codigo, por_titulo = self.duplicados("RJ01999999", "[ENG] Mi Título, bueno! (V1.0)")
        self.assertEqual((por_codigo, [r["id"] for r in por_titulo]), ([], [2]))
        con = sqlite3.connect(self.db)
        con.execute("UPDATE juegos SET titulo='abc' WHERE id=2")
        con.commit()
        con.close()
        self.assertEqual(self.duplicados("RJ01999999", "ABC"), ([], []))  # título corto: se ignora

    def test_analizar_duplicado_por_codigo_no_descarga_imagen(self):
        op = OpenerSlug({"j-rj01000001": [post(1, "j-rj01000001", "J (RJ01000001)", "Desc.", img="https://img.example/uno.jpg")]})
        r = rg.analizar_url(self.db, "https://www.ryuugames.com/j-rj01000001/", cliente(op))
        self.assertEqual([x["id"] for x in r["por_codigo"]], [1])
        self.assertEqual(len(op.urls), 1)  # solo la API, ninguna imagen
        self.assertIsNone(r["imagen_webp"])

    def test_analizar_nuevo_y_errores(self):
        antes = self.sha()
        op = opener_nuevo()
        r = rg.analizar_url(self.db, URL_NUEVO, cliente(op))
        self.assertEqual((r["titulo"], r["codigo"], r["descripcion"]), ("Juego Nuevo", "RY-RJ01000050", "Una historia."))
        self.assertEqual(r["imagen_webp"][:4], b"RIFF")
        self.assertEqual(self.sha(), antes)
        with self.assertRaisesRegex(ValueError, "inexistente"):
            rg.analizar_url(self.db, "https://www.ryuugames.com/no-existe/", cliente(opener_nuevo()))
        with self.assertRaisesRegex(ValueError, "imagen"):
            rg.analizar_url(self.db, URL_NUEVO, cliente(opener_nuevo(imagenes={"https://img.example/nuevo.jpg": b"basura"})))
        sin = dict(NUEVO, _embedded=None)
        sin["content"] = {"rendered": NUEVO["content"]["rendered"]}
        r = rg.analizar_url(self.db, URL_NUEVO, cliente(OpenerSlug({"juego-nuevo-rj01000050": [sin]})))
        self.assertIsNone(r["imagen_webp"])
        self.assertIn("sin imagen", r["aviso_imagen"])

    def nuevo(self):
        return rg.analizar_url(self.db, URL_NUEVO, cliente(opener_nuevo()))

    def hash_filas(self):
        con = sqlite3.connect(self.db)
        try:
            return hashlib.sha256(repr(con.execute("SELECT * FROM juegos ORDER BY id").fetchall()).encode()).hexdigest()
        finally:
            con.close()

    def test_agregar(self):
        d = self.nuevo()
        antes, h = self.filas(), self.hash_filas()
        id_ = rg.agregar_juego(self.db, d)
        despues = self.filas()
        self.assertEqual(len(despues), len(antes) + 1)
        _, titulo, desc, estado, idioma, img, ruta, codigo, pagina, tipo, punt = despues[id_]
        self.assertEqual((titulo, desc, estado, idioma, ruta, codigo, pagina, tipo, punt),
                         ("Juego Nuevo", "Una historia.", "Sin empezar", "Español", "", "RY-RJ01000050", "ryuugames", "RPG", 0))
        self.assertEqual(img[:4], b"RIFF")
        self.assertEqual({i: despues[i] for i in antes}, antes)
        self.assertNotEqual(self.hash_filas(), h)

    def test_agregar_con_backup(self):
        id_ = rg.agregar_juego(self.db, self.nuevo(), backup=True)
        self.assertEqual(len(list((self.db.parent / "backups").iterdir())), 1)
        self.assertIn(id_, self.filas())

    def test_duplicado_entre_analisis_y_agregar(self):
        d = self.nuevo()
        con = sqlite3.connect(self.db)
        con.execute("INSERT INTO juegos (titulo, codigo) VALUES ('Otro', 'ry-rj01000050')")
        con.commit()
        con.close()
        antes = self.filas()
        with self.assertRaises(rg.Duplicado) as cm:
            rg.agregar_juego(self.db, d)
        self.assertEqual(len(cm.exception.por_codigo), 1)
        self.assertEqual(self.filas(), antes)

    def test_duplicado_por_titulo_requiere_confirmar(self):
        con = sqlite3.connect(self.db)
        con.execute("UPDATE juegos SET titulo='Juego nuevo' WHERE id=2")
        con.commit()
        con.close()
        d = self.nuevo()
        self.assertEqual([r["id"] for r in d["por_titulo"]], [2])
        n = len(self.filas())
        with self.assertRaises(rg.Duplicado):
            rg.agregar_juego(self.db, d)
        self.assertEqual(len(self.filas()), n)
        rg.agregar_juego(self.db, d, confirmar_titulo=True)
        self.assertEqual(len(self.filas()), n + 1)

    def test_error_sql_revierte(self):
        d = self.nuevo()
        con = sqlite3.connect(self.db)
        con.execute("CREATE TRIGGER t BEFORE INSERT ON juegos BEGIN SELECT RAISE(ABORT, 'x'); END")
        con.commit()
        con.close()
        antes = self.filas()
        with self.assertRaises(sqlite3.Error):
            rg.agregar_juego(self.db, d)
        self.assertEqual(self.filas(), antes)

    def test_guardas(self):
        d = self.nuevo()
        for malo in (dict(d, codigo="RJ01000050"), dict(d, descripcion=""), dict(d, por_codigo=[{"id": 1}])):
            with self.assertRaises(ValueError):
                rg.agregar_juego(self.db, malo)


def resp(codigo, tags, cats=("Categoría",)):
    p = post(1, f"x-{codigo.lower()}", f"X ({codigo})", "d")
    p["tags"] = list(range(len(tags)))
    p["_embedded"] = {"wp:term": [[{"taxonomy": "category", "name": c} for c in cats],
                                  [{"taxonomy": "post_tag", "name": t} for t in tags]]}
    return [p]


class SincronizarTags(Base):
    def conteos(self):
        con = sqlite3.connect(self.db)
        try:
            return (con.execute("SELECT count(*) FROM tags").fetchone()[0],
                    con.execute("SELECT count(*) FROM juego_tags").fetchone()[0])
        finally:
            con.close()

    def tags_de(self, juego):
        con = sqlite3.connect(self.db)
        try:
            return sorted(n for (n,) in con.execute(
                "SELECT t.nombre FROM juego_tags jt JOIN tags t ON t.id=jt.tag_id WHERE juego_id=?", (juego,)))
        finally:
            con.close()

    def sql(self, q, *a):
        con = sqlite3.connect(self.db)
        con.execute(q, a)
        con.commit()
        con.close()

    def analizar(self, respuestas, **kw):
        op = Opener(respuestas)
        sesion, parada = rg.analizar_tags(self.db, cliente(op), **kw)
        self.assertIsNone(parada)
        return sesion, op

    def test_extraer_tags(self):
        p = resp("RJ1", ["Big &amp; Bold", "  Fan\u00a0 tasy ", "fan tasy", "x" * 101, "", "Action", "action", "a\0b"])[0]
        self.assertEqual(rg.extraer_tags(p), ["Big & Bold", "Fan tasy", "Action"])
        self.assertEqual(rg.extraer_tags({"tags": [], "_embedded": {}}), [])
        for malo in ({"tags": [3]}, {"tags": [3], "_embedded": {"wp:term": [[{"taxonomy": "category", "name": "C"}]]}}):
            with self.assertRaises(ValueError):
                rg.extraer_tags(malo)
        self.assertEqual(rg.clave_tag(" ÉLite  Ñ "), "Élite Ñ")

    def test_estados_sin_cambios(self):
        antes = self.sha()
        sesion, op = self.analizar({"RJ01000001": [], "RA25000002": resp("RA25000002", []),
                                    "RJ01000004": RESPUESTAS["RJ01000004"]})
        self.assertEqual(self.sha(), antes)  # dry run
        self.assertEqual(len(op.urls), 6)    # 5, 6 y 7 (excluidos/inválido): sin solicitudes
        self.assertEqual({r["estado"] for r in sesion.values()}, {"no_encontrado", "sin_tags", "dudosa"})
        self.assertEqual(sesion["2"]["estado"], "sin_tags")
        self.assertEqual(sesion["4"]["estado"], "dudosa")
        res = rg.aplicar_tags(self.db, sesion, [1, 2, 3, 4])
        self.assertEqual((res["asociaciones"], res["backup"]), (0, None))
        self.assertEqual(self.sha(), antes)
        _, regs, locales, glob = rg.leer_juegos_tags(self.db)
        resultados = {f["id"]: f["resultado"] for f in rg.filas_tags(regs, sesion, locales, glob)}
        self.assertEqual((resultados[1], resultados[2], resultados[4], resultados[5], resultados[7]),
                         ("No encontrado", "Sin tags encontrados", "Coincidencia dudosa", "Excluido", "Excluido"))

    def test_aplicar_reutiliza_preserva_idempotente(self):
        self.sql("INSERT INTO tags (nombre) VALUES ('action')")       # global, id 2, sin asociar
        self.sql("INSERT INTO tags (nombre) VALUES (' Manual ')")     # id 3
        self.sql("INSERT INTO juego_tags VALUES (1, 3)")
        antes_juegos = self.filas()
        sesion, _ = self.analizar({"RJ01000001": resp("RJ01000001", ["Action", "manual", "Magia", "Fantasía"])})
        _, regs, locales, glob = rg.leer_juegos_tags(self.db)
        fila = next(f for f in rg.filas_tags(regs, sesion, locales, glob) if f["id"] == 1)
        self.assertEqual((fila["existentes"], fila["nuevos"], fila["seleccionable"], fila["resultado"]),
                         (["manual"], ["action", "Magia", "Fantasía"], True, "Agregar 3 tags"))
        res = rg.aplicar_tags(self.db, sesion, [1])
        self.assertEqual((res["tags_creados"], res["tags_reutilizados"], res["asociaciones"], res["juegos_actualizados"]),
                         (2, 1, 3, 1))
        self.assertTrue(Path(res["backup"]).exists())
        self.assertEqual(self.conteos(), (5, 5))
        self.assertEqual(self.tags_de(1), sorted(["t", " Manual ", "action", "Magia", "Fantasía"]))  # nada eliminado
        self.assertEqual(self.filas(), antes_juegos)  # juegos intacto
        res2 = rg.aplicar_tags(self.db, sesion, [1])
        self.assertEqual((res2["asociaciones"], res2["tags_creados"], res2["juegos_actualizados"]), (0, 0, 0))
        self.assertEqual(self.conteos(), (5, 5))
        _, regs, locales, glob = rg.leer_juegos_tags(self.db)
        self.assertEqual(next(f for f in rg.filas_tags(regs, sesion, locales, glob) if f["id"] == 1)["resultado"], "Actualizado")

    def test_asociacion_faltante_de_tag_existente(self):
        self.sql("INSERT INTO tags (nombre) VALUES ('Action')")
        sesion, _ = self.analizar({"RA25000002": resp("RA25000002", [" action "])})
        res = rg.aplicar_tags(self.db, sesion, [2])
        self.assertEqual((res["tags_creados"], res["asociaciones"]), (0, 1))
        self.assertEqual(self.tags_de(2), ["Action"])

    def test_rollback(self):
        sesion, _ = self.analizar({"RJ01000001": resp("RJ01000001", ["A"]), "RA25000002": resp("RA25000002", ["B"])})
        self.sql("CREATE TRIGGER falla BEFORE INSERT ON juego_tags WHEN NEW.juego_id=2 "
                 "BEGIN SELECT RAISE(ABORT, 'forzado'); END")
        antes = self.conteos()
        with self.assertRaises(sqlite3.DatabaseError):
            rg.aplicar_tags(self.db, sesion, [1, 2])
        self.assertEqual(self.conteos(), antes)

    def test_cancelacion(self):
        cancel = threading.Event()
        op = Opener({})
        def abrir(req, timeout=None):
            cancel.set()
            return op(req, timeout)
        sesion, parada = rg.analizar_tags(self.db, rg.Cliente(intervalo=0, abrir=abrir, cancel=cancel))
        self.assertIn("cancelado", parada)
        self.assertEqual(list(sesion), ["1"])
        self.assertEqual(list(rg.cargar_sesion(self.db, "_tags")), ["1"])
        self.assertEqual(rg.cargar_sesion(self.db), {})  # la sesión de metadatos es otra

    def test_reanudar_y_reconsultar(self):
        _, op = self.analizar({})
        self.assertEqual(len(op.urls), 6)
        _, op = self.analizar({})
        self.assertEqual(op.urls, [])
        _, op = self.analizar({}, reconsultar=True)
        self.assertEqual(len(op.urls), 6)

    def test_limite_50(self):
        web = [f"Tag{i}" for i in range(60)]
        sesion, _ = self.analizar({"RJ01000001": resp("RJ01000001", web)})
        _, regs, locales, glob = rg.leer_juegos_tags(self.db)
        fila = next(f for f in rg.filas_tags(regs, sesion, locales, glob) if f["id"] == 1)
        self.assertEqual(len(fila["nuevos"]), 49)
        self.assertIn("11", fila["motivo"])
        rg.aplicar_tags(self.db, sesion, [1])
        self.assertEqual(len(self.tags_de(1)), 50)

    def test_informe(self):
        sesion, _ = self.analizar({"RJ01000001": resp("RJ01000001", ["Action", "Magia"])})
        total, regs, locales, glob = rg.leer_juegos_tags(self.db)
        filas = rg.filas_tags(regs, sesion, locales, glob)
        res = rg.resumen_tags(total, regs, filas)
        csv_p, txt_p = rg.escribir_informe_tags(self.db, filas, res)
        self.assertIn("Action; Magia", csv_p.read_text(encoding="utf-8-sig"))
        self.assertIn("Juegos de Ryuugames: 9", txt_p.read_text(encoding="utf-8"))
        self.assertIn("Tags extraídos (total): 2", txt_p.read_text(encoding="utf-8"))

    # ---- estrategia por título (juegos sin tags)
    def pn(self, titulo, tags=("Magia", "Acción"), slug="x"):
        p = resp("RJ1", list(tags))[0]
        p.update(slug=slug, title={"rendered": titulo}, link=f"https://www.ryuugames.com/{slug}/")
        return p

    def analizar_nombre(self, respuestas, **kw):
        return self.analizar(respuestas, por_nombre=True, **kw)

    def test_nombre_verificada_aplica_idempotente(self):
        antes_juegos = self.filas()
        sesion, op = self.analizar_nombre({"Mi título bueno": [self.pn("[ENG] Mi título bueno (V1.0)")]})
        buscados = [urllib.parse.parse_qs(urllib.parse.urlparse(u).query)["search"][0] for u in op.urls]
        # el 1 tiene tags, los provisionales (3-7, 9) no se consultan; el 2 y el 8 sí
        self.assertEqual(buscados, ["Mi título bueno", "Con descripción"])
        self.assertEqual((sesion["2"]["estado"], sesion["2"]["por_nombre"], sesion["2"]["busqueda"]),
                         ("verificada", True, "Mi título bueno"))
        self.assertEqual(sesion["8"]["estado"], "no_encontrado")
        _, regs, locales, glob = rg.leer_juegos_tags(self.db)
        f = {x["id"]: x for x in rg.filas_tags(regs, sesion, locales, glob)}
        self.assertEqual((f[2]["resultado"], f[2]["seleccionable"]), ("Agregar 2 tags", True))
        self.assertIn("por título", f[2]["motivo"])
        self.assertEqual(f[8]["resultado"], "No encontrado")
        res = rg.aplicar_tags(self.db, sesion, [1, 2, 8])
        self.assertEqual(res["asociaciones"], 2)
        self.assertEqual(self.tags_de(2), ["Acción", "Magia"])
        self.assertEqual(self.tags_de(1), ["t"])
        self.assertEqual(self.filas(), antes_juegos)  # idioma, tipo, etc. intactos
        self.assertEqual(rg.aplicar_tags(self.db, sesion, [2])["asociaciones"], 0)
        # ya con tags: no se vuelve a consultar por título
        _, op = self.analizar_nombre({}, reconsultar=True)
        self.assertEqual(len(op.urls), 1)  # solo el 8 (no encontrado)

    def test_nombre_dudosa_no_se_aplica(self):
        sesion, _ = self.analizar_nombre({"Mi título bueno": [self.pn("Mi título buenos", slug="parecido")]})
        self.assertEqual(sesion["2"]["estado"], "dudosa")
        self.assertIn("parecido", sesion["2"]["url"])
        _, regs, locales, glob = rg.leer_juegos_tags(self.db)
        f = next(x for x in rg.filas_tags(regs, sesion, locales, glob) if x["id"] == 2)
        self.assertEqual((f["resultado"], f["seleccionable"]), ("Coincidencia dudosa", False))
        self.assertEqual(rg.aplicar_tags(self.db, sesion, [2])["asociaciones"], 0)
        self.assertEqual(self.tags_de(2), [])

    def test_nombre_codigo_en_conflicto_y_eng(self):
        s, _ = self.analizar_nombre({"Mi título bueno": [self.pn("Mi título bueno (RJ09999999)", slug="otro-rj09999999")]})
        self.assertEqual(s["2"]["estado"], "dudosa")
        s, _ = self.analizar_nombre({"Mi título bueno": [self.pn("Mi título bueno", slug="a"),
                                                          self.pn("Mi título bueno", slug="b")]}, reconsultar=True)
        self.assertEqual(s["2"]["estado"], "dudosa")
        s, _ = self.analizar_nombre({"Mi título bueno": [self.pn("Nada que ver")]}, reconsultar=True)
        self.assertEqual(s["2"]["estado"], "no_encontrado")
        s, _ = self.analizar_nombre({"Mi título bueno": [self.pn("Mi título bueno", slug="jp"),
                                                          self.pn("[ENG] Mi título bueno", slug="en")]}, reconsultar=True)
        self.assertEqual((s["2"]["estado"], s["2"]["url"]), ("verificada", "https://www.ryuugames.com/en/"))

    def test_nombre_coincide_por_codigo(self):
        self.sql("UPDATE juegos SET codigo='RY-RJ01000002' WHERE id=2")  # identificar_juego solo reconoce RJ y Steam
        s, _ = self.analizar_nombre({"Mi título bueno": [self.pn("Otro nombre distinto", slug="x-rj01000002")]})
        self.assertEqual(s["2"]["estado"], "verificada")

    def test_nombre_tras_resultado_por_codigo(self):
        self.analizar({"RA25000002": resp("RA25000002", [])})  # sin_tags por código
        sesion, op = self.analizar_nombre({"Mi título bueno": [self.pn("Mi título bueno")]})
        self.assertTrue(sesion["2"]["por_nombre"])
        self.assertEqual(sesion["2"]["estado"], "verificada")
        self.assertEqual(sesion["1"].get("por_nombre"), None)  # el resultado por código del 1 sigue igual
        _, op = self.analizar_nombre({})
        self.assertEqual(op.urls, [])


if __name__ == "__main__":
    unittest.main()

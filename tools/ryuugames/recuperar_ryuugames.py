"""Interfaz Tkinter para recuperar metadatos desde Ryuugames (ver README.md).

Uso:  py -3.14 tools/ryuugames/recuperar_ryuugames.py
"""
import importlib.util
import io
import queue
import sqlite3
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
import tkinter.font as tkfont

import ryuugames as rg
from recuperar_tags_faltantes import RecuperarTagsFaltantes

COLUMNAS = [("sel", "Aplicar", 80), ("codigo", "Código", 120), ("codigo_busqueda", "Búsqueda", 100),
            ("titulo_actual", "Título actual", 180), ("titulo_encontrado", "Título encontrado", 220),
            ("titulo", "Reemplazar título", 110), ("validacion", "Validación", 100),
            ("extraccion", "Extracción", 120), ("motivo", "Motivo", 240)]


# ---------------------------------------------------------------- estilo visual del catálogo legacy
def _cargar_legacy():
    """El módulo del catálogo v04 (paleta, fuentes, config.json). None si no está junto al repo."""
    ruta = Path(__file__).resolve().parents[2] / "legacy" / "python" / "catalogo_rpgmaker-v04.py"
    try:
        spec = importlib.util.spec_from_file_location("catalogo_legacy", ruta)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception:  # sin el catálogo la herramienta funciona con el estilo por defecto de Tk
        return None


LEGACY = _cargar_legacy()
P = LEGACY.TEMAS["Oscuro"] if LEGACY else None


def aplicar_estilo(raiz):
    """Tema «Oscuro» y fuente del catálogo v04 (misma elección que su config.json)."""
    if not LEGACY:
        return
    cfg = LEGACY.cargar_config()
    nerds = LEGACY.fuentes_nerd(tkfont.families(raiz))
    if cfg["fuente"] == "Predeterminada del sistema" or not nerds:
        familia = tkfont.nametofont("TkDefaultFont").actual("family")
    else:
        familia = cfg["fuente"] if cfg["fuente"] in nerds else nerds[0]
    for nombre in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont", "TkCaptionFont", "TkTooltipFont"):
        try:
            tkfont.nametofont(nombre).configure(family=familia, size=cfg["tamano"])
        except tk.TclError:
            pass
    p, st = P, ttk.Style(raiz)
    # mismas reglas que App.aplicar_tema del catálogo v04
    st.theme_use("clam")
    st.configure(".", background=p["fondo"], foreground=p["texto"], fieldbackground=p["campo"],
                 bordercolor=p["borde"], darkcolor=p["borde"], lightcolor=p["borde"], troughcolor=p["superficie"],
                 focuscolor=p["acento"], selectbackground=p["seleccion"], selectforeground=p["texto"])
    st.configure("TButton", background=p["superficie"], foreground=p["texto"], bordercolor=p["borde"],
                 padding=(10, 5), relief="flat")
    st.map("TButton", background=[("pressed", p["seleccion"]), ("active", p["hover"])],
           foreground=[("disabled", p["tenue"])], bordercolor=[("focus", p["acento"])])
    st.configure("TCheckbutton", indicatorbackground=p["campo"], indicatorforeground=p["texto"])
    st.map("TCheckbutton", background=[("active", p["fondo"])])
    for nombre in ("TEntry", "TSpinbox"):
        st.configure(nombre, fieldbackground=p["campo"], foreground=p["texto"], insertcolor=p["texto"],
                     bordercolor=p["borde"], arrowcolor=p["texto"], background=p["superficie"])
        st.map(nombre, bordercolor=[("focus", p["acento"])], lightcolor=[("focus", p["acento"])],
               darkcolor=[("focus", p["acento"])])
    st.configure("Vertical.TScrollbar", background=p["borde"], troughcolor=p["fondo"],
                 bordercolor=p["fondo"], arrowcolor=p["texto"])
    st.map("Vertical.TScrollbar", background=[("active", p["tenue"])])
    st.configure("Horizontal.TProgressbar", background=p["ok"], troughcolor=p["campo"],
                 bordercolor=p["borde"], lightcolor=p["ok"], darkcolor=p["ok"])
    st.configure("Treeview", background=p["campo"], fieldbackground=p["campo"], foreground=p["texto"],
                 bordercolor=p["borde"], borderwidth=0,
                 rowheight=tkfont.nametofont("TkDefaultFont").metrics("linespace") + 8)
    st.map("Treeview", background=[("selected", p["seleccion"])], foreground=[("selected", p["texto"])])
    st.configure("Treeview.Heading", background=p["superficie"], foreground=p["texto"], relief="flat",
                 bordercolor=p["borde"])
    st.map("Treeview.Heading", background=[("active", p["hover"])])


def vestir(ventana, *textos):
    """Fondo, barra de título oscura (Windows) y colores de los tk.Text, que no son ttk."""
    if not LEGACY:
        return
    ventana.configure(bg=P["fondo"])
    for t in textos:
        t.configure(bg=P["campo"], fg=P["texto"], insertbackground=P["texto"], relief="flat",
                    selectbackground=P["seleccion"], selectforeground=P["texto"], highlightthickness=1,
                    highlightbackground=P["borde"], highlightcolor=P["acento"], padx=6, pady=4)
    LEGACY.App._barra_titulo(ventana, True)  # solo usa update_idletasks y winfo_id: vale para cualquier ventana


class ImportarURL(tk.Toplevel):
    """Importa un juego nuevo desde la URL de una publicación (ADR-022)."""

    def __init__(self, app):
        super().__init__(app)
        self.app, self.db = app, app.db
        self.title("Importar desde URL")
        self.geometry("680x640")
        self.transient(app)
        self.cancel, self.cola = threading.Event(), queue.Queue()
        self.datos, self.ocupado, self._foto, self._after = None, False, None, None
        self.url = tk.StringVar()
        self.url.trace_add("write", lambda *_: self._invalidar())
        self.confirmo = tk.BooleanVar()
        f = ttk.Frame(self, padding=8)
        f.pack(fill="both", expand=True)
        fila = ttk.Frame(f)
        fila.pack(fill="x")
        e = ttk.Entry(fila, textvariable=self.url)
        e.pack(side="left", fill="x", expand=True)
        e.focus()
        e.bind("<Return>", lambda _: self.analizar())
        self.btn_analizar = ttk.Button(fila, text="Analizar", command=self.analizar)
        self.btn_analizar.pack(side="left", padx=4)
        self.btn_cancelar = ttk.Button(fila, text="Cancelar", command=self.cancel.set, state="disabled")
        self.btn_cancelar.pack(side="left")
        self.barra = ttk.Progressbar(f, mode="indeterminate")
        self.barra.pack(fill="x", pady=6)
        self.lbl = ttk.Label(f, justify="left", wraplength=600)
        self.lbl.pack(fill="x")
        medio = ttk.Frame(f)
        medio.pack(fill="both", expand=True, pady=6)
        self.img = ttk.Label(medio)
        self.img.pack(side="left", anchor="n", padx=4)
        self.txt = tk.Text(medio, wrap="word", state="disabled")
        self.txt.pack(side="left", fill="both", expand=True)
        self.lbl_dup = ttk.Label(f, justify="left", wraplength=600)
        self.lbl_dup.pack(fill="x")
        self.chk = ttk.Checkbutton(f, text="Confirmo que es un juego distinto", variable=self.confirmo,
                                   command=self._botones)
        self.btn_agregar = ttk.Button(f, text="Agregar a la biblioteca", command=self.agregar, state="disabled")
        self.btn_agregar.pack(anchor="e", pady=4)
        self.protocol("WM_DELETE_WINDOW", self._cerrar)
        vestir(self, self.txt)

    def _invalidar(self):
        self.datos, self._foto = None, None
        self.confirmo.set(False)
        self.chk.pack_forget()
        for w in (self.lbl, self.lbl_dup):
            w.config(text="")
        self.img.config(image="")
        self._texto("")
        self._botones()

    def _texto(self, t):
        self.txt.config(state="normal")
        self.txt.delete("1.0", "end")
        self.txt.insert("1.0", t)
        self.txt.config(state="disabled")

    def _botones(self):
        d = self.datos
        ok = (d and not self.ocupado and not d["por_codigo"]
              and (not d["por_titulo"] or self.confirmo.get()))
        self.btn_agregar.config(state="normal" if ok else "disabled")
        self.btn_analizar.config(state="disabled" if self.ocupado else "normal")
        self.btn_cancelar.config(state="normal" if self.ocupado and d is None else "disabled")

    def _trabajar(self, fn, destino):
        self.ocupado = True
        self.cancel.clear()
        self.barra.start(12)
        self._botones()

        def hilo():
            try:
                self.cola.put((destino, fn()))
            except Exception as e:
                (rg.log.info if isinstance(e, (rg.Duplicado, rg.Cancelado, rg.Bloqueado, ValueError)) else rg.log.exception)("importación: %s", e)
                self.cola.put(("error", e))
        threading.Thread(target=hilo, daemon=True).start()
        self._after = self.after(100, self._sondear)

    def analizar(self):
        if self.ocupado:
            return
        self._invalidar()
        cli, db, url = rg.Cliente(intervalo=1.0, cancel=self.cancel), self.db, self.url.get()
        self._trabajar(lambda: rg.analizar_url(db, url, cli), "analizado")

    def agregar(self):
        d, conf, db = self.datos, self.confirmo.get(), self.db
        # un backup automático antes de la primera alta de cada DB abierta, como la app de escritorio
        self._backup = self.app.backup_import != db
        bk = self._backup
        self._trabajar(lambda: rg.agregar_juego(db, d, conf, backup=bk), "agregado")

    def _sondear(self):
        try:
            tipo, v = self.cola.get_nowait()
        except queue.Empty:
            self._after = self.after(100, self._sondear)
            return
        self.ocupado = False
        self.barra.stop()
        if tipo == "analizado":
            if v["url"] != self.url.get():
                self.lbl.config(text="La URL cambió durante el análisis; vuelve a analizar.")
            else:
                self._mostrar(v)
        elif tipo == "agregado":
            if self._backup:
                self.app.backup_import = self.db
            messagebox.showinfo("Importar", f"Juego agregado con id {v}." + (
                "\nSe hizo un backup automático de la DB (carpeta backups)." if self._backup else ""), parent=self)
            self.app._recargar()
            self.url.set("")  # también invalida el análisis
        elif isinstance(v, rg.Duplicado):
            self._duplicados(v.por_codigo, v.por_titulo)
            if self.datos:
                self.datos["por_codigo"], self.datos["por_titulo"] = v.por_codigo, v.por_titulo
            messagebox.showwarning("Importar", f"{v}. No se agregó nada.", parent=self)
        elif isinstance(v, (rg.Bloqueado, rg.Cancelado, ValueError)):
            self.lbl.config(text=f"No se pudo completar: {v or 'cancelado'}")  # la DB no se tocó
        else:
            messagebox.showerror("Error", f"{v}\n\nLa transacción se revirtió: la DB no se ha modificado.", parent=self)
        self._botones()

    def _duplicados(self, por_codigo, por_titulo):
        filas = lambda rs: "".join(f"\n  id {r['id']}: {r['titulo']} | {r['codigo']} | {r['estado']}" for r in rs)
        if por_codigo:
            self.lbl_dup.config(text="Este juego ya existe en tu biblioteca:" + filas(por_codigo))
            self.chk.pack_forget()
        elif por_titulo:
            self.lbl_dup.config(text="Posible duplicado por título:" + filas(por_titulo))
            self.chk.pack(anchor="w", before=self.btn_agregar)

    def _mostrar(self, d):
        self.datos = d
        self.lbl.config(text=f"Título: {d['titulo']}\nIdentificador ({d['fuente']}): {d['id_juego']}   Se guardará como: {d['codigo']}"
                             + (f"\n{d['aviso_imagen']}" if d["aviso_imagen"] else ""))
        self._texto(d["descripcion"])
        if d["imagen_webp"]:
            try:
                from PIL import Image, ImageTk
                im = Image.open(io.BytesIO(d["imagen_webp"]))
                self._foto = ImageTk.PhotoImage(im)
                self.img.config(image=self._foto)
            except Exception:
                pass
        self._duplicados(d["por_codigo"], d["por_titulo"])

    def _cerrar(self):
        if self.ocupado and self.datos is not None:  # agregando: no interrumpir la transacción
            return
        self.cancel.set()
        if self._after:
            self.after_cancel(self._after)
        self.destroy()


class SincronizarTags(tk.Toplevel):
    """Agrega a cada juego de Ryuugames los tags de su publicación (solo suma; ver README)."""
    COLS = [("sel", "Aplicar", 80), ("codigo", "Código", 110), ("titulo", "Título", 180), ("url", "URL", 180),
            ("tags_web", "Tags web", 200), ("existentes", "Existentes", 140), ("nuevos", "Nuevos", 160),
            ("estado", "Coincidencia", 100), ("resultado", "Resultado", 130)]

    def __init__(self, app):
        super().__init__(app)
        self.app, self.db = app, app.db
        self.title("Sincronizar tags")
        self.geometry("1200x620")
        self.transient(app)
        self.grab_set()  # una sola tarea de red a la vez con la ventana principal
        self.cancel, self.cola = threading.Event(), queue.Queue()
        self.ocupado = self.aplicando = False
        self.filas, self.marcados, self.sesion = {}, set(), {}
        self.tabla = None
        opc = ttk.Frame(self, padding=8)
        opc.pack(fill="x")
        ttk.Label(opc, text="Intervalo entre solicitudes (s):").pack(side="left")
        self.intervalo = tk.DoubleVar(value=3.0)
        ttk.Spinbox(opc, from_=1, to=30, increment=0.5, width=5, textvariable=self.intervalo).pack(side="left", padx=4)
        self.reconsultar = tk.BooleanVar(value=False)
        ttk.Checkbutton(opc, text="Volver a consultar no encontrados/dudosos", variable=self.reconsultar).pack(side="left", padx=12)
        self.por_nombre = tk.BooleanVar(value=False)
        ttk.Checkbutton(opc, text="Buscar por título los juegos sin tags", variable=self.por_nombre).pack(side="left", padx=12)
        self.btn_analizar = ttk.Button(opc, text="Analizar (no modifica la DB)", command=self.analizar)
        self.btn_analizar.pack(side="left", padx=4)
        self.btn_cancelar = ttk.Button(opc, text="Cancelar", command=self.cancel.set, state="disabled")
        self.btn_cancelar.pack(side="left")
        self.barra = ttk.Progressbar(opc, length=200)
        self.barra.pack(side="left", padx=12)
        self.lbl_estado = ttk.Label(opc)
        self.lbl_estado.pack(side="left")
        self.lbl_cuentas = ttk.Label(self, padding=(8, 0), text="Leyendo la base de datos…")
        self.lbl_cuentas.pack(fill="x")
        marco = ttk.Frame(self, padding=8)
        marco.pack(fill="both", expand=True)
        self.tabla = ttk.Treeview(marco, columns=[c for c, _, _ in self.COLS], show="headings", selectmode="browse")
        for c, t, w in self.COLS:
            self.tabla.heading(c, text=t)
            self.tabla.column(c, width=w, stretch=c in ("titulo", "tags_web", "nuevos"))
        sb = ttk.Scrollbar(marco, orient="vertical", command=self.tabla.yview)
        self.tabla.configure(yscrollcommand=sb.set)
        self.tabla.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tabla.bind("<Button-1>", self._clic)
        self.tabla.bind("<space>", lambda e: self._alternar(self.tabla.focus()))
        pie = ttk.Frame(self, padding=8)
        pie.pack(fill="x")
        ttk.Button(pie, text="Marcar todas", command=self.marcar_todas).pack(side="left")
        ttk.Button(pie, text="Desmarcar", command=self.desmarcar).pack(side="left", padx=4)
        self.btn_aplicar = ttk.Button(pie, text="Aplicar seleccionados…", command=self.aplicar, state="disabled")
        self.btn_aplicar.pack(side="right")
        self.protocol("WM_DELETE_WINDOW", self._cerrar)
        vestir(self)
        self._trabajar(lambda: self._cargar(), "datos")

    def _cargar(self):
        total, regs, locales, glob = rg.leer_juegos_tags(self.db)
        sesion = rg.cargar_sesion(self.db, "_tags")
        return None, total, regs, sesion, rg.filas_tags(regs, sesion, locales, glob), None

    def _trabajar(self, fn, destino):
        self.ocupado = True
        self.cancel.clear()
        self._botones()

        def hilo():
            try:
                self.cola.put((destino, fn()))
            except Exception as e:
                rg.log.exception("tags")
                self.cola.put(("error", e))
        threading.Thread(target=hilo, daemon=True).start()
        self.after(100, self._sondear)

    def _botones(self):
        libre = not self.ocupado
        self.btn_analizar.config(state="normal" if libre else "disabled")
        self.btn_cancelar.config(state="normal" if self.ocupado and not self.aplicando else "disabled")
        self.btn_aplicar.config(state="normal" if libre and self.marcados else "disabled")

    def analizar(self):
        try:
            intervalo = max(1.0, float(self.intervalo.get()))
        except (tk.TclError, ValueError):
            intervalo = 3.0
        cli, db, rec = rg.Cliente(intervalo=intervalo, cancel=self.cancel), self.db, self.reconsultar.get()
        nombre = self.por_nombre.get()

        def trabajo():
            _, parada = rg.analizar_tags(db, cli, rec, lambda i, n, c: self.cola.put(("prog", i, n, c)), nombre)
            _, total, regs, sesion, filas, _ = self._cargar()
            informe = rg.escribir_informe_tags(db, filas, rg.resumen_tags(total, regs, filas))
            return parada, total, regs, sesion, filas, informe
        self._trabajar(trabajo, "analizado")

    def aplicar(self):
        ids = sorted(self.marcados)
        nuevos = sum(len(self.filas[str(i)]["nuevos"]) for i in ids)
        if not messagebox.askyesno("Aplicar tags", (
                f"Se agregarán {nuevos} tags a {len(ids)} juegos (solo se agrega: no se quita ni se cambia nada más).\n\n"
                "Antes se creará un backup de la DB. ¿Continuar?"), parent=self):
            return
        self.aplicando = True
        db, sesion = self.db, self.sesion

        def trabajo():
            try:
                res = rg.aplicar_tags(db, sesion, ids)
            except sqlite3.Error:  # rollback ya hecho: se deja constancia en el informe
                _, total, regs, _, filas, _ = self._cargar()
                rg.escribir_informe_tags(db, filas, rg.resumen_tags(total, regs, filas, {"errores_sqlite": 1}))
                raise
            try:
                _, total, regs, sesion2, filas, _ = self._cargar()
                informe = rg.escribir_informe_tags(db, filas, rg.resumen_tags(total, regs, filas, res), res["backup"])
            except Exception as e:  # el COMMIT ya se hizo: no decir que la DB no cambió
                err = RuntimeError(f"Los tags SÍ se aplicaron ({res['asociaciones']} asociaciones, "
                                   f"backup: {res['backup']}), pero falló el informe: {e}")
                err.aplicado = True
                raise err from e
            return res, total, regs, sesion2, filas, informe
        self._trabajar(trabajo, "aplicado")

    def _sondear(self):
        try:
            while True:
                msg = self.cola.get_nowait()
                if msg[0] == "prog":
                    self.barra.config(maximum=max(msg[2], 1), value=msg[1])
                    self.lbl_estado.config(text=f"{msg[1]}/{msg[2]}  {msg[3]}")
                    continue
                self.ocupado = self.aplicando = False
                if msg[0] == "error":
                    self.lbl_estado.config(text="error")
                    aviso = "" if getattr(msg[1], "aplicado", False) else \
                        "\n\nSi fue al aplicar, la transacción se revirtió: la DB no se modificó."
                    messagebox.showerror("Error", f"{msg[1]}{aviso}", parent=self)
                else:
                    tipo, (extra, self.total, self.regs, self.sesion, filas, informe) = msg
                    self._mostrar(filas)
                    if tipo == "analizado":
                        self.lbl_estado.config(text=extra or "análisis terminado")
                        (messagebox.showwarning if extra else messagebox.showinfo)(
                            "Análisis", f"{extra or 'Análisis terminado'}.\n\nLa DB no se ha modificado.\nInforme: {informe[1]}", parent=self)
                    elif tipo == "aplicado":
                        omit = "".join(f"\n  id {i}: {m}" for i, m in list(extra["omitidos"].items())[:10])
                        messagebox.showinfo("Aplicado", (
                            f"Juegos actualizados: {extra['juegos_actualizados']}\nTags creados: {extra['tags_creados']}\n"
                            f"Tags reutilizados: {extra['tags_reutilizados']}\nAsociaciones: {extra['asociaciones']}\n"
                            f"Omitidos: {len(extra['omitidos'])}{omit}\n\nBackup: {extra['backup']}\nInforme: {informe[1]}"), parent=self)
                self._botones()
                return
        except queue.Empty:
            self.after(100, self._sondear)

    def _mostrar(self, filas):
        self.filas = {str(f["id"]): f for f in filas}
        self.marcados &= {f["id"] for f in filas if f["seleccionable"]}
        self.tabla.delete(*self.tabla.get_children())
        for f in filas:
            self.tabla.insert("", "end", iid=str(f["id"]), values=self._valores(f))
        c = lambda fn: sum(1 for f in filas if fn(f))
        self.lbl_cuentas.config(text=(
            f"Ryuugames: {len(filas)}   Válidos: {c(lambda f: f['resultado'] != 'Excluido')}   "
            f"Excluidos: {c(lambda f: f['resultado'] == 'Excluido')}   "
            f"Encontradas: {c(lambda f: f['estado'] in ('verificada', 'sin_tags'))}   "
            f"Sin tags: {c(lambda f: f['estado'] == 'sin_tags')}   Dudosas: {c(lambda f: f['estado'] == 'dudosa')}   "
            f"Necesitan tags: {c(lambda f: f['seleccionable'])}   Actualizados: {c(lambda f: f['resultado'] == 'Actualizado')}"))

    def _valores(self, f):
        sel = "☑" if f["id"] in self.marcados else ("☐" if f["seleccionable"] else "—")
        j = "; ".join
        return [sel, f["codigo"], f["titulo"], f["url"], j(f["tags_web"]), j(f["existentes"]), j(f["nuevos"]),
                f["estado"], f["resultado"]]

    def _clic(self, ev):
        if self.tabla.identify("region", ev.x, ev.y) == "cell" and self.tabla.identify_column(ev.x) == "#1":
            self._alternar(self.tabla.identify_row(ev.y))

    def _alternar(self, iid):
        f = self.filas.get(iid)
        if not f or not f["seleccionable"] or self.ocupado:
            return
        self.marcados ^= {f["id"]}
        self.tabla.item(iid, values=self._valores(f))
        self._botones()

    def marcar_todas(self):
        if not self.ocupado:
            self.marcados = {f["id"] for f in self.filas.values() if f["seleccionable"]}
            self._mostrar(list(self.filas.values()))
            self._botones()

    def desmarcar(self):
        if not self.ocupado:
            self.marcados.clear()
            self._mostrar(list(self.filas.values()))
            self._botones()

    def _cerrar(self):
        if self.aplicando:  # el backup o la transacción quedarían a medias
            messagebox.showinfo("Salir", "Espera a que termine la aplicación de cambios.", parent=self)
            return
        self.cancel.set()
        self.destroy()


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Recuperar metadatos desde Ryuugames")
        self.geometry("1300x760")
        self.db = self.backup_import = None
        self.total, self.regs, self.sesion = 0, [], {}
        self.marcados, self.reemplazar = set(), set()
        self.cancel = threading.Event()
        self.cola = queue.Queue()
        self.trabajando = self.aplicando = False
        self._foto = None
        aplicar_estilo(self)
        self._construir()
        vestir(self, self.txt)
        self.protocol("WM_DELETE_WINDOW", self._cerrar)

    # ------------------------------------------------------------ layout
    def _construir(self):
        top = ttk.Frame(self, padding=8)
        top.pack(fill="x")
        ttk.Button(top, text="Seleccionar DB…", command=self.elegir_db).pack(side="left")
        self.btn_importar = ttk.Button(top, text="Importar desde URL…", state="disabled",
                                       command=lambda: ImportarURL(self))
        self.btn_importar.pack(side="left", padx=8)
        self.btn_tags = ttk.Button(top, text="Sincronizar tags…", state="disabled",
                                   command=lambda: SincronizarTags(self))
        self.btn_tags.pack(side="left")
        self.btn_tags_faltantes = ttk.Button(top, text="Recuperar tags faltantes…", state="disabled",
                                             command=lambda: RecuperarTagsFaltantes(self))
        self.btn_tags_faltantes.pack(side="left", padx=8)
        self.lbl_db = ttk.Label(top, text="Ninguna base de datos seleccionada")
        self.lbl_db.pack(side="left", padx=8)

        self.lbl_cuentas = ttk.Label(self, padding=(8, 0), text="")
        self.lbl_cuentas.pack(fill="x")

        opc = ttk.Frame(self, padding=8)
        opc.pack(fill="x")
        ttk.Label(opc, text="Intervalo entre solicitudes (s):").pack(side="left")
        self.intervalo = tk.DoubleVar(value=3.0)
        ttk.Spinbox(opc, from_=1, to=30, increment=0.5, width=5, textvariable=self.intervalo).pack(side="left", padx=4)
        self.reintentar = tk.BooleanVar(value=False)
        ttk.Checkbutton(opc, text="Volver a buscar no encontrados y dudosos", variable=self.reintentar).pack(side="left", padx=12)
        self.btn_buscar = ttk.Button(opc, text="Buscar (no modifica la DB)", command=self.buscar, state="disabled")
        self.btn_buscar.pack(side="left", padx=4)
        self.btn_cancelar = ttk.Button(opc, text="Cancelar", command=self.cancel.set, state="disabled")
        self.btn_cancelar.pack(side="left")
        self.barra = ttk.Progressbar(opc, length=220)
        self.barra.pack(side="left", padx=12)
        self.lbl_estado = ttk.Label(opc, text="")
        self.lbl_estado.pack(side="left")

        medio = ttk.PanedWindow(self, orient="vertical")
        medio.pack(fill="both", expand=True, padx=8)
        marco = ttk.Frame(medio)
        self.tabla = ttk.Treeview(marco, columns=[c for c, _, _ in COLUMNAS], show="headings", selectmode="browse")
        for c, t, w in COLUMNAS:
            self.tabla.heading(c, text=t)
            self.tabla.column(c, width=w, stretch=c in ("titulo_encontrado", "motivo"))
        sb = ttk.Scrollbar(marco, orient="vertical", command=self.tabla.yview)
        self.tabla.configure(yscrollcommand=sb.set)
        self.tabla.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tabla.tag_configure("verificada", foreground=P["ok"] if P else "#0a7d32")
        self.tabla.tag_configure("dudosa", foreground=P["warn"] if P else "#b26a00")
        self.tabla.tag_configure("aplicado", foreground=P["tenue"] if P else "#777777")
        self.tabla.bind("<<TreeviewSelect>>", self._detalle)
        self.tabla.bind("<Button-1>", self._clic)
        self.tabla.bind("<space>", lambda e: self._alternar(self.tabla.focus(), "sel"))
        medio.add(marco, weight=3)

        det = ttk.Frame(medio)
        self.img = ttk.Label(det)
        self.img.pack(side="left", padx=4)
        self.txt = tk.Text(det, height=9, wrap="word", state="disabled")
        self.txt.pack(side="left", fill="both", expand=True)
        medio.add(det, weight=1)

        pie = ttk.Frame(self, padding=8)
        pie.pack(fill="x")
        ttk.Button(pie, text="Marcar todas las verificadas", command=self.marcar_todas).pack(side="left")
        ttk.Button(pie, text="Desmarcar todo", command=self.desmarcar).pack(side="left", padx=4)
        ttk.Label(pie, text="Clic o Espacio en «Aplicar» marca la fila; clic en «Reemplazar título» autoriza cambiar un título significativo.").pack(side="left", padx=8)
        self.btn_aplicar = ttk.Button(pie, text="Aplicar seleccionados…", command=self.aplicar, state="disabled")
        self.btn_aplicar.pack(side="right")

    # ------------------------------------------------------------ DB
    def elegir_db(self):
        if self.trabajando:
            return
        ruta = filedialog.askopenfilename(title="Base de datos SQLite",
                                          filetypes=[("SQLite", "*.db *.sqlite *.sqlite3"), ("Todos", "*.*")])
        if not ruta:
            return
        try:
            rg.configurar_log(ruta)
            self.total, self.regs = rg.leer_candidatos(ruta)
            self.sesion = rg.cargar_sesion(ruta)
        except Exception as e:
            messagebox.showerror("Base de datos", f"No se pudo leer la base de datos:\n{e}")
            return
        self.db, self.backup_import = ruta, None
        self.lbl_db.config(text=ruta)
        self.marcados.clear()
        self.reemplazar.clear()
        self._refrescar()
        self.btn_buscar.config(state="normal")
        self.btn_importar.config(state="normal")
        self.btn_tags.config(state="normal")
        self.btn_tags_faltantes.config(state="normal")

    def _recargar(self):
        self.total, self.regs = rg.leer_candidatos(self.db)
        self.sesion = rg.cargar_sesion(self.db)
        self._refrescar()

    def _refrescar(self):
        r = rg.resumen(self.total, self.regs, self.sesion)
        pend = len(rg.pendientes(self.regs, self.sesion, self.reintentar.get()))
        self.lbl_cuentas.config(text=(
            f"Total: {r['Total de registros']}   Sin descripción: {r['Registros sin descripción']}   "
            f"Elegibles: {r['Registros elegibles']}   Excluidos (sin R): {r['Excluidos por no contener R']}   "
            f"Código inválido: {r['Código inválido']}   Pendientes de búsqueda: {pend}   |   "
            f"Verificadas: {r['Coincidencias verificadas']}   Dudosas: {r['Coincidencias dudosas']}   "
            f"No encontrados: {r['No encontrados']}   Errores HTTP: {r['Errores HTTP']}"))
        self.tabla.delete(*self.tabla.get_children())
        for reg in self.regs:
            s = self.sesion.get(str(reg["id"]))
            if not s:
                continue
            self.tabla.insert("", "end", iid=str(reg["id"]), values=self._valores(s),
                              tags=("aplicado",) if s.get("aplicado") else (s.get("validacion") or "",))
        self.btn_aplicar.config(state="normal" if self.marcados else "disabled")

    def _valores(self, s):
        i = s["id"]
        sel = "☑" if i in self.marcados else ("☐" if rg.seleccionable(s) else "—")
        if s.get("aplicado"):
            sel = "aplicado"
        tit = "auto" if s.get("titulo_provisional") else ("sí" if i in self.reemplazar else "no")
        return [sel, s["codigo"], s["codigo_busqueda"], s["titulo_actual"], s["titulo_encontrado"], tit,
                s["validacion"], s["extraccion"], s["motivo"]]

    # ------------------------------------------------------------ selección
    def _clic(self, ev):
        if self.tabla.identify("region", ev.x, ev.y) != "cell":
            return
        fila, col = self.tabla.identify_row(ev.y), self.tabla.identify_column(ev.x)
        nombre = COLUMNAS[int(col[1:]) - 1][0]
        if nombre in ("sel", "titulo"):
            self._alternar(fila, nombre)

    def _alternar(self, fila, nombre):
        s = self.sesion.get(fila)
        if not s or not rg.seleccionable(s) or self.trabajando:
            return
        i = s["id"]
        if nombre == "sel":
            self.marcados ^= {i}
        elif not s.get("titulo_provisional") and s.get("titulo_encontrado"):
            self.reemplazar ^= {i}
        self.tabla.item(fila, values=self._valores(s))
        self.btn_aplicar.config(state="normal" if self.marcados else "disabled")

    def marcar_todas(self):
        self.marcados = {s["id"] for s in self.sesion.values() if rg.seleccionable(s)}
        self._refrescar()

    def desmarcar(self):
        self.marcados.clear()
        self.reemplazar.clear()
        self._refrescar()

    def _detalle(self, _=None):
        s = self.sesion.get(self.tabla.focus())
        if not s:
            return
        texto = (f"URL: {s['url'] or '—'}\nImagen: {s['imagen_url'] or '—'}"
                 f"{'' if s['sin_imagen'] else '  (el registro ya tiene imagen: se conserva)'}\n"
                 f"Archivo: {s['imagen_archivo'] or '—'}\n\nDescripción ({len(s['descripcion'])} car.):\n{s['descripcion'] or '—'}")
        self.txt.config(state="normal")
        self.txt.delete("1.0", "end")
        self.txt.insert("1.0", texto)
        self.txt.config(state="disabled")
        self._foto = None
        if s.get("imagen_archivo") and Path(s["imagen_archivo"]).exists():
            try:
                from PIL import Image, ImageTk
                im = Image.open(s["imagen_archivo"])
                im.thumbnail((180, 140))
                self._foto = ImageTk.PhotoImage(im)
            except Exception:
                pass
        self.img.config(image=self._foto or "", text="" if self._foto else "sin vista previa")

    # ------------------------------------------------------------ trabajo en segundo plano
    def _ocupado(self, si):
        self.trabajando = si
        self.btn_buscar.config(state="disabled" if si else "normal")
        self.btn_importar.config(state="disabled" if si or not self.db else "normal")
        self.btn_tags.config(state="disabled" if si or not self.db else "normal")
        self.btn_cancelar.config(state="normal" if si else "disabled")
        self.btn_aplicar.config(state="disabled" if si or not self.marcados else "normal")

    def buscar(self):
        try:
            intervalo = max(1.0, float(self.intervalo.get()))
        except (tk.TclError, ValueError):
            intervalo = 3.0
        self.cancel.clear()
        self._ocupado(True)
        cli = rg.Cliente(intervalo=intervalo, cancel=self.cancel)
        db, reint = self.db, self.reintentar.get()

        def trabajo():
            try:
                sesion, parada = rg.buscar(db, cli, reint, lambda i, n, c: self.cola.put(("prog", i, n, c)))
                self.cola.put(("fin_busqueda", sesion, parada))
            except Exception as e:
                rg.log.exception("búsqueda")
                self.cola.put(("error", e))
        threading.Thread(target=trabajo, daemon=True).start()
        self.after(100, self._sondear)

    def aplicar(self):
        ids = sorted(self.marcados)
        if not messagebox.askyesno("Aplicar cambios", (
                f"Se actualizarán {len(ids)} registros (descripción; título si es provisional o autorizado; "
                "imagen solo si está vacía).\n\nAntes se creará un backup de la DB. ¿Continuar?")):
            return
        self._ocupado(True)
        self.aplicando = True
        db, sesion, reemplazar = self.db, self.sesion, set(self.reemplazar)

        def trabajo():
            try:
                res = rg.aplicar(db, sesion, ids, reemplazar)
                self.cola.put(("fin_aplicar", res))
            except Exception as e:
                rg.log.exception("aplicación")
                self.cola.put(("error", e))
        threading.Thread(target=trabajo, daemon=True).start()
        self.after(100, self._sondear)

    def _sondear(self):
        try:
            while True:
                msg = self.cola.get_nowait()
                if msg[0] == "prog":
                    _, i, n, c = msg
                    self.barra.config(maximum=max(n, 1), value=i)
                    self.lbl_estado.config(text=f"{i}/{n}  {c}")
                    continue
                self._ocupado(False)
                self.aplicando = False
                if msg[0] == "fin_busqueda":
                    self._recargar()
                    csv_p, txt_p = rg.escribir_informes(self.db, self.total, self.regs, self.sesion)
                    aviso = msg[2] or "búsqueda terminada"
                    self.lbl_estado.config(text=aviso)
                    (messagebox.showwarning if msg[2] else messagebox.showinfo)(
                        "Búsqueda", f"{aviso}.\n\nLa DB no se ha modificado.\nInforme: {txt_p}\nCSV: {csv_p}")
                elif msg[0] == "fin_aplicar":
                    res = msg[1]
                    # resumen con los candidatos de antes de aplicar (los aplicados ya no lo son)
                    csv_p, txt_p = rg.escribir_informes(self.db, self.total, self.regs, self.sesion, res)
                    self.marcados -= set(res["actualizados"])
                    self._recargar()
                    omit = "".join(f"\n  id {i}: {m}" for i, m in list(res["omitidos"].items())[:10])
                    messagebox.showinfo("Aplicado", (
                        f"Actualizados: {len(res['actualizados'])}\nImágenes guardadas: {res['imagenes']}\n"
                        f"Imágenes fallidas: {res['imagenes_fallidas']}\nOmitidos: {len(res['omitidos'])}{omit}\n\n"
                        f"Backup: {res['backup']}\nInforme: {txt_p}"))
                elif msg[0] == "error":
                    self.lbl_estado.config(text="error")
                    messagebox.showerror("Error", f"{msg[1]}\n\nLa transacción se revirtió: la DB no se ha modificado.")
                return
        except queue.Empty:
            self.after(100, self._sondear)

    def _cerrar(self):
        if self.aplicando:  # el backup o la transacción quedarían a medias
            messagebox.showinfo("Salir", "Espera a que termine la aplicación de cambios.")
            return
        if self.trabajando and not messagebox.askyesno("Salir", "Hay un proceso en curso. ¿Cancelarlo y salir?"):
            return
        self.cancel.set()
        self.destroy()


if __name__ == "__main__":
    try:
        import PIL  # noqa: F401  — sin Pillow todas las portadas fallarían
    except ImportError:
        tk.Tk().withdraw()
        messagebox.showerror("Falta Pillow", "Instala Pillow para este Python:\n  python -m pip install -r requirements.txt")
        raise SystemExit(1)
    if LEGACY:
        LEGACY.cargar_fuentes_locales()  # antes de crear la ventana, como el catálogo
    App().mainloop()

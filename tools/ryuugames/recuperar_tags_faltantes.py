"""Recupera etiquetas de Ryuugames para juegos de la biblioteca que no tienen tags.

La búsqueda es por título. El análisis no modifica la base de datos; la aplicación
solo inserta etiquetas y asociaciones, tras una nueva validación transaccional.
"""
import csv
import queue
import sqlite3
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import ryuugames as rg


def leer_juegos_sin_tags(db_path):
    """Devuelve todos los juegos sin asociaciones en juego_tags, sin leer imágenes."""
    con = rg.conectar_ro(db_path)
    try:
        total = con.execute("SELECT count(*) FROM juegos").fetchone()[0]
        filas = con.execute(
            "SELECT j.id, j.codigo, j.titulo FROM juegos j "
            "WHERE NOT EXISTS (SELECT 1 FROM juego_tags jt WHERE jt.juego_id=j.id) "
            "ORDER BY j.id"
        ).fetchall()
    finally:
        con.close()
    regs = []
    for id_, codigo, titulo in filas:
        busq, _ = rg.clasificar_codigo(codigo)
        titulo = titulo or ""
        usable = bool(rg.limpiar_titulo(titulo)) and not rg.es_titulo_provisional(titulo, codigo, busq)
        if usable and len(rg._norm_titulo(titulo)) >= 4:
            regs.append({"id": id_, "codigo": codigo, "codigo_busqueda": busq, "titulo": titulo})
    return total, regs


def analizar_sin_tags(db_path, cliente, progreso=None, reconsultar=False):
    """Busca por título solo juegos actualmente sin tags; guarda sesión reanudable."""
    _, regs = leer_juegos_sin_tags(db_path)
    sesion = rg.cargar_sesion(db_path, "_tags_faltantes")
    cola = []
    for reg in regs:
        prev = sesion.get(str(reg["id"]))
        vigente = prev and prev.get("codigo") == reg["codigo"] and prev.get("titulo") == reg["titulo"]
        if not vigente or (reconsultar and prev.get("estado") != "verificada") or (
            vigente and prev.get("estado") not in rg.FINALES_TAGS
        ):
            cola.append(reg)
    for i, reg in enumerate(cola, 1):
        if progreso:
            progreso(i - 1, len(cola), reg["titulo"])
        try:
            resultado = rg.procesar_tags(cliente, reg, por_nombre=True)
        except rg.Cancelado:
            return sesion, "cancelado por el usuario"
        except rg.Bloqueado as e:
            return sesion, f"el sitio limitó las solicitudes; proceso detenido ({e})"
        sesion[str(reg["id"])] = resultado
        rg.guardar_sesion(db_path, sesion, "_tags_faltantes")
        rg.log.info("tags faltantes: %s → %s %s", reg["titulo"], resultado["estado"], resultado["motivo"])
    if progreso:
        progreso(len(cola), len(cola), "")
    return sesion, None


def construir_filas(db_path, regs, sesion):
    con = rg.conectar_ro(db_path)
    try:
        globales = {}
        for tag_id, nombre in con.execute("SELECT id,nombre FROM tags ORDER BY id"):
            globales.setdefault(rg.clave_tag(nombre), (tag_id, rg.norm_tag(nombre)))
        filas = []
        for reg in regs:
            r = sesion.get(str(reg["id"]), {})
            vigente = r.get("codigo") == reg["codigo"] and r.get("titulo") == reg["titulo"]
            tags = r.get("tags_web", []) if vigente and r.get("estado") == "verificada" else []
            comparacion = rg.comparar({"tags_web": tags}, [], globales)
            estado = r.get("estado", "pendiente") if vigente else "pendiente"
            filas.append({
                "id": reg["id"], "codigo": reg["codigo"] or "", "titulo": reg["titulo"],
                "url": r.get("url", "") if vigente else "",
                "tags": tags, "nuevos": comparacion["nuevos"],
                "estado": estado, "motivo": r.get("motivo", "") if vigente else "",
                "seleccionable": estado == "verificada" and bool(comparacion["nuevos"]),
            })
        return filas
    finally:
        con.close()


def aplicar_sin_tags(db_path, sesion, ids):
    """Inserta tags solo si el juego sigue sin asociaciones y no cambió desde el análisis."""
    elegidos = [sesion[str(i)] for i in ids if str(i) in sesion
                and sesion[str(i)].get("estado") == "verificada" and sesion[str(i)].get("tags_web")]
    res = {"backup": None, "juegos_actualizados": 0, "tags_creados": 0,
           "tags_reutilizados": 0, "asociaciones": 0, "omitidos": {}}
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
        res["backup"] = str(rg.crear_backup(db_path))
        globales = {}
        for tag_id, nombre in con.execute("SELECT id,nombre FROM tags ORDER BY id"):
            globales.setdefault(rg.clave_tag(nombre), (tag_id, rg.norm_tag(nombre)))
        for r in elegidos:
            actual = con.execute(
                "SELECT codigo,titulo FROM juegos WHERE id=?", (r["id"],)
            ).fetchone()
            if not actual or actual[0] != r.get("codigo") or actual[1] != r.get("titulo"):
                res["omitidos"][r["id"]] = "el juego ya no existe o cambió su código/título"
                continue
            if con.execute("SELECT 1 FROM juego_tags WHERE juego_id=? LIMIT 1", (r["id"],)).fetchone():
                res["omitidos"][r["id"]] = "el juego recibió tags después del análisis"
                continue
            comparacion = rg.comparar(r, [], globales)
            nuevos = comparacion["nuevos"]
            if not nuevos:
                res["omitidos"][r["id"]] = "no hay tags nuevos que agregar"
                continue
            agregadas = 0
            for nombre in nuevos:
                clave = rg.clave_tag(nombre)
                if clave in globales:
                    tag_id = globales[clave][0]
                    res["tags_reutilizados"] += 1
                else:
                    cur = con.execute("INSERT OR IGNORE INTO tags(nombre) VALUES (?)", (nombre,))
                    res["tags_creados"] += cur.rowcount
                    tag_id = con.execute(
                        "SELECT id FROM tags WHERE nombre=? COLLATE NOCASE", (nombre,)
                    ).fetchone()[0]
                    globales[clave] = (tag_id, nombre)
                agregadas += con.execute(
                    "INSERT OR IGNORE INTO juego_tags(juego_id,tag_id) VALUES (?,?)",
                    (r["id"], tag_id)
                ).rowcount
            res["asociaciones"] += agregadas
            res["juegos_actualizados"] += bool(agregadas)
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()
    return res


class RecuperarTagsFaltantes(tk.Toplevel):
    COLS = [
        ("sel", "Aplicar", 65), ("codigo", "Código", 110), ("titulo", "Título", 230),
        ("tags", "Tags encontrados", 260), ("nuevos", "Tags por agregar", 240),
        ("estado", "Coincidencia", 130), ("motivo", "Observaciones", 220),
    ]

    def __init__(self, app):
        super().__init__(app)
        self.app, self.db = app, app.db
        self.title("Recuperar tags faltantes")
        self.geometry("1250x650")
        self.transient(app)
        self.grab_set()
        self.cancel, self.cola = threading.Event(), queue.Queue()
        self.ocupado = self.aplicando = False
        self.filas, self.marcados, self.sesion, self.regs = {}, set(), {}, []
        opciones = ttk.Frame(self, padding=8)
        opciones.pack(fill="x")
        ttk.Label(opciones, text="Intervalo entre solicitudes (s):").pack(side="left")
        self.intervalo = tk.DoubleVar(value=3.0)
        ttk.Spinbox(opciones, from_=1, to=30, increment=.5, width=5,
                    textvariable=self.intervalo).pack(side="left", padx=4)
        self.reconsultar = tk.BooleanVar(value=False)
        ttk.Checkbutton(opciones, text="Reintentar no encontradas/dudosas",
                        variable=self.reconsultar).pack(side="left", padx=8)
        self.btn_analizar = ttk.Button(opciones, text="Analizar (no modifica DB)", command=self.analizar)
        self.btn_analizar.pack(side="left", padx=4)
        self.btn_cancelar = ttk.Button(opciones, text="Cancelar", command=self.cancel.set, state="disabled")
        self.btn_cancelar.pack(side="left")
        self.barra = ttk.Progressbar(opciones, length=180)
        self.barra.pack(side="left", padx=8)
        self.lbl_estado = ttk.Label(opciones)
        self.lbl_estado.pack(side="left")
        self.lbl_resumen = ttk.Label(self, padding=(8, 2), text="Leyendo biblioteca…")
        self.lbl_resumen.pack(fill="x")
        marco = ttk.Frame(self, padding=8)
        marco.pack(fill="both", expand=True)
        self.tabla = ttk.Treeview(marco, columns=[c[0] for c in self.COLS], show="headings")
        for key, titulo, ancho in self.COLS:
            self.tabla.heading(key, text=titulo)
            self.tabla.column(key, width=ancho, stretch=key in ("titulo", "tags", "nuevos", "motivo"))
        sb = ttk.Scrollbar(marco, orient="vertical", command=self.tabla.yview)
        self.tabla.configure(yscrollcommand=sb.set)
        self.tabla.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tabla.bind("<Button-1>", self._clic)
        self.tabla.bind("<space>", lambda _e: self._alternar(self.tabla.focus()))
        pie = ttk.Frame(self, padding=8)
        pie.pack(fill="x")
        ttk.Button(pie, text="Marcar verificadas", command=self.marcar_todas).pack(side="left")
        ttk.Button(pie, text="Desmarcar", command=self.desmarcar).pack(side="left", padx=4)
        self.btn_aplicar = ttk.Button(pie, text="Aplicar seleccionados…", command=self.aplicar, state="disabled")
        self.btn_aplicar.pack(side="right")
        self.protocol("WM_DELETE_WINDOW", self._cerrar)
        if getattr(self.app, "db", None):
            try:
                rg.configurar_log(self.db)
            except Exception:
                pass
        self._trabajar(self._cargar, "cargado")

    def _cargar(self):
        _, self.regs = leer_juegos_sin_tags(self.db)
        self.sesion = rg.cargar_sesion(self.db, "_tags_faltantes")
        return construir_filas(self.db, self.regs, self.sesion)

    def _trabajar(self, fn, tipo):
        self.ocupado = True
        self._botones()
        def hilo():
            try:
                self.cola.put((tipo, fn()))
            except Exception as exc:
                rg.log.exception("recuperar tags faltantes")
                self.cola.put(("error", exc))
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
        cliente = rg.Cliente(intervalo=intervalo, cancel=self.cancel)
        def trabajo():
            _, parada = analizar_sin_tags(
                self.db, cliente,
                lambda i, n, titulo: self.cola.put(("progreso", i, n, titulo)),
                self.reconsultar.get(),
            )
            _, self.regs = leer_juegos_sin_tags(self.db)
            self.sesion = rg.cargar_sesion(self.db, "_tags_faltantes")
            filas = construir_filas(self.db, self.regs, self.sesion)
            self.informe = self._informe(filas)
            return parada, filas
        self.cancel.clear()
        self._trabajar(trabajo, "analizado")

    def _informe(self, filas):
        carpeta = rg.carpeta_trabajo(self.db)
        carpeta.mkdir(parents=True, exist_ok=True)
        sello = __import__("datetime").datetime.now().strftime("%Y%m%d-%H%M%S")
        ruta = carpeta / f"informe_tags_faltantes_{sello}.csv"
        with ruta.open("w", newline="", encoding="utf-8-sig") as archivo:
            w = csv.writer(archivo)
            w.writerow(["ID", "Código", "Título", "URL", "Tags encontrados", "Tags por agregar", "Estado", "Motivo"])
            for f in filas:
                w.writerow([f["id"], f["codigo"], f["titulo"], f["url"],
                            "; ".join(f["tags"]), "; ".join(f["nuevos"]), f["estado"], f["motivo"]])
        return ruta

    def aplicar(self):
        ids = sorted(self.marcados)
        cantidad = sum(len(self.filas[str(i)]["nuevos"]) for i in ids)
        if not messagebox.askyesno(
            "Aplicar etiquetas",
            f"Se agregarán {cantidad} etiquetas a {len(ids)} juegos.\n"
            "Solo se añadirán tags; no se eliminarán ni modificarán otros campos.\n"
            "Se creará un backup antes de aplicar. ¿Continuar?", parent=self
        ):
            return
        self.aplicando = True
        db, sesion = self.db, self.sesion
        def trabajo():
            res = aplicar_sin_tags(db, sesion, ids)
            _, self.regs = leer_juegos_sin_tags(db)
            self.sesion = rg.cargar_sesion(db, "_tags_faltantes")
            filas = construir_filas(db, self.regs, self.sesion)
            informe = self._informe(filas)
            return res, filas, informe
        self._trabajar(trabajo, "aplicado")

    def _sondear(self):
        try:
            while True:
                msg = self.cola.get_nowait()
                if msg[0] == "progreso":
                    _, actual, total, titulo = msg
                    self.barra.configure(maximum=max(total, 1), value=actual)
                    self.lbl_estado.configure(text=f"{actual}/{total} · {titulo}")
                    continue
                self.ocupado = self.aplicando = False
                if msg[0] == "error":
                    messagebox.showerror("Recuperar tags", str(msg[1]), parent=self)
                    self.lbl_estado.configure(text="Error")
                elif msg[0] == "cargado":
                    self._mostrar(msg[1])
                elif msg[0] == "analizado":
                    parada, filas = msg[1]
                    self._mostrar(filas)
                    self.lbl_estado.configure(text=parada or "Análisis terminado")
                    messagebox.showinfo("Análisis terminado",
                        f"{parada or 'Análisis terminado'}\nLa base de datos no fue modificada.\n"
                        f"Informe CSV: {self.informe}", parent=self)
                elif msg[0] == "aplicado":
                    res, filas, informe = msg[1]
                    self._mostrar(filas)
                    omitidos = "\n".join(f"ID {i}: {m}" for i, m in list(res["omitidos"].items())[:8])
                    messagebox.showinfo("Etiquetas aplicadas",
                        f"Juegos actualizados: {res['juegos_actualizados']}\n"
                        f"Tags creados: {res['tags_creados']}\nTags reutilizados: {res['tags_reutilizados']}\n"
                        f"Asociaciones nuevas: {res['asociaciones']}\n"
                        f"Omitidos: {len(res['omitidos'])}\n{omitidos}\n\n"
                        f"Backup: {res['backup']}\nInforme: {informe}", parent=self)
                self._botones()
                return
        except queue.Empty:
            self.after(100, self._sondear)

    def _mostrar(self, filas):
        self.filas = {str(f["id"]): f for f in filas}
        validos = {f["id"] for f in filas if f["seleccionable"]}
        self.marcados &= validos
        self.tabla.delete(*self.tabla.get_children())
        for f in filas:
            self.tabla.insert("", "end", iid=str(f["id"]), values=self._valores(f))
        self.lbl_resumen.configure(
            text=f"Juegos sin tags y con título utilizable: {len(filas)} · "
                 f"Verificados con tags: {sum(f['seleccionable'] for f in filas)} · "
                 f"Dudosos: {sum(f['estado']=='dudosa' for f in filas)} · "
                 f"No encontrados: {sum(f['estado']=='no_encontrado' for f in filas)}"
        )
        self._botones()

    def _valores(self, f):
        marca = "☑" if f["id"] in self.marcados else ("☐" if f["seleccionable"] else "—")
        return [marca, f["codigo"], f["titulo"], "; ".join(f["tags"]),
                "; ".join(f["nuevos"]), f["estado"], f["motivo"]]

    def _clic(self, ev):
        if self.tabla.identify("region", ev.x, ev.y) == "cell" and self.tabla.identify_column(ev.x) == "#1":
            self._alternar(self.tabla.identify_row(ev.y))

    def _alternar(self, iid):
        f = self.filas.get(iid)
        if not f or not f["seleccionable"] or self.ocupado:
            return
        if f["id"] in self.marcados:
            self.marcados.remove(f["id"])
        else:
            self.marcados.add(f["id"])
        self.tabla.item(iid, values=self._valores(f))
        self._botones()

    def marcar_todas(self):
        if not self.ocupado:
            self.marcados = {f["id"] for f in self.filas.values() if f["seleccionable"]}
            self._mostrar(list(self.filas.values()))

    def desmarcar(self):
        if not self.ocupado:
            self.marcados.clear()
            self._mostrar(list(self.filas.values()))

    def _cerrar(self):
        if self.aplicando:
            messagebox.showinfo("Recuperar tags", "Espera a que termine la transacción.", parent=self)
            return
        self.cancel.set()
        self.destroy()

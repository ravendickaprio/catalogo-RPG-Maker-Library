#!/usr/bin/env python3
"""Detecta y elimina tags asociados exactamente a un juego.

Modo seguro por defecto: solo muestra un informe. Para borrar se requiere --apply
y una confirmación explícita. Antes de borrar crea un backup SQLite consistente.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path


def conectar_ro(db_path: Path) -> sqlite3.Connection:
    uri = db_path.resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True)


def analizar(con: sqlite3.Connection):
    """Lista tags con exactamente una asociación en juego_tags."""
    return con.execute(
        """
        SELECT t.id, t.nombre, jt.juego_id, j.codigo, j.titulo
        FROM tags AS t
        JOIN juego_tags AS jt ON jt.tag_id = t.id
        JOIN juegos AS j ON j.id = jt.juego_id
        WHERE (
            SELECT COUNT(*)
            FROM juego_tags AS cuenta
            WHERE cuenta.tag_id = t.id
        ) = 1
        ORDER BY t.nombre COLLATE NOCASE, t.id
        """
    ).fetchall()


def mostrar(filas):
    if not filas:
        print("No se encontraron tags con exactamente una asociación.")
        return
    print(f"Se encontraron {len(filas)} tags asociados a un solo juego:\n")
    print(f"{'TAG ID':>7}  {'JUEGO ID':>8}  {'CÓDIGO':<18}  TAG / JUEGO")
    print("-" * 100)
    for tag_id, tag, juego_id, codigo, titulo in filas:
        print(f"{tag_id:>7}  {juego_id:>8}  {(codigo or '')[:18]:<18}  {tag}  →  {titulo or '(sin título)'}")


def crear_backup(db_path: Path) -> Path:
    """Usa la API backup de SQLite para incluir un snapshot consistente."""
    sello = datetime.now().strftime("%Y%m%d_%H%M%S")
    destino = db_path.with_name(f"{db_path.stem}_backup_limpieza_tags_{sello}{db_path.suffix}")
    origen = sqlite3.connect(db_path)
    copia = sqlite3.connect(destino)
    try:
        origen.backup(copia)
    finally:
        copia.close()
        origen.close()
    return destino


def eliminar(db_path: Path):
    """Recalcula bajo bloqueo y elimina solo tags cuyo recuento siga siendo 1."""
    backup = crear_backup(db_path)
    con = sqlite3.connect(db_path, timeout=10, isolation_level=None)
    con.execute("PRAGMA foreign_keys=ON")
    try:
        con.execute("BEGIN IMMEDIATE")
        filas = analizar(con)
        if not filas:
            con.execute("COMMIT")
            return backup, 0, 0
        ids = [fila[0] for fila in filas]
        asociaciones = 0
        for tag_id in ids:
            asociaciones += con.execute(
                "DELETE FROM juego_tags WHERE tag_id=? AND "
                "(SELECT COUNT(*) FROM juego_tags WHERE tag_id=?)=1",
                (tag_id, tag_id),
            ).rowcount
        # Elimina exclusivamente los tags que quedaron sin asociaciones.
        eliminados = 0
        for tag_id in ids:
            eliminados += con.execute(
                "DELETE FROM tags WHERE id=? AND NOT EXISTS "
                "(SELECT 1 FROM juego_tags WHERE tag_id=?)",
                (tag_id, tag_id),
            ).rowcount
        con.execute("COMMIT")
        return backup, eliminados, asociaciones
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def main():
    parser = argparse.ArgumentParser(
        description="Analiza y limpia tags que están asociados a exactamente un juego."
    )
    parser.add_argument("db", type=Path, help="Ruta de juegos.db")
    parser.add_argument(
        "--apply", action="store_true",
        help="Ejecuta la eliminación. Sin esta opción solo se muestra una vista previa."
    )
    args = parser.parse_args()
    db_path = args.db.expanduser().resolve()
    if not db_path.is_file():
        parser.error(f"No existe la base de datos: {db_path}")

    try:
        with conectar_ro(db_path) as con:
            # Verifica que el esquema esperado esté presente antes de continuar.
            for tabla in ("tags", "juego_tags", "juegos"):
                existe = con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tabla,)
                ).fetchone()
                if not existe:
                    raise RuntimeError(f"No se encontró la tabla requerida: {tabla}")
            filas = analizar(con)
    except sqlite3.Error as exc:
        print(f"Error al leer la base de datos: {exc}", file=sys.stderr)
        return 2

    print(f"Base de datos: {db_path}\n")
    mostrar(filas)
    if not args.apply:
        print("\nVista previa únicamente: la base de datos no fue modificada.")
        print("Para ejecutar la limpieza, vuelve a correr el script con --apply.")
        return 0

    if not filas:
        print("\nNo hay nada que eliminar.")
        return 0

    print(
        "\nATENCIÓN: se eliminará cada asociación única de juego_tags y, después, "
        "su registro en tags. No se modificarán juegos ni otros campos."
    )
    confirmacion = input('Escribe "ELIMINAR" para continuar: ').strip()
    if confirmacion != "ELIMINAR":
        print("Operación cancelada. No se modificó la base de datos.")
        return 0

    try:
        backup, tags_eliminados, asociaciones = eliminar(db_path)
    except (sqlite3.Error, OSError) as exc:
        print(f"Error; la transacción fue revertida: {exc}", file=sys.stderr)
        return 1

    print("\nLimpieza completada.")
    print(f"Tags eliminados: {tags_eliminados}")
    print(f"Asociaciones eliminadas: {asociaciones}")
    print(f"Backup: {backup}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

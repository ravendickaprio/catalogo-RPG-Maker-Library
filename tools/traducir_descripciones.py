#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Traduce descripciones japonesas en una copia SQLite independiente.

Instalación: python -m pip install deep-translator
Uso: python tools/traducir_descripciones.py --source juegos.db
"""
import argparse
import hashlib
import os
import sqlite3
import sys
import time
from pathlib import Path


def tiene_japones(texto):
    return any("\u3040" <= c <= "\u30ff" or "\u3400" <= c <= "\u4dbf"
               or "\u4e00" <= c <= "\u9fff" or "\uf900" <= c <= "\ufaff"
               for c in texto)


def hash_texto(texto):
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def conectar_solo_lectura(path):
    con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)
    con.execute("PRAGMA query_only=ON")
    return con


def crear_copia(origen, destino):
    if origen.resolve() == destino.resolve():
        raise ValueError("Origen y destino deben ser archivos diferentes.")
    destino.parent.mkdir(parents=True, exist_ok=True)
    if destino.exists():
        return  # Conservar avances para permitir reanudar.
    src = conectar_solo_lectura(origen)
    try:
        dst = sqlite3.connect(destino)
        try:
            src.backup(dst)
            dst.commit()
        finally:
            dst.close()
    finally:
        src.close()


def crear_traductor(proveedor, api_url, api_key):
    if proveedor == "google":
        try:
            from deep_translator import GoogleTranslator
        except ImportError as exc:
            raise RuntimeError(
                "Instala el proveedor con: python -m pip install deep-translator"
            ) from exc
        return "google", GoogleTranslator(source="auto", target="es").translate

    import json
    import urllib.parse
    import urllib.request

    def traducir(texto):
        data = {"q": texto, "source": "ja", "target": "es", "format": "text"}
        if api_key:
            data["api_key"] = api_key
        req = urllib.request.Request(
            api_url.rstrip("/") + "/translate",
            data=urllib.parse.urlencode(data).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        with urllib.request.urlopen(req, timeout=60) as response:
            result = json.loads(response.read().decode("utf-8"))
        value = result.get("translatedText", "")
        if not isinstance(value, str) or not value.strip():
            raise RuntimeError("LibreTranslate devolvió una traducción vacía.")
        return value.strip()

    return "libretranslate", traducir


def ejecutar(args):
    origen = Path(args.source).expanduser().resolve()
    destino = Path(args.output).expanduser().resolve() if args.output else (
        origen.with_name(origen.stem + "_es" + origen.suffix)
    )
    if not origen.is_file():
        raise FileNotFoundError(f"No existe la base original: {origen}")
    crear_copia(origen, destino)

    con = sqlite3.connect(destino, timeout=20)
    try:
        columnas = {r[1] for r in con.execute("PRAGMA table_info(juegos)")}
        if not {"id", "descripcion"}.issubset(columnas):
            raise RuntimeError("La base no tiene juegos.id y juegos.descripcion.")

        con.execute("""
            CREATE TABLE IF NOT EXISTS _traducciones_descripcion (
                juego_id INTEGER PRIMARY KEY,
                hash_origen TEXT NOT NULL,
                descripcion_es TEXT NOT NULL,
                proveedor TEXT NOT NULL,
                traducido_en TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        con.commit()

        filas = con.execute(
            "SELECT id, COALESCE(descripcion,'') FROM juegos "
            "WHERE descripcion IS NOT NULL AND TRIM(descripcion)<>'' ORDER BY id"
        ).fetchall()
        pendientes = []
        for juego_id, descripcion in filas:
            if not tiene_japones(descripcion):
                continue
            digest = hash_texto(descripcion)
            anterior = con.execute(
                "SELECT hash_origen FROM _traducciones_descripcion WHERE juego_id=?",
                (juego_id,),
            ).fetchone()
            if not args.overwrite and anterior and anterior[0] == digest:
                continue
            pendientes.append((juego_id, descripcion, digest))

        if args.limit:
            pendientes = pendientes[:args.limit]
        print(f"Origen: {origen}")
        print(f"Destino: {destino}")
        print(f"Descripciones japonesas pendientes: {len(pendientes)}")
        if args.dry_run or not pendientes:
            return 0

        proveedor, traducir = crear_traductor(args.provider, args.api_url, args.api_key)
        errores = 0
        for i, (juego_id, original, digest) in enumerate(pendientes, 1):
            try:
                resultado = traducir(original)
                if not resultado or not resultado.strip():
                    raise RuntimeError("Traducción vacía.")
                resultado = resultado.strip()
                with con:
                    con.execute("UPDATE juegos SET descripcion=? WHERE id=?",
                                (resultado, juego_id))
                    con.execute("""
                        INSERT INTO _traducciones_descripcion
                            (juego_id,hash_origen,descripcion_es,proveedor)
                        VALUES (?,?,?,?)
                        ON CONFLICT(juego_id) DO UPDATE SET
                            hash_origen=excluded.hash_origen,
                            descripcion_es=excluded.descripcion_es,
                            proveedor=excluded.proveedor,
                            traducido_en=CURRENT_TIMESTAMP
                    """, (juego_id, digest, resultado, proveedor))
                print(f"[{i}/{len(pendientes)}] ID {juego_id}: traducido")
            except Exception as exc:
                errores += 1
                print(f"[{i}/{len(pendientes)}] ID {juego_id}: ERROR: {exc}",
                      file=sys.stderr)
            if i < len(pendientes) and args.delay:
                time.sleep(args.delay)

        print(f"Finalizado. Correctas: {len(pendientes)-errores}; errores: {errores}.")
        print(f"Base traducida: {destino}")
        return 1 if errores else 0
    finally:
        con.close()


def main():
    parser = argparse.ArgumentParser(
        description="Traduce descripciones japonesas al español en otra base SQLite."
    )
    parser.add_argument("--source", required=True, help="Ruta de la DB original.")
    parser.add_argument("--output", help="Ruta de salida; por defecto añade _es al nombre.")
    parser.add_argument("--provider", choices=("google", "libretranslate"), default="google")
    parser.add_argument("--api-url", default="https://libretranslate.com")
    parser.add_argument("--api-key", default=os.environ.get("LIBRETRANSLATE_API_KEY"))
    parser.add_argument("--limit", type=int, default=0, help="Máximo por ejecución; 0 = todos.")
    parser.add_argument("--delay", type=float, default=1.0)
    parser.add_argument("--overwrite", action="store_true", help="Volver a traducir.")
    parser.add_argument("--dry-run", action="store_true", help="Solo contar pendientes.")
    args = parser.parse_args()
    if args.limit < 0 or args.delay < 0:
        parser.error("--limit y --delay no pueden ser negativos.")
    try:
        return ejecutar(args)
    except KeyboardInterrupt:
        print("\nInterrumpido. Las traducciones guardadas se conservaron.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

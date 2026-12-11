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


class LimiteSolicitudesError(RuntimeError):
    """El proveedor está limitando temporalmente las solicitudes."""


def traducir_con_reintentos(traducir, texto, intentos, espera_inicial):
    """Reintenta errores temporales y aplica backoff exponencial ante rate limit."""
    ultimo_error = None
    for intento in range(intentos + 1):
        try:
            return traducir(texto)
        except Exception as exc:
            ultimo_error = exc
            mensaje = str(exc).lower()
            limite = any(x in mensaje for x in (
                "too many requests", "429", "rate limit", "quota",
                "resource exhausted", "too many request"
            ))
            temporal = limite or any(x in mensaje for x in (
                "503", "502", "504", "timeout", "timed out",
                "connection reset", "temporarily unavailable"
            ))
            if not temporal or intento >= intentos:
                if limite:
                    raise LimiteSolicitudesError(
                        f"El proveedor sigue limitando las peticiones tras "
                        f"{intentos + 1} intentos. Espera un tiempo y vuelve a "
                        f"ejecutar el script; las traducciones completadas se conservaron. "
                        f"Detalle: {exc}"
                    ) from exc
                raise
            espera = espera_inicial * (2 ** intento)
            tipo = "límite de solicitudes" if limite else "error temporal"
            print(f"  {tipo}; reintento {intento + 1}/{intentos} en {espera:.0f} s...")
            time.sleep(espera)
    raise ultimo_error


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
        detenida_por_limite = False
        for i, (juego_id, original, digest) in enumerate(pendientes, 1):
            try:
                resultado = traducir_con_reintentos(\n                    traducir, original, args.retries, args.backoff\n                )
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
            except LimiteSolicitudesError as exc:
                errores += 1
                detenida_por_limite = True
                print(f"[{i}/{len(pendientes)}] ID {juego_id}: {exc}", file=sys.stderr)
                print("Se detiene el lote para no seguir enviando peticiones bloqueadas.", file=sys.stderr)
                break
            except Exception as exc:
                errores += 1
                print(f"[{i}/{len(pendientes)}] ID {juego_id}: ERROR: {exc}",\n                      file=sys.stderr)
            if i < len(pendientes) and args.delay:
                time.sleep(args.delay)

        procesadas = i if pendientes else 0
        print(f"Finalizado. Correctas: {procesadas-errores}; errores: {errores}.")
        if detenida_por_limite:
            print("Vuelve a ejecutar el mismo comando más tarde para continuar; no se repetirán las traducciones guardadas.")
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
    parser.add_argument("--delay", type=float, default=3.0,\n                        help="Pausa entre solicitudes (default: 3 segundos).")
    parser.add_argument("--retries", type=int, default=5,\n                        help="Reintentos ante errores temporales (default: 5).")
    parser.add_argument("--backoff", type=float, default=15.0,\n                        help="Espera inicial para reintentos; se duplica en cada intento.")
    parser.add_argument("--overwrite", action="store_true", help="Volver a traducir.")
    parser.add_argument("--dry-run", action="store_true", help="Solo contar pendientes.")
    args = parser.parse_args()
    if args.limit < 0 or args.delay < 0 or args.retries < 0 or args.backoff < 0:
        parser.error("--limit, --delay, --retries y --backoff no pueden ser negativos.")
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

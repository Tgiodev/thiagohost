#!/usr/bin/env python3
"""Distribución pública de solo lectura: manifiesto + archivos del modpack.

Es lo ÚNICO que se expone a Internet por el túnel de Cloudflare. Sirve
exclusivamente lo que hay dentro de DIST_ROOT (por defecto /opt/minecraft/publico).
No conoce el panel, la consola, los mundos ni el resto del servidor.

Rutas:
  GET /manifest.json     lista de archivos con tamaño y sha256
  GET /files/<ruta>      descarga de un archivo listado en el manifiesto
  GET /salud             responde "ok" (para comprobar que está vivo)
Cualquier otra ruta o método responde vacío con 404/405.
"""
import hashlib, json, os, sys, threading, time
from pathlib import Path
from urllib.parse import quote

from flask import Flask, Response, abort, request, send_file
from werkzeug.exceptions import HTTPException

ROOT = Path(os.environ.get("DIST_ROOT", "/opt/minecraft/publico")).resolve()
HOST = os.environ.get("DIST_HOST", "127.0.0.1")
PORT = int(os.environ.get("DIST_PORT", "8081"))
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")

# Lista blanca: solo estas carpetas y solo estas extensiones salen al exterior.
DIRS = ("mods", "config", "defaultconfigs", "resourcepacks", "shaderpacks")
EXTS = {".jar", ".zip", ".json", ".json5", ".toml", ".cfg", ".properties", ".txt", ".snbt", ".yaml", ".yml"}
INFO_KEYS = ("name", "minecraft", "loader", "loader_version", "java")

app = Flask(__name__)
app.url_map.strict_slashes = False


def allowed(rel: Path) -> bool:
    return (
        len(rel.parts) >= 2
        and rel.parts[0] in DIRS
        and not any(part.startswith(".") for part in rel.parts)
        and rel.suffix.lower() in EXTS
    )


# ---------- Manifiesto (con caché de hashes por mtime/tamaño) ----------
_hashes: dict = {}
_manifest = {"at": 0.0, "data": None}
_lock = threading.Lock()


def sha256(path: str, st) -> str:
    key = (path, st.st_mtime_ns, st.st_size)
    h = _hashes.get(key)
    if h is None:
        d = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                d.update(chunk)
        h = _hashes[key] = d.hexdigest()
    return h


def build_manifest() -> dict:
    files, seen = [], set()
    for d in DIRS:
        base = ROOT / d
        if base.is_symlink() or not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames[:] = sorted(x for x in dirnames if not x.startswith("."))
            for fn in sorted(filenames):
                p = Path(dirpath) / fn
                rel = p.relative_to(ROOT)
                if p.is_symlink() or not allowed(rel):
                    continue
                st = p.stat()
                key = (str(p), st.st_mtime_ns, st.st_size)
                seen.add(key)
                posix = rel.as_posix()
                files.append({
                    "path": posix,
                    "size": st.st_size,
                    "sha256": sha256(str(p), st),
                    "url": f"{PUBLIC_URL}/files/{quote(posix)}",
                })
    for k in [k for k in _hashes if k not in seen]:
        del _hashes[k]

    info = {}
    try:
        raw = json.loads((ROOT / "instancia.json").read_text())
        info = {k: raw[k] for k in INFO_KEYS if k in raw}
    except (OSError, ValueError):
        pass

    digest = hashlib.sha256("\n".join(f"{f['path']}:{f['sha256']}" for f in files).encode()).hexdigest()[:16]
    return {"schema": 1, **info, "version": digest, "generated": int(time.time()), "files": files}


def manifest() -> dict:
    with _lock:
        if _manifest["data"] is None or time.time() - _manifest["at"] > 5:
            _manifest["data"], _manifest["at"] = build_manifest(), time.time()
        return _manifest["data"]


# ---------- Rutas ----------
@app.get("/manifest.json")
def get_manifest():
    return Response(json.dumps(manifest(), ensure_ascii=False), mimetype="application/json",
                    headers={"Cache-Control": "no-cache"})


@app.get("/files/<path:rel>")
def get_file(rel):
    try:
        rp = Path(rel)
        if rp.is_absolute() or ".." in rp.parts or not allowed(rp):
            abort(404)
        p = ROOT / rp
        real = p.resolve(strict=True)
        if p.is_symlink() or not real.is_file() or ROOT not in real.parents:
            abort(404)
    except HTTPException:
        raise
    except (OSError, ValueError):
        abort(404)
    return send_file(real, as_attachment=True, download_name=rp.name, conditional=True, max_age=0)


@app.get("/salud")
def health():
    return Response("ok", mimetype="text/plain")


@app.errorhandler(HTTPException)
def empty_error(e):
    return Response("", e.code)


@app.after_request
def headers(r):
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers.pop("Server", None)
    return r


def main():
    # Seguro por diseño: solo escucha en la propia máquina (cloudflared se conecta ahí).
    if HOST not in ("127.0.0.1", "::1", "localhost"):
        sys.exit("DIST_HOST debe ser 127.0.0.1: este servicio solo se publica a través del túnel.")
    if not ROOT.is_dir():
        sys.exit(f"No existe {ROOT}")
    try:
        from waitress import serve
        serve(app, host=HOST, port=PORT, threads=8, connection_limit=200,
              channel_timeout=60, max_request_body_size=1024, ident="mcdist")
    except ImportError:
        from werkzeug.serving import run_simple
        run_simple(HOST, PORT, app, threaded=True)


if __name__ == "__main__":
    main()

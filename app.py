#!/usr/bin/env python3
"""Panel web para el server de Minecraft (systemd: minecraft@survival)."""
import hashlib, hmac, json, os, re, shutil, subprocess, threading, time, urllib.parse, urllib.request, zipfile
from concurrent.futures import ThreadPoolExecutor
from collections import deque
from pathlib import Path, PurePosixPath
from flask import Flask, Response, jsonify, request, send_from_directory
from werkzeug.utils import secure_filename

NAME = "survival"
ROOT = Path("/opt/minecraft") / NAME
FIFO = f"/run/minecraft/{NAME}.stdin"
UNIT = f"minecraft@{NAME}"
CFG = ROOT / "loader.json"
LOADERS = ("vanilla", "fabric", "forge", "neoforge", "paper", "purpur")
MR_LOADERS = {"fabric": ["fabric"], "forge": ["forge"], "neoforge": ["neoforge"],
              "paper": ["paper", "spigot", "bukkit"], "purpur": ["purpur", "paper", "spigot", "bukkit"]}


def cfg():
    try:
        d = json.loads(CFG.read_text())
        return d["loader"], d["mc"]
    except (OSError, ValueError, KeyError):
        return "fabric", "1.21.1"  # valores originales del panel


def mods_dir():
    d = ROOT / ("plugins" if cfg()[0] in ("paper", "purpur") else "mods")
    d.mkdir(exist_ok=True)
    return d
PASSWORD = os.environ["PANEL_PASSWORD"]

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024


@app.before_request
def auth():
    a = request.authorization
    if not a or not hmac.compare_digest((a.password or "").encode(), PASSWORD.encode()):
        return Response("Acceso restringido", 401, {"WWW-Authenticate": 'Basic realm="Panel"'})
    # Evita que otra web mande acciones con tu sesión
    if request.method != "GET" and request.headers.get("X-Panel") != "1":
        return "Petición rechazada", 403


def active():
    return subprocess.run(["systemctl", "is-active", UNIT], capture_output=True, text=True).stdout.strip()


def mod_path(name):
    p = mods_dir() / Path(name).name
    if not p.is_file() or not p.name.endswith((".jar", ".jar.disabled")):
        raise ValueError("Mod no encontrado")
    return p


@app.errorhandler(ValueError)
@app.errorhandler(OSError)
def failed(e):
    return jsonify(error=str(e)), 400


@app.get("/api/status")
def status():
    log = ROOT / "logs" / "latest.log"
    text = ""
    if log.exists():
        with log.open("rb") as f:
            f.seek(max(0, log.stat().st_size - 12000))
            text = f.read().decode("utf-8", "replace")
    mem = dict(l.split(":", 1) for l in open("/proc/meminfo"))
    kb = lambda k: int(mem[k].split()[0])
    disk = shutil.disk_usage(ROOT)
    mods = sorted(p.name for p in mods_dir().iterdir() if p.name.endswith((".jar", ".jar.disabled")))
    text = "\n".join(l for l in text.splitlines() if not NOISE.search(l))
    return jsonify(state=active(), log=text, mods=mods,
                   ram=f"{(kb('MemTotal') - kb('MemAvailable')) / 1048576:.1f} de {kb('MemTotal') / 1048576:.1f} GB",
                   disk=f"{disk.free / 1e9:.0f} GB libres")


@app.post("/api/power/<action>")
def power(action):
    if action not in ("start", "stop", "restart"):
        raise ValueError("Acción inválida")
    r = subprocess.run(["sudo", "-n", "/usr/bin/systemctl", action, UNIT], capture_output=True, text=True)
    if r.returncode:
        raise ValueError(r.stderr.strip())
    return jsonify(ok=True)


@app.post("/api/command")
def command():
    cmd = request.json["cmd"].strip().lstrip("/")
    if not cmd or "\n" in cmd:
        raise ValueError("Escribe un solo comando")
    if active() != "active":
        raise ValueError("El server está apagado")
    fd = os.open(FIFO, os.O_WRONLY | os.O_NONBLOCK)
    try:
        os.write(fd, (cmd + "\n").encode())
    finally:
        os.close(fd)
    return jsonify(ok=True)


@app.post("/api/mods")
def upload():
    for f in request.files.getlist("files"):
        name = secure_filename(f.filename)
        if not name.endswith(".jar"):
            raise ValueError("Solo archivos .jar")
        f.save(mods_dir() / name)
    return jsonify(ok=True)


@app.post("/api/mods/<name>/toggle")
def toggle(name):
    p = mod_path(name)
    new = p.name.removesuffix(".disabled") if p.name.endswith(".disabled") else p.name + ".disabled"
    p.rename(mods_dir() / new)
    return jsonify(ok=True)


@app.delete("/api/mods/<name>")
def delete(name):
    mod_path(name).unlink()
    return jsonify(ok=True)


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "mcpanel/1.0 (self-hosted minecraft panel)"})
    return urllib.request.urlopen(req, timeout=30)


@app.post("/api/modrinth")
def modrinth():
    pending, seen, added = [request.json["slug"].strip()], set(), []
    LOADER, MC = cfg()
    if LOADER == "vanilla":
        raise ValueError("Vanilla no admite mods: cambia a Fabric, Forge, NeoForge, Paper o Purpur")
    query = urllib.parse.urlencode({"loaders": json.dumps(MR_LOADERS[LOADER]), "game_versions": json.dumps([MC])})
    while pending:
        project = pending.pop()
        if project in seen:
            continue
        seen.add(project)
        with fetch(f"https://api.modrinth.com/v2/project/{urllib.parse.quote(project, safe='')}/version?{query}") as r:
            versions = json.load(r)
        if not versions:
            raise ValueError(f"{project} no tiene versión para {LOADER} {MC}")
        v = versions[0]
        file = next((f for f in v["files"] if f["primary"]), v["files"][0])
        name = secure_filename(file["filename"])
        if not (mods_dir() / name).exists():
            with fetch(file["url"]) as r, open(mods_dir() / name, "wb") as out:
                shutil.copyfileobj(r, out)
            added.append(name)
        pending += [d["project_id"] for d in v["dependencies"]
                    if d["dependency_type"] == "required" and d["project_id"]]
    return jsonify(added=added)


@app.route("/api/properties", methods=["GET", "PUT"])
def properties():
    p = ROOT / "server.properties"
    if request.method == "PUT":
        shutil.copy(p, p.with_suffix(".properties.bak"))
        p.write_text(request.json["text"])
    return jsonify(text=p.read_text())


HIST = deque(maxlen=120)  # 10 minutos, una muestra cada 5 s
NOISE = re.compile(r"Average time per tick|Target tick rate|Percentiles:|The game is (running|frozen|sprinting)|players online:")


def send(cmd):
    fd = os.open(FIFO, os.O_WRONLY | os.O_NONBLOCK)
    try:
        os.write(fd, (cmd + "\n").encode())
    finally:
        os.close(fd)


def tail(size=30000):
    log = ROOT / "logs" / "latest.log"
    if not log.exists():
        return ""
    with log.open("rb") as f:
        f.seek(max(0, log.stat().st_size - size))
        return f.read().decode("utf-8", "replace")


def cpu_times():
    v = [int(x) for x in open("/proc/stat").readline().split()[1:9]]
    return sum(v), v[3] + v[4]


def proc_info():
    out = subprocess.run(["systemctl", "show", UNIT, "-p", "MainPID", "--value"], capture_output=True, text=True).stdout
    pid = int(out or 0)
    if not pid:
        return 0, 0, 0, 0
    st = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    hz = os.sysconf("SC_CLK_TCK")
    used = (int(st[11]) + int(st[12])) / hz
    up = float(open("/proc/uptime").read().split()[0]) - int(st[19]) / hz
    rss = int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    return pid, used, up, rss / 2**30


def temperature():
    temps = []
    for f in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
        try:
            temps.append(int(f.read_text()) / 1000)
        except (OSError, ValueError):
            pass
    return max(temps, default=None)


def sampler():
    last_total, last_idle = cpu_times()
    last_pid, last_used, last_t, n = 0, 0, time.monotonic(), 0
    while True:
        time.sleep(5)
        try:
            total, idle = cpu_times()
            cpu = 100 * (1 - (idle - last_idle) / max(1, total - last_total))
            last_total, last_idle = total, idle
            pid, used, up, rss = proc_info()
            now = time.monotonic()
            mc = 100 * (used - last_used) / (now - last_t) / os.cpu_count() if pid and pid == last_pid else 0
            last_pid, last_used, last_t = pid, used, now
            mspt = players = None
            text = tail()
            if pid and "Done (" in (ROOT / "logs" / "latest.log").read_text(errors="replace"):
                if n % 3 == 0:  # cada 15 s
                    send("tick query")
                    send("list")
                    time.sleep(1)
                    text = tail()
                ticks = re.findall(r"Average time per tick: ([\d.]+)", text)
                lists = re.findall(r"There are (\d+) of a max of (\d+) players online: ?(.*)", text)
                mspt = float(ticks[-1]) if ticks else None
                players = lists[-1] if lists else None
            n += 1
            net = [l.split(':')[1].split() for l in open('/proc/net/dev').readlines()[2:] if l.split(':')[0].strip() != 'lo']
            HIST.append(dict(rx=sum(int(x[0]) for x in net), tx=sum(int(x[8]) for x in net), cpu=round(cpu, 1), mc=round(mc, 1), rss=round(rss, 2), up=int(up),
                             mspt=mspt, players=players, temp=temperature()))
        except Exception as e:
            app.logger.warning("Sin muestra: %s", e)


@app.get("/api/players")
def players():
    def names(file):
        f = ROOT / file
        return [x["name"] for x in json.loads(f.read_text() or "[]")] if f.exists() else []
    return jsonify(ops=names("ops.json"), whitelist=names("whitelist.json"), banned=names("banned-players.json"))


def read(path, default=""):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return default


@app.get("/api/pc")
def pc():
    temps, fans = [], []
    for hw in Path("/sys/class/hwmon").glob("hwmon*"):
        chip = read(hw / "name", hw.name)
        for f in sorted(hw.glob("temp*_input")):
            base = str(f)[:-6]
            raw = read(f)
            if not raw:
                continue
            limit, real = 90, False
            for kind in ("_max", "_crit"):
                v = int(read(base + kind, "0")) / 1000
                if 40 <= v <= 125:
                    limit, real = v, True
                    break
            temps.append(dict(name=f"{chip} · {read(base + '_label', f.name[:-6])}",
                              temp=int(raw) / 1000, limit=limit, real=real))
        fans += [dict(name=f"{chip} · {f.name[:-6]}", rpm=int(read(f, "0"))) for f in hw.glob("fan*_input")]
    r = subprocess.run(["systemctl", "is-enabled", "suspend.target"], capture_output=True, text=True)
    return jsonify(temps=temps, fans=fans, awake=r.stdout.strip() == "masked")


FILES = Path("/opt/minecraft/nube")
IMAGES = (".png", ".jpg", ".jpeg", ".gif", ".webp")


@app.route("/api/files", methods=["GET", "POST"])
def files():
    FILES.mkdir(exist_ok=True)
    if request.method == "POST":
        if shutil.disk_usage(FILES).free - (request.content_length or 0) < 5e9:
            raise ValueError("Queda poco espacio en disco")
        for f in request.files.getlist("files"):
            name = secure_filename(f.filename) or "archivo"
            target, n = FILES / name, 1
            while target.exists():
                target = FILES / f"{Path(name).stem}_{n}{Path(name).suffix}"
                n += 1
            f.save(target)
    items = sorted((x for x in FILES.iterdir() if x.is_file()), key=lambda x: x.stat().st_mtime, reverse=True)
    return jsonify(files=[dict(name=x.name, size=x.stat().st_size, image=x.suffix.lower() in IMAGES) for x in items])


@app.route("/files/<name>")
def get_file(name):
    # Solo las imágenes se abren en el navegador; lo demás se descarga
    inline = name.lower().endswith(IMAGES) and not request.args.get("dl")
    r = send_from_directory(FILES, name, as_attachment=not inline)
    r.headers["X-Content-Type-Options"] = "nosniff"
    return r


@app.delete("/api/files/<name>")
def delete_file(name):
    (FILES / Path(name).name).unlink()
    return jsonify(ok=True)


@app.get("/api/stats")
def stats():
    return jsonify(history=list(HIST))


@app.get("/")
def index():
    return (Path(__file__).parent / "index.html").read_text()


# ---------- Tareas en segundo plano ----------
JOBS, JOB_LOCK, CACHE = {}, threading.Lock(), {}


def start_job(kind, title, fn):
    with JOB_LOCK:
        if any(j["state"] == "running" for j in JOBS.values()):
            raise ValueError("Hay otra tarea en curso; espera a que termine")
        job = dict(id=str(time.time_ns()), kind=kind, title=title, state="running", msg="Iniciando…", done=0, total=0)
        JOBS[job["id"]] = job
        for k in sorted(JOBS)[:-8]:
            del JOBS[k]

    def run():
        try:
            fn(job)
            job.update(state="done", msg="Listo")
        except Exception as e:
            app.logger.warning("Tarea %s falló: %s", kind, e)
            job.update(state="error", msg=str(e)[:300])
    threading.Thread(target=run, daemon=True).start()


@app.get("/api/jobs")
def jobs():
    return jsonify(jobs=sorted(JOBS.values(), key=lambda j: j["id"], reverse=True))


def get_json(url):
    with fetch(url) as r:
        return json.load(r)


def cached(key, fn, ttl=600):
    t, v = CACHE.get(key, (0, None))
    if v is None or time.time() - t > ttl:
        v = fn()
        CACHE[key] = (time.time(), v)
    return v


def download(url, dest, algo=None, digest=None):
    h = hashlib.new(algo) if algo else None
    dest = Path(dest)
    part = dest.with_name(dest.name + ".part")  # no pisa el archivo bueno hasta terminar
    try:
        with fetch(url) as r, open(part, "wb") as out:
            for chunk in iter(lambda: r.read(1 << 16), b""):
                out.write(chunk)
                if h:
                    h.update(chunk)
        if h and h.hexdigest() != digest:
            raise ValueError("La descarga está corrupta (el hash no coincide)")
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)


# ---------- Cambio de versión y loader ----------
MOJANG = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
FORGE_PROMOS = "https://files.minecraftforge.net/net/minecraftforge/forge/promotions_slim.json"
FORGE_MAVEN = "https://maven.minecraftforge.net/net/minecraftforge/forge"
NEO_API = "https://maven.neoforged.net/api/maven/versions/releases/net/neoforged/neoforge"
NEO_MAVEN = "https://maven.neoforged.net/releases/net/neoforged/neoforge"
RELEASE = re.compile(r"\d+(\.\d+)+")
LAUNCHER_DROPIN = Path("/etc/systemd/system/minecraft@.service.d/panel-launcher.conf")


def vkey(s):
    return [int(x) for x in re.findall(r"\d+", s)]


def neo_mc(v):
    a, b = (v.split(".") + ["0"])[:2]
    return (f"1.{a}" if b == "0" else f"1.{a}.{b}") if int(a) < 26 else f"{a}.{b}"


def neo_pick(mc):
    p = mc.split(".")
    p = p[1:] if p[0] == "1" else p
    prefix = ".".join((p + ["0"])[:2]) + "."
    cands = [v for v in get_json(NEO_API)["versions"] if v.startswith(prefix)]
    if not cands:
        raise ValueError(f"No hay NeoForge para {mc}")
    return max([v for v in cands if re.fullmatch(r"[\d.]+", v)] or cands, key=vkey)


def forge_slug(mc):
    promos = get_json(FORGE_PROMOS)["promos"]
    v = promos.get(f"{mc}-recommended") or promos.get(f"{mc}-latest")
    if not v:
        raise ValueError(f"No hay Forge para {mc}")
    return f"{mc}-{v}"


VERSION_LISTS = {
    "vanilla": lambda: [v["id"] for v in get_json(MOJANG)["versions"] if v["type"] == "release"],
    "fabric": lambda: [v["version"] for v in get_json("https://meta.fabricmc.net/v2/versions/game") if v["stable"]],
    "paper": lambda: [v for g in get_json("https://fill.papermc.io/v3/projects/paper")["versions"].values()
                      for v in g if RELEASE.fullmatch(v)],
    "purpur": lambda: [v for v in get_json("https://api.purpurmc.org/v2/purpur")["versions"] if RELEASE.fullmatch(v)],
    "forge": lambda: [k.rsplit("-", 1)[0] for k in get_json(FORGE_PROMOS)["promos"]
                      if RELEASE.fullmatch(k.rsplit("-", 1)[0]) and vkey(k.rsplit("-", 1)[0]) >= [1, 17]],
    "neoforge": lambda: [neo_mc(v) for v in get_json(NEO_API)["versions"] if v.split(".")[0].isdigit()],
}


@app.get("/api/version")
def version_info():
    loader, mc = cfg()
    return jsonify(loader=loader, mc=mc, state=active(), loaders=LOADERS, launcher_ok=LAUNCHER_DROPIN.exists())


@app.get("/api/version/<loader>")
def version_list(loader):
    if loader not in VERSION_LISTS:
        raise ValueError("Loader inválido")
    return jsonify(versions=sorted(set(cached(loader, VERSION_LISTS[loader])), key=vkey, reverse=True)[:60])


def jar_source(loader, mc):
    # Devuelve (url, algoritmo, hash) del jar del server
    if loader == "vanilla":
        v = next((x for x in get_json(MOJANG)["versions"] if x["id"] == mc), None)
        if not v:
            raise ValueError(f"Vanilla {mc} no existe")
        d = get_json(v["url"])["downloads"]["server"]
        return d["url"], "sha1", d["sha1"]
    if loader == "paper":
        for b in get_json(f"https://fill.papermc.io/v3/projects/paper/versions/{mc}/builds"):
            if b["channel"] in ("STABLE", "RECOMMENDED"):
                d = b["downloads"]["server:default"]
                return d["url"], "sha256", d["checksums"]["sha256"]
        raise ValueError(f"Paper {mc} no tiene una build estable todavía")
    if loader == "purpur":
        if mc not in get_json("https://api.purpurmc.org/v2/purpur")["versions"]:
            raise ValueError(f"Purpur {mc} no existe")
        return f"https://api.purpurmc.org/v2/purpur/{mc}/latest/download", None, None
    # fabric
    loaders = [x["loader"]["version"] for x in get_json(f"https://meta.fabricmc.net/v2/versions/loader/{mc}") if x["loader"]["stable"]]
    installers = [x["version"] for x in get_json("https://meta.fabricmc.net/v2/versions/installer") if x["stable"]]
    if not loaders or not installers:
        raise ValueError(f"Fabric {mc} no existe")
    return f"https://meta.fabricmc.net/v2/versions/loader/{mc}/{loaders[0]}/{installers[0]}/server/jar", None, None


def swap_mods(old, new):
    # Guarda los mods de la versión anterior y recupera los de la nueva si ya existían
    if old == new:
        return
    base = ROOT / "mods_guardados"
    base.mkdir(exist_ok=True)
    for d in (ROOT / "mods", ROOT / "plugins"):
        if d.is_dir() and any(d.iterdir()):
            dest = base / f"{old[0]}-{old[1]}-{d.name}"
            if dest.exists():
                dest = base / f"{dest.name}-{int(time.time())}"
            shutil.move(str(d), dest)
    target = ROOT / ("plugins" if new[0] in ("paper", "purpur") else "mods")
    saved = base / f"{new[0]}-{new[1]}-{target.name}"
    if saved.is_dir():
        shutil.move(str(saved), target)
    target.mkdir(exist_ok=True)


def do_switch(job, loader, mc, clean=False):
    old = cfg()
    jar = None
    if loader in ("forge", "neoforge"):
        java = shutil.which("java")
        if not java:
            raise ValueError("No se encontró Java en el sistema")
        if loader == "forge":
            slug = forge_slug(mc)
            url = f"{FORGE_MAVEN}/{slug}/forge-{slug}-installer.jar"
            args = f"libraries/net/minecraftforge/forge/{slug}/unix_args.txt"
        else:
            slug = neo_pick(mc)
            url = f"{NEO_MAVEN}/{slug}/neoforge-{slug}-installer.jar"
            args = f"libraries/net/neoforged/neoforge/{slug}/unix_args.txt"
        installer = ROOT / ".installer.jar"
        job["msg"] = "Descargando el instalador…"
        download(url, installer)
        job["msg"] = "Instalando (puede tardar unos minutos)…"
        try:
            r = subprocess.run([java, "-jar", str(installer), "--installServer"], cwd=ROOT,
                               capture_output=True, text=True, timeout=1500)
        finally:
            installer.unlink(missing_ok=True)
        if r.returncode or not (ROOT / args).exists():
            raise ValueError("Falló el instalador: " + (r.stdout + r.stderr)[-300:])
        tail = "@" + args
    else:
        url, algo, digest = jar_source(loader, mc)
        jar = f"server-{loader}-{mc}.jar"
        job["msg"] = "Descargando el server…"
        download(url, ROOT / jar, algo, digest)
        tail = "-jar " + jar
    job["msg"] = "Aplicando el cambio…"
    swap_mods(old, (loader, mc))
    if clean:  # reinstalación limpia: mods, plugins y configs van a mods_guardados/ (el mundo NO se toca)
        backup = ROOT / "mods_guardados" / f"reinstalacion-{loader}-{mc}-{int(time.time())}"
        for d in ("mods", "plugins", "config", "defaultconfigs", "kubejs", "scripts"):
            if (ROOT / d).exists():
                backup.mkdir(parents=True, exist_ok=True)
                shutil.move(str(ROOT / d), backup / d)
        (ROOT / ("plugins" if loader in ("paper", "purpur") else "mods")).mkdir(exist_ok=True)
    if not (ROOT / "jvm.args").exists():
        (ROOT / "jvm.args").write_text("-Xms2G -Xmx4G\n")
    sh = ROOT / "start.sh"
    sh.write_text(f'#!/bin/bash\ncd "$(dirname "$0")"\nexec java $(cat jvm.args) {tail} nogui "$@"\n')
    sh.chmod(0o755)
    CFG.write_text(json.dumps(dict(loader=loader, mc=mc)))
    for f in ROOT.glob("server-*.jar"):
        if f.name != jar:
            f.unlink()


@app.post("/api/version")
def switch_version():
    loader, mc = request.json["loader"], request.json["mc"].strip()
    reinstall, clean = bool(request.json.get("reinstall")), bool(request.json.get("clean"))
    if loader not in LOADERS:
        raise ValueError("Loader inválido")
    if not re.fullmatch(r"[0-9][0-9A-Za-z.\-]{0,24}", mc):
        raise ValueError("Versión inválida")
    if not LAUNCHER_DROPIN.exists():
        raise ValueError("Falta el lanzador del panel: ejecuta instalar.sh y acepta usarlo")
    if active() not in ("inactive", "failed"):
        raise ValueError("Apaga el server antes de cambiar de versión")
    if shutil.disk_usage(ROOT).free < 3e9:
        raise ValueError("Queda poco espacio en disco")
    if (loader, mc) == cfg() and not reinstall:
        raise ValueError("Ya estás en esa versión; usa Reinstalar")
    start_job("switch", f"{loader} {mc}", lambda j: do_switch(j, loader, mc, clean))
    return jsonify(ok=True)


# ---------- Modpacks → .zip descargable ----------
PACKS = Path("/opt/minecraft/modpacks")
PACK_HOSTS = ("cdn.modrinth.com", "github.com", "raw.githubusercontent.com", "gitlab.com")


def safe_rel(p):
    q = PurePosixPath(p.replace("\\", "/"))
    if q.is_absolute() or ".." in q.parts or not q.parts:
        raise ValueError("Ruta insegura dentro del modpack: " + p)
    return str(q)


def pack_file(f):
    url = f["downloads"][0]
    u = urllib.parse.urlparse(url)
    if u.scheme != "https" or u.hostname not in PACK_HOSTS:
        raise ValueError("Origen de descarga no permitido: " + str(u.hostname))
    for i in range(3):
        try:
            with fetch(url) as r:
                data = r.read()
            break
        except OSError:
            if i == 2:
                raise
            time.sleep(1 + i)
    if hashlib.sha512(data).hexdigest() != f["hashes"]["sha512"]:
        raise ValueError("Hash inválido en " + f["path"])
    return data


PACK_DIRS = ("mods", "config", "defaultconfigs", "kubejs", "scripts")  # lo único que un modpack puede tocar en el server


def server_off():
    if active() not in ("inactive", "failed"):
        raise ValueError("Apaga el server antes de instalar un modpack")


def install_pack(job, z, idx, client_zip, project):
    # Primero se arma todo aparte; el server solo se toca si no falló ninguna descarga
    stage = ROOT / ".pack_nuevo"
    shutil.rmtree(stage, ignore_errors=True)

    def put(rel, data):
        if PurePosixPath(rel).parts[0] in PACK_DIRS:
            (stage / rel).parent.mkdir(parents=True, exist_ok=True)
            (stage / rel).write_bytes(data)

    try:
        files = [f for f in idx["files"] if f.get("env", {}).get("server") != "unsupported"]
        job.update(done=0, total=len(files))
        with zipfile.ZipFile(client_zip) as cz:
            have = set(cz.namelist())
            for f in files:
                job["msg"] = f"Instalando en el server ({job['done']}/{len(files)})"
                rel = safe_rel(f["path"])
                data = cz.read(rel) if rel in have else None
                if data is None or hashlib.sha512(data).hexdigest() != f["hashes"]["sha512"]:
                    data = pack_file(f)  # solo server: no venía en el zip del cliente
                put(rel, data)
                job["done"] += 1
        for pre in ("overrides/", "server-overrides/"):  # server-overrides pisa a overrides
            for info in z.infolist():
                if info.filename.startswith(pre) and not info.is_dir():
                    put(safe_rel(info.filename[len(pre):]), z.read(info))

        server_off()
        backup = ROOT / "mods_guardados" / f"antes-de-{secure_filename(project)}-{int(time.time())}"
        backup.mkdir(parents=True)
        if (ROOT / "mods").is_dir():
            shutil.move(str(ROOT / "mods"), backup / "mods")
        (ROOT / "mods").mkdir()
        for src in [p for p in stage.rglob("*") if p.is_file()]:
            rel = src.relative_to(stage)
            dest = ROOT / rel
            if dest.is_file():  # guarda la config que se va a pisar
                (backup / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dest, backup / rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            src.replace(dest)
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def build_pack(job, project, loader, mc, install=False):
    q = urllib.parse.urlencode({"loaders": json.dumps(MR_LOADERS.get(loader, [loader])), "game_versions": json.dumps([mc])})
    versions = get_json(f"https://api.modrinth.com/v2/project/{urllib.parse.quote(project, safe='')}/version?{q}")
    v = next((x for x in versions if any(f["filename"].endswith(".mrpack") for f in x["files"])), None)
    if not v:
        raise ValueError(f"{project} no tiene versión para {loader} {mc}")
    mf = next(f for f in v["files"] if f["filename"].endswith(".mrpack"))
    PACKS.mkdir(exist_ok=True)
    tmp, part = PACKS / f".{job['id']}.mrpack", PACKS / f".{job['id']}.part"
    final = PACKS / secure_filename(f"{project}-{v['version_number']}-{loader}-{mc}.zip")
    try:
        job["msg"] = "Descargando el modpack…"
        download(mf["url"], tmp, "sha512", mf["hashes"]["sha512"])
        with zipfile.ZipFile(tmp) as z, zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as zo:
            idx = json.loads(z.read("modrinth.index.json"))
            files = [f for f in idx["files"] if f.get("env", {}).get("client") != "unsupported"]
            job["total"] = len(files)
            for i in range(0, len(files), 8):
                batch = files[i:i + 8]
                job["msg"] = f"Descargando mods ({job['done']}/{len(files)})"
                with ThreadPoolExecutor(8) as ex:
                    datas = list(ex.map(pack_file, batch))
                for f, d in zip(batch, datas):
                    zo.writestr(safe_rel(f["path"]), d)
                    job["done"] += 1
            extra = {}
            for pre in ("overrides/", "client-overrides/"):  # client-overrides pisa a overrides
                for info in z.infolist():
                    if info.filename.startswith(pre) and not info.is_dir():
                        extra[safe_rel(info.filename[len(pre):])] = z.read(info)
            for rel, data in extra.items():
                zo.writestr(rel, data)
            zo.writestr("LEEME.txt", f"{idx.get('name', project)} {idx.get('versionId', '')}\n"
                        f"Requiere: {json.dumps(idx.get('dependencies', {}))}\n"
                        "Instala el loader indicado y extrae este zip en la carpeta de tu instancia.\n")
        part.replace(final)
        if install:
            with zipfile.ZipFile(tmp) as z:
                install_pack(job, z, idx, final, project)
    finally:
        tmp.unlink(missing_ok=True)
        part.unlink(missing_ok=True)


@app.post("/api/modpacks")
def modpack_create():
    b = request.json
    project, loader, mc = b["slug"].strip(), b["loader"], b["mc"].strip()
    if not re.fullmatch(r"[\w.\-]{1,64}", project) or not re.fullmatch(r"[a-z]{3,10}", loader) \
            or not re.fullmatch(r"[0-9][0-9A-Za-z.\-]{0,24}", mc):
        raise ValueError("Datos inválidos")
    if shutil.disk_usage(ROOT).free < 3e9:
        raise ValueError("Queda poco espacio en disco")
    install = bool(b.get("install"))
    if install:
        if (loader, mc) != cfg() or loader in ("vanilla", "paper", "purpur"):
            raise ValueError("El modpack no es compatible con el loader o la versión del server")
        server_off()
    start_job("modpack", project, lambda j: build_pack(j, project, loader, mc, install))
    return jsonify(ok=True)


@app.get("/api/modpacks")
def modpack_list():
    PACKS.mkdir(exist_ok=True)
    items = sorted(PACKS.glob("*.zip"), key=lambda x: x.stat().st_mtime, reverse=True)
    return jsonify(packs=[dict(name=x.name, size=x.stat().st_size) for x in items])


@app.get("/api/modpacks/<name>/download")
def modpack_download(name):
    return send_from_directory(PACKS, name, as_attachment=True)


@app.delete("/api/modpacks/<name>")
def modpack_delete(name):
    (PACKS / Path(name).name).unlink()
    return jsonify(ok=True)


if __name__ == "__main__":
    threading.Thread(target=sampler, daemon=True).start()
    app.run(host="0.0.0.0", port=8080, threaded=True)
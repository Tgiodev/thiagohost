#!/usr/bin/env python3
"""Panel web para el server de Minecraft (systemd: minecraft@survival)."""
import hmac, json, os, re, shutil, subprocess, threading, time, urllib.parse, urllib.request
from collections import deque
from pathlib import Path
from flask import Flask, Response, jsonify, request, send_from_directory
from werkzeug.utils import secure_filename

NAME = "survival"
ROOT = Path("/opt/minecraft") / NAME
MODS = ROOT / "mods"
FIFO = f"/run/minecraft/{NAME}.stdin"
UNIT = f"minecraft@{NAME}"
MC, LOADER = "1.21.1", "fabric"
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
    p = MODS / Path(name).name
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
    mods = sorted(p.name for p in MODS.iterdir() if p.name.endswith((".jar", ".jar.disabled")))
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
        f.save(MODS / name)
    return jsonify(ok=True)


@app.post("/api/mods/<name>/toggle")
def toggle(name):
    p = mod_path(name)
    new = p.name.removesuffix(".disabled") if p.name.endswith(".disabled") else p.name + ".disabled"
    p.rename(MODS / new)
    return jsonify(ok=True)


@app.delete("/api/mods/<name>")
def delete(name):
    mod_path(name).unlink()
    return jsonify(ok=True)


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "mcpanel/1.0"})
    return urllib.request.urlopen(req, timeout=30)


@app.post("/api/modrinth")
def modrinth():
    pending, seen, added = [request.json["slug"].strip()], set(), []
    query = urllib.parse.urlencode({"loaders": json.dumps([LOADER]), "game_versions": json.dumps([MC])})
    while pending:
        project = pending.pop()
        if project in seen:
            continue
        seen.add(project)
        with fetch(f"https://api.modrinth.com/v2/project/{urllib.parse.quote(project, safe='')}/version?{query}") as r:
            versions = json.load(r)
        if not versions:
            raise ValueError(f"{project} no tiene versión para Fabric {MC}")
        v = versions[0]
        file = next((f for f in v["files"] if f["primary"]), v["files"][0])
        name = secure_filename(file["filename"])
        if not (MODS / name).exists():
            with fetch(file["url"]) as r, open(MODS / name, "wb") as out:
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


if __name__ == "__main__":
    threading.Thread(target=sampler, daemon=True).start()
    app.run(host="0.0.0.0", port=8080, threaded=True)
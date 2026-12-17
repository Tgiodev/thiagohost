#!/bin/bash
# sudo bash publicar.sh   (o, ya instalado: sudo publicar-mods)
# Copia a la carpeta PÚBLICA solo los .jar de los mods del servidor, menos los de
# /opt/minecraft/solo-servidor.txt. Es lo único que el túnel de Cloudflare deja ver.
# Las configs (config/, resourcepacks/) se ponen A MANO en /opt/minecraft/publico:
# la config del servidor puede traer tokens o contraseñas y no se copia sola.
set -e
[ "$EUID" -eq 0 ] || { echo "Ejecuta con sudo"; exit 1; }
SRV=/opt/minecraft/survival
PUB=/opt/minecraft/publico
EXC=/opt/minecraft/solo-servidor.txt

install -d -m 755 -o minecraft -g minecraft "$PUB" "$PUB/mods" "$PUB/config" "$PUB/resourcepacks"
[ -f "$EXC" ] || touch "$EXC"
[ -d "$SRV/mods" ] || { echo "No existe $SRV/mods"; exit 1; }

# Solo .jar; lo excluido (y todo lo que no sea .jar) se quita de la carpeta pública
rsync -rt --delete --delete-excluded --exclude-from="$EXC" --include='*.jar' --exclude='*' "$SRV/mods/" "$PUB/mods/"

# instancia.json: loader y versión salen del panel; el resto lo puedes editar (name, loader_version, java)
python3 -I - "$SRV/loader.json" "$PUB/instancia.json" <<'PY'
import json, sys
src, dst = sys.argv[1:]
try:
    d = json.load(open(dst))
except Exception:
    d = {}
try:
    l = json.load(open(src))
    d["loader"], d["minecraft"] = l["loader"], l["mc"]
except Exception:
    pass
d.setdefault("name", "Mi servidor")
json.dump(d, open(dst, "w"), indent=2, ensure_ascii=False)
PY

chown -R minecraft:minecraft "$PUB"
chmod -R u=rwX,go=rX "$PUB"
echo "Publicados $(find "$PUB/mods" -name '*.jar' | wc -l) mods en $PUB (se sirven al instante, sin reiniciar nada)."

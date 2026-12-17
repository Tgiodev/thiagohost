#!/bin/bash
# Uso: sudo bash instalar-publico.sh   (desde esta carpeta)
# Instala el servicio de distribución pública (solo lectura, solo en 127.0.0.1:8081).
# El panel (puerto 8080) NO se toca y NO se publica.
set -e
[ "$EUID" -eq 0 ] || { echo "Ejecuta con sudo"; exit 1; }
cd "$(dirname "$0")"

apt install -y python3-flask python3-waitress rsync curl

install -d /opt/mcdist
install -m 644 distribucion.py /opt/mcdist/
install -m 644 mcdist.service /etc/systemd/system/
[ -f /opt/minecraft/solo-servidor.txt ] || install -m 644 -o minecraft -g minecraft solo-servidor.txt /opt/minecraft/solo-servidor.txt
install -m 755 publicar.sh /usr/local/bin/publicar-mods

read -rp "URL pública (ej. https://mods.tudominio.com) o Enter para ponerla después: " URL
if [ -n "$URL" ]; then
  echo "PUBLIC_URL=${URL%/}" > /etc/mcdist.env
  chmod 644 /etc/mcdist.env
fi

/usr/local/bin/publicar-mods
systemctl daemon-reload
systemctl enable mcdist
systemctl restart mcdist
sleep 2

echo "--- Comprobación local ---"
curl -fsS http://127.0.0.1:8081/salud; echo
curl -fsS http://127.0.0.1:8081/manifest.json | head -c 400; echo
echo "El panel NO está en esa ruta (debe dar 404): $(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8081/api/status)"
echo
echo "Listo. Falta el túnel: sigue los pasos de LEEME.md (apartado 2)."

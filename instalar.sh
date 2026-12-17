#!/bin/bash
# Uso: sudo bash instalar.sh  (desde la carpeta con app.py e index.html)
set -e
cd "$(dirname "$0")"
read -rsp "Contraseña para el panel (sin espacios): " PASS; echo
[ ${#PASS} -ge 8 ] || { echo "Usa al menos 8 caracteres"; exit 1; }

apt install -y python3-flask sudo
install -d /opt/mcpanel
install -m 644 app.py index.html /opt/mcpanel/
install -d -o minecraft -g minecraft /opt/minecraft/survival/mods
(umask 077; echo "PANEL_PASSWORD=$PASS" > /etc/mcpanel.env)

# El panel solo puede encender, apagar y reiniciar este server
S=/usr/bin/systemctl
echo "minecraft ALL=(root) NOPASSWD: $S start minecraft@survival, $S stop minecraft@survival, $S restart minecraft@survival" > /etc/sudoers.d/mcpanel
chmod 440 /etc/sudoers.d/mcpanel
visudo -cf /etc/sudoers.d/mcpanel

cat > /etc/systemd/system/mcpanel.service <<UNIT
[Unit]
Description=Panel de Minecraft
After=network-online.target

[Service]
User=minecraft
EnvironmentFile=/etc/mcpanel.env
ExecStart=/usr/bin/python3 /opt/mcpanel/app.py
Restart=on-failure

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable mcpanel
systemctl restart mcpanel
echo "Panel listo en http://$(hostname -I | awk '{print $1}'):8080"
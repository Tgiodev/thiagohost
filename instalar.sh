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
install -d -o minecraft -g minecraft /opt/minecraft/modpacks

# Lanzador del panel: permite cambiar de loader/versión sin tocar el servicio a mano
SRV=/opt/minecraft/survival
EXEC=$(systemctl show minecraft@survival -p ExecStart --value || true)
JAR=$(echo "$EXEC" | grep -o -- '-jar [^ ;]*' | head -1 | cut -d' ' -f2 || true)
echo "ExecStart actual: ${EXEC:-no detectado}"
if [ -n "$JAR" ]; then
  read -rp "¿Usar el lanzador del panel (start.sh) para poder cambiar de versión? [s/N] " R
  if [[ $R == [sS] ]]; then
    if [ ! -f $SRV/jvm.args ]; then
      ARGS=$(echo "$EXEC" | grep -o -- '-X[^ ;]*' | sort -u | tr '\n' ' ' || true)
      echo "${ARGS:--Xms2G -Xmx4G}" > $SRV/jvm.args
    fi
    [ -f $SRV/start.sh ] || printf '#!/bin/bash\ncd "$(dirname "$0")"\nexec java $(cat jvm.args) -jar %s nogui "$@"\n' "$JAR" > $SRV/start.sh
    chmod 755 $SRV/start.sh
    chown minecraft:minecraft $SRV/jvm.args $SRV/start.sh
    install -d /etc/systemd/system/minecraft@.service.d
    printf '[Service]\nExecStart=\nExecStart=/opt/minecraft/%%i/start.sh\n' > /etc/systemd/system/minecraft@.service.d/panel-launcher.conf
    echo "Lanzador activado. Memoria del server en $SRV/jvm.args: $(cat $SRV/jvm.args)"
  fi
else
  echo "No pude detectar el jar del server; el cambio de versión quedará desactivado."
fi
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
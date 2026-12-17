#!/bin/bash
# sudo bash despierta.sh          -> bloquea suspensión y apagado accidental
# sudo bash despierta.sh deshacer -> vuelve a la normalidad
set -e
[ "$EUID" -eq 0 ] || { echo "Ejecuta con sudo"; exit 1; }
T="sleep.target suspend.target hibernate.target hybrid-sleep.target"
RULE=/etc/polkit-1/rules.d/10-thiago-hosting.rules
CONF=/etc/systemd/logind.conf.d/thiago-hosting.conf

if [ "$1" = "deshacer" ]; then
  systemctl unmask $T
  rm -f $RULE $CONF
else
  systemctl mask $T
  mkdir -p /etc/systemd/logind.conf.d /etc/polkit-1/rules.d
  printf '[Login]\nHandlePowerKey=ignore\nHandleLidSwitch=ignore\nHandleLidSwitchExternalPower=ignore\nIdleAction=ignore\n' > $CONF
  cat > $RULE <<'RULES'
polkit.addRule(function(action, subject) {
  if (action.id.indexOf("org.freedesktop.login1.power-off") == 0) return polkit.Result.NO;
});
RULES
  chmod 644 $RULE
fi
echo "Listo. Reinicia con: sudo reboot"
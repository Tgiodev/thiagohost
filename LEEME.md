# Cloudflare Tunnel para thiagohost: se publica solo la distribución de mods

## Qué se expone y qué no

```
Internet ──► Cloudflare ──► cloudflared ──► 127.0.0.1:8081  distribucion.py   (PÚBLICO, solo lectura)
                                            └─ /manifest.json y /files/… de /opt/minecraft/publico

Tu red local ───────────────► 0.0.0.0:8080  panel Flask (app.py)              (PRIVADO: nada del túnel llega aquí)
```

- El túnel apunta **solo** al puerto 8081. El panel (8080), la consola, los mundos, `/opt/minecraft/survival`,
  `nube` y `modpacks` no están en ninguna ruta del túnel.
- `distribucion.py` es un servicio aparte, sin contraseña porque no tiene nada privado que proteger:
  solo lee `/opt/minecraft/publico`, solo responde GET, no sigue enlaces simbólicos, ignora archivos
  ocultos y `.jar.disabled`, y se niega a escuchar fuera de 127.0.0.1.
- systemd lo corre con un usuario temporal que ni siquiera puede ver `/opt/minecraft/survival`.
- **No se tocó `app.py`.**

## 1. Instalar el servicio público (en el servidor)

```bash
cd thiagohost-publico
sudo bash instalar-publico.sh
```

Al final debe mostrar el manifiesto y `404` para `/api/status`. Ese 404 es la prueba de que el panel no está ahí.

Cada vez que cambies mods en el panel, publica los cambios con:

```bash
sudo publicar-mods
```

- Copia a `/opt/minecraft/publico/mods` solo los `.jar` de los mods, menos los que pongas en
  `/opt/minecraft/solo-servidor.txt` (mods que los jugadores no necesitan).
- La config de los jugadores (`config/`, `resourcepacks/`) la pones tú a mano en `/opt/minecraft/publico/`.
  No se copia sola desde el servidor porque esas configs pueden traer tokens o contraseñas.
- `/opt/minecraft/publico/instancia.json` guarda nombre, loader y versión. Se rellena solo con lo del panel;
  puedes agregar `"loader_version"` y `"java"`.

## 2. Crear el túnel

Necesitas un dominio agregado a Cloudflare (la cuenta es gratis; el dominio, no). Para una URL fija es obligatorio.

1. En Cloudflare: **Networking → Tunnels → Create a tunnel**, ponle un nombre (por ejemplo `thiagohost`).
2. Elige Debian/Ubuntu, copia el comando de instalación que te muestra el panel y ejecútalo en el servidor.
3. En la pestaña **Routes** del túnel: **Add route → Published application**
   - Subdominio y dominio: `mods` + `tudominio.com`
   - **Service URL: `http://localhost:8081`**
4. Agrega **solo esa ruta**. No agregues nunca una que apunte a `localhost:8080`.
5. Verifica desde fuera de tu casa (o con los datos del celular):

```bash
curl https://mods.tudominio.com/salud          # ok
curl https://mods.tudominio.com/manifest.json  # lista de mods
curl -i https://mods.tudominio.com/api/status  # debe ser 404, nunca la pantalla de contraseña del panel
```

Si no tienes dominio y solo quieres probar: `cloudflared tunnel --url http://127.0.0.1:8081`
te da una URL `trycloudflare.com` temporal que cambia cada vez; no sirve para el launcher definitivo.

Si en el instalador no pusiste la URL pública, créala después con `echo 'PUBLIC_URL=https://mods.tudominio.com' | sudo tee /etc/mcdist.env`
y `sudo systemctl restart mcdist`. Sin eso el manifiesto trae URLs relativas (`/files/...`); el launcher les antepone su dominio.

## 3. Cómo lo usa el launcher

`GET https://mods.tudominio.com/manifest.json`:

```json
{ "schema": 1, "name": "Mi servidor", "minecraft": "1.21.1", "loader": "fabric",
  "version": "1c4ea870c4f5f599",
  "files": [ { "path": "mods/b.jar", "size": 12, "sha256": "…", "url": "https://mods.tudominio.com/files/mods/b.jar" } ] }
```

1. Descarga el manifiesto. Si `version` es igual a la que ya tiene guardada, no hace nada más.
2. Por cada archivo, si falta o el `sha256` no coincide, lo descarga y lo verifica.
3. En la carpeta de la instancia, borra los `.jar` de `mods/` que no estén en el manifiesto.
4. Instala el loader y la versión que indica el manifiesto y lanza el juego.

## Comandos útiles

```bash
systemctl status mcdist           # estado del servicio público
journalctl -u mcdist -f           # accesos
systemctl status cloudflared      # estado del túnel
```

# Garmin MCP

Servidor MCP que conecta Claude con tus datos de Garmin, usando la **API Personal
oficial de Garmin**. Pregúntale a Claude por tu sueño, tu HRV, tu VO2 max o tus
entrenamientos y los lee directamente de tu cuenta.

Cada persona usa su propia clave y sus propios datos: el servidor corre en tu
ordenador y tus datos no pasan por ningún servidor de terceros.

---

## Requisitos

- Python 3.12 o superior
- Una cuenta de Garmin Connect
- Claude Code o Claude Desktop

---

## Paso 1 · Consigue tu clave de Garmin

1. Entra en **https://connect.garmin.com/app/settings/personalApiToken**
   (o en Garmin Connect web: *Perfil y cuenta → Configuración → Personal API Key*).
2. Pulsa **Create Key** y acepta los términos.
3. Elige cuánto dura: 30 días, 90 días, 180 días o 1 año. **Elige 1 año** si no
   quieres repetir esto pronto.
4. Copia la clave.

> **Garmin te la enseña una sola vez.** Si la pierdes no se puede recuperar:
> hay que borrarla y crear otra. Cópiala antes de cerrar esa pantalla.

Garmin te avisa por correo una semana antes de que caduque.

---

## Paso 2 · Guarda la clave

Crea el fichero `~/.config/garmin/connect-personal-api-key` con la clave dentro.

**Windows (PowerShell):**
```powershell
New-Item -ItemType Directory -Force "$HOME\.config\garmin" | Out-Null
[System.IO.File]::WriteAllText("$HOME\.config\garmin\connect-personal-api-key", "PEGA_AQUI_TU_CLAVE")
```

> No uses `Set-Content -Encoding utf8` ni el Bloc de notas para guardar la clave.
> En Windows PowerShell 5.1 escriben un BOM invisible al principio del fichero
> que acaba formando parte de la clave y Garmin la rechaza. El comando de arriba
> escribe UTF-8 limpio. (El servidor también limpia el BOM por su cuenta, pero
> mejor no generarlo.)

**macOS / Linux:**
```bash
mkdir -p ~/.config/garmin
printf '%s' 'PEGA_AQUI_TU_CLAVE' > ~/.config/garmin/connect-personal-api-key
chmod 600 ~/.config/garmin/connect-personal-api-key
```

Como alternativa puedes definir la variable de entorno `GARMIN_PERSONAL_API_KEY`,
que tiene prioridad sobre el fichero.

---

## Paso 3 · Conecta Claude

Necesitas [uv](https://docs.astral.sh/uv/) instalado:

```bash
# Windows
powershell -c "irm https://astral.sh/uv/install.ps1 | iex"
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### Claude Code

```bash
claude mcp add garmin -- uvx --from git+https://github.com/orioltorrent5/garmin.orioltorrent.com garmin-mcp
```

### Claude Desktop

Añade esto a `claude_desktop_config.json`
(*Ajustes → Desarrollador → Editar configuración*):

```json
{
  "mcpServers": {
    "garmin": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/orioltorrent5/garmin.orioltorrent.com",
        "garmin-mcp"
      ]
    }
  }
}
```

Reinicia Claude y pregúntale *"¿cuánto dormí esta semana?"*.

> `uvx` se descarga y ejecuta el servidor solo. No hay que clonar el repositorio
> ni instalar dependencias a mano: para montarlo en otro ordenador basta con
> repetir los pasos 1 a 3.

---

## Qué puede hacer

Nueve herramientas que cubren las 27 operaciones de la API Personal:

| Herramienta | Para qué sirve |
|---|---|
| `garmin_search_activities` | Buscar entrenamientos por fecha, tipo o duración |
| `garmin_get_activity` | Detalle de una actividad: splits, vueltas, zonas |
| `garmin_get_activity_types` | Tipos válidos para filtrar |
| `garmin_download_activity` | Descargar el fichero FIT original (.zip) |
| `garmin_get_daily_health` | Un día en detalle: sueño, HRV, FC, SpO2, edad fitness, nutrición |
| `garmin_get_health_range` | Tendencias: pasos, sueño, HRV, estrés, Body Battery, VO2 max, peso, hidratación |
| `garmin_get_profile` | Perfil, unidades, zonas de frecuencia cardíaca |
| `garmin_get_menstrual_cycle` | Seguimiento del ciclo |
| `garmin_raw_request` | Cualquier endpoint que Garmin añada más adelante |

### Fechas

Acepta `2026-12-01`, `today`, `yesterday` o `-7d` (hace siete días). Los rangos
son inclusivos y por defecto cubren los últimos 7 días.

### Series largas

Un día de frecuencia cardíaca son unas 720 muestras. Para no ahogar el contexto
de Claude, las series largas se reducen a 50 puntos repartidos de forma uniforme,
conservando el primero y el último. La respuesta lo indica en `_downsampled`.
Si necesitas la serie entera —por ejemplo para calcular un máximo exacto— pide
`full_detail`.

---

## Cosas que conviene saber

- **Todo es de solo lectura** menos `garmin_download_activity`, que escribe un
  `.zip` en el disco. Nada de esto puede modificar tu cuenta de Garmin.
- **Tu clave no sale de tu ordenador.** Se cambia por un token de 24 h que se
  guarda en `~/.config/garmin/`. El servidor lo renueva solo cuando caduca.
- **Uso personal.** Garmin indica que la API Personal es para que cada persona
  acceda a sus propios datos, no para montar un servicio con varios usuarios.
  Por eso cada uno instala esto en su máquina con su propia clave.
- **Ritmo.** Si Garmin responde con un 429, espera un poco. Prefiere una consulta
  de rango amplio a muchas consultas de un día.

---

## Si algo no funciona

**`Failed to connect — CONNECTION_CLOSED` al añadir el MCP**

Claude Code no encuentra `uvx`. El instalador de uv lo deja en `~/.local/bin`,
que no entra en el PATH hasta que reinicias la terminal (y a veces ni así).
Comprueba si está:

```bash
uvx --version
```

Si no responde, apunta a la ruta absoluta al registrar el MCP:

```bash
# Windows
claude mcp remove garmin
claude mcp add garmin -- "C:\Users\TU_USUARIO\.local\bin\uvx.exe" --from git+https://github.com/orioltorrent5/garmin.orioltorrent.com garmin-mcp

# macOS / Linux
claude mcp add garmin -- ~/.local/bin/uvx --from git+https://github.com/orioltorrent5/garmin.orioltorrent.com garmin-mcp
```

**`UnicodeEncodeError` con `\ufeff`**

El fichero de la clave tiene un BOM. Vuelve a guardarlo con el comando
`[System.IO.File]::WriteAllText(...)` del paso 2.

**Garmin responde 401**

La clave ha caducado o se ha borrado. Revisa su estado en
`connect.garmin.com/app/settings/personalApiToken` y crea una nueva.

---

## Desarrollo

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"   # Windows
# .venv/bin/python -m pip install -e ".[dev]"     # macOS / Linux
.venv/Scripts/python -m pytest tests/ -q
```

Estructura:

```
src/garmin_mcp/
  server.py    las nueve herramientas y la traducción de errores
  auth.py      clave, token de 24 h y reintento cuando caduca
  dates.py     fechas ISO y relativas
  compact.py   reducción de series largas
```

---

## Licencia

MIT. Construido sobre
[`garmin-connect-personal-api-python`](https://github.com/garmin/connect-personal-api-python),
el cliente oficial de Garmin (Apache-2.0).

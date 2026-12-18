import discord
import random
import requests
import json
import os
import io
import math
from datetime import datetime, timezone
from discord.ext import commands, tasks
from pypdf import PdfReader

# =========================================================
# CONFIGURACIÓN GENERAL
# =========================================================

MODELO_OLLAMA = "llama3.2:1b"
OLLAMA_URL = "http://localhost:11434/api/generate"
ARCHIVO_DATOS = "usuarios.json"
ARCHIVO_MEMORIA = "memoria_personal.json"

CLAVE_OWNER = "donbosco2026"
ID_CANAL_DIARIO = 0

SERIE_E24 = [
    1.0, 1.1, 1.2, 1.3, 1.5, 1.6, 1.8, 2.0, 2.2, 2.4, 2.7, 3.0,
    3.3, 3.6, 3.9, 4.3, 4.7, 5.1, 5.6, 6.2, 6.8, 7.5, 8.2, 9.1
]

PINOUTS_RAPIDOS = {
    "arduino": (
        "**Arduino UNO / Nano**\n"
        "• `5V` / `3.3V` / `GND` (evita sacar > 200 mA en total por pines/regulador)\n"
        "• Pines digitales `0-13` (PWM en `3, 5, 6, 9, 10, 11`, máx ~20 mA recomendado)\n"
        "• I2C: `A4` (SDA), `A5` (SCL) • UART: `0` (RX), `1` (TX)"
    ),
    "esp32": (
        "**ESP32 (lógica 3.3V)**\n"
        "• **NO tolera 5V** en GPIOs (usa divisor o nivelador lógico)\n"
        "• I2C típico: `GPIO21` (SDA), `GPIO22` (SCL)"
    ),
    "pca9685": (
        "**PCA9685 (16 canales PWM)**\n"
        "• `VCC` = lógica, `GND` común, `V+` = alimentación externa de servos\n"
        "• Dirección I2C por defecto: `0x40`"
    ),
    "hc-sr04": "**HC-SR04:** `VCC` (5V), `TRIG`, `ECHO` (usa divisor si vas a 3.3V), `GND`.",
    "mpu6050": "**MPU-6050:** `VCC`, `GND`, `SDA`, `SCL`. `AD0` define `0x68` o `0x69`.",
    "l298n": "**L298N:** `12V/VMS`, `GND` común, `5V`, `ENA/ENB`, `IN1-IN4`."
}

# =========================================================
# PERSISTENCIA: PERFILES Y MEMORIA PERSONAL
# =========================================================

def cargar_json(ruta, defecto):
    if not os.path.exists(ruta):
        return defecto
    with open(ruta, "r", encoding="utf-8") as f:
        try:
            return json.load(f)
        except json.JSONDecodeError:
            return defecto

def guardar_json(ruta, data):
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)

def asegurar_usuario(datos, user_id):
    uid = str(user_id)
    if uid not in datos:
        datos[uid] = {"xp": 0, "nivel": 1, "es_owner": False, "rango": "Estudiante"}
    else:
        datos[uid].setdefault("xp", 0)
        datos[uid].setdefault("nivel", 1)
        datos[uid].setdefault("es_owner", False)
        datos[uid].setdefault("rango", "Estudiante")
    return uid

def asegurar_memoria(mem, user_id):
    uid = str(user_id)
    if uid not in mem:
        mem[uid] = {
            "guia_nombre": "",
            "guia_texto": "",
            "quizzes_hechos": 0,
            "errores": [],
            "proyecto_activo": "HEXAPOD",
            "proyectos": {},
            "resenas": [],
            "inbox": [],
            "pendientes": [],
            "flashcards": []
        }
    else:
        mem[uid].setdefault("guia_nombre", "")
        mem[uid].setdefault("guia_texto", "")
        mem[uid].setdefault("quizzes_hechos", 0)
        mem[uid].setdefault("errores", [])
        mem[uid].setdefault("proyecto_activo", "HEXAPOD")
        mem[uid].setdefault("proyectos", {})
        mem[uid].setdefault("resenas", [])
        mem[uid].setdefault("inbox", [])
        mem[uid].setdefault("pendientes", [])
        mem[uid].setdefault("flashcards", [])
    return uid

def sumar_xp(user_id, cantidad=10):
    datos = cargar_json(ARCHIVO_DATOS, {})
    uid = asegurar_usuario(datos, user_id)
    datos[uid]["xp"] += cantidad
    necesaria = datos[uid]["nivel"] * 100
    while datos[uid]["xp"] >= necesaria:
        datos[uid]["xp"] -= necesaria
        datos[uid]["nivel"] += 1
        necesaria = datos[uid]["nivel"] * 100
    guardar_json(ARCHIVO_DATOS, datos)

# =========================================================
# PAGINACIÓN Y EXPORTACIÓN (.MD)
# =========================================================

def partir_texto(texto, tam=1700):
    if not texto:
        return ["Sin contenido."]
    partes = []
    actual = ""
    for linea in texto.splitlines(keepends=True):
        if len(actual) + len(linea) > tam:
            if actual:
                partes.append(actual)
            actual = linea[:tam]
        else:
            actual += linea
    if actual:
        partes.append(actual)
    return partes or [texto[:tam]]

class PaginadorView(discord.ui.View):
    def __init__(self, paginas, titulo="Respuesta"):
        super().__init__(timeout=180)
        self.paginas = paginas
        self.titulo = titulo
        self.idx = 0
        self._sync()

    def _sync(self):
        self.btn_prev.disabled = self.idx <= 0
        self.btn_next.disabled = self.idx >= len(self.paginas) - 1

    def embed_actual(self):
        embed = discord.Embed(
            title=self.titulo,
            description=self.paginas[self.idx],
            color=discord.Color.blurple()
        )
        embed.set_footer(text=f"Página {self.idx + 1} de {len(self.paginas)}")
        return embed

    @discord.ui.button(label="Anterior", style=discord.ButtonStyle.secondary)
    async def btn_prev(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.idx = max(0, self.idx - 1)
        self._sync()
        await interaction.response.edit_message(embed=self.embed_actual(), view=self)

    @discord.ui.button(label="Siguiente", style=discord.ButtonStyle.primary)
    async def btn_next(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.idx = min(len(self.paginas) - 1, self.idx + 1)
        self._sync()
        await interaction.response.edit_message(embed=self.embed_actual(), view=self)

async def enviar_largo(ctx, titulo, texto, nombre_archivo="respuesta.md"):
    paginas = partir_texto(texto, tam=1700)
    if len(paginas) == 1:
        await ctx.send(embed=discord.Embed(title=titulo, description=paginas[0], color=discord.Color.blurple()))
        return

    vista = PaginadorView(paginas, titulo=titulo)
    await ctx.send(embed=vista.embed_actual(), view=vista)

    if len(texto) > 3400:
        archivo = discord.File(io.BytesIO(texto.encode("utf-8")), filename=nombre_archivo)
        await ctx.send("También te dejo el respaldo completo:", file=archivo)

# =========================================================
# ELECTRÓNICA, OLLAMA Y APIS
# =========================================================

def resistencias_e24(decada_min=1, decada_max=5):
    vals = []
    for exp in range(decada_min, decada_max + 1):
        factor = 10 ** exp
        for b in SERIE_E24:
            vals.append(round(b * factor, 2))
    return vals

def r_e24_superior(valor):
    for r in resistencias_e24(0, 7):
        if r >= valor:
            return r
    return valor

def fmt_ohm(ohmios):
    if ohmios >= 1_000_000:
        return f"{ohmios/1_000_000:.2f} MΩ"
    if ohmios >= 1_000:
        return f"{ohmios/1_000:.2f} kΩ"
    return f"{ohmios:.2f} Ω"

def ask_ollama(prompt):
    res = requests.post(
        OLLAMA_URL,
        json={"model": MODELO_OLLAMA, "prompt": prompt, "stream": False},
        timeout=120
    )
    res.raise_for_status()
    return res.json().get("response", "Sin respuesta.")

def ollama_online():
    try:
        r = requests.get("http://localhost:11434/api/tags", timeout=3)
        return r.status_code == 200
    except Exception:
        return False

def get_nasa_apod():
    r = requests.get("https://api.nasa.gov/planetary/apod?api_key=DEMO_KEY", timeout=10)
    r.raise_for_status()
    return r.json()

def get_random_fact():
    r = requests.get("https://uselessfacts.jsph.pl/api/v2/facts/random", timeout=10)
    r.raise_for_status()
    return r.json()["text"]

def get_astronauts():
    r = requests.get("http://api.open-notify.org/astros.json", timeout=10)
    r.raise_for_status()
    return r.json()

# =========================================================
# MENÚ DE A.R.G.O. (SELECT MENU + BOTONES)
# =========================================================

AYUDA_MODULOS = {
    "nucleo": (
        "Núcleo y Memoria",
        "`$cargar_guia` • `$resumir [preguntas]` • `$quiz [tema|guia]` • `$dudas [pregunta]`\n"
        "`$inbox` • `$pendientes` • `$hecho` • `$flashcard` • `$repaso`"
    ),
    "taller": (
        "Taller / Electrónica",
        "`$ohm` • `$divisor` • `$led` • `$servo_pwr` • `$pinout` • `$unidades`"
    ),
    "codigo": (
        "Código y Debug",
        "`$debug [error]` • `$revisar` • `$formula [tema]` • `$pasoapaso [problema]`"
    ),
    "ocio": (
        "Gaming, Cine y Música",
        "`$recomendar [tipo] [detalle]` • `$ruleta a, b, c` • `$build [tema]` • `$resena_rapida` • `$playlist_vibe`"
    ),
    "proyectos": (
        "Proyectos y Bitácora",
        "`$proyecto [nombre]` • `$bitacora [nota]` • `$bom [alcance]` • `$test_plan [montaje]`"
    ),
    "sistema": (
        "Perfil y Ciencia",
        "`$perfil` • `$nasa` • `$astronautas` • `$dato` • `$ia [pregunta]`"
    )
}

def embed_argo_inicio():
    lineas = [f"• **{titulo}** — {cmds}" for titulo, cmds in AYUDA_MODULOS.values()]
    embed = discord.Embed(
        title="Menú de A.R.G.O.",
        description="Selecciona un módulo en el desplegable:\n\n" + "\n".join(lineas),
        color=discord.Color.gold()
    )
    embed.set_footer(text="Consola personal A.R.G.O. • Desplegable + acciones rápidas")
    return embed

class ArgoSelect(discord.ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(label="1. Núcleo y Memoria", value="nucleo", description="PDFs, quiz, inbox, flashcards y repaso"),
            discord.SelectOption(label="2. Taller / Electrónica", value="taller", description="Ohm, divisor, LED, servos, pinout"),
            discord.SelectOption(label="3. Código y Debug", value="codigo", description="Errores, revisión, fórmulas, mates"),
            discord.SelectOption(label="4. Gaming, Cine y Música", value="ocio", description="Recomendaciones, ruleta, builds, reseñas"),
            discord.SelectOption(label="5. Proyectos y Bitácora", value="proyectos", description="HEXAPOD, Jarvis, BOM y pruebas"),
            discord.SelectOption(label="6. Perfil y Ciencia", value="sistema", description="Rango OWNER, NASA, astronautas e IA"),
        ]
        super().__init__(placeholder="Elige un módulo de A.R.G.O....", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction):
        clave = self.values[0]
        titulo, cmds = AYUDA_MODULOS[clave]
        embed = discord.Embed(title=f"A.R.G.O. — {titulo}", description=cmds, color=discord.Color.blurple())
        await interaction.response.edit_message(embed=embed, view=self.view)

class ArgoMenuView(discord.ui.View):
    def __init__(self, autor_id: int):
        super().__init__(timeout=180)
        self.autor_id = autor_id
        self.add_item(ArgoSelect())

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.autor_id:
            await interaction.response.send_message("Este menú es solo para ti.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Inicio", style=discord.ButtonStyle.secondary, row=1)
    async def btn_inicio(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(embed=embed_argo_inicio(), view=self)

    @discord.ui.button(label="Exportar .md", style=discord.ButtonStyle.success, row=1)
    async def btn_exportar(self, interaction: discord.Interaction, button: discord.ui.Button):
        mem = cargar_json(ARCHIVO_MEMORIA, {})
        m = mem.get(str(self.autor_id), {})
        proy = m.get("proyecto_activo", "HEXAPOD")
        logs = m.get("proyectos", {}).get(proy, [])
        lineas_log = "\n".join(f"- [{x.get('fecha','')}] {x.get('nota','')}" for x in logs[-15:]) or "- Sin entradas"
        contenido = (
            f"# Respaldo A.R.G.O.\n\n"
            f"- Proyecto activo: {proy}\n"
            f"- Guía activa: {m.get('guia_nombre') or 'Ninguna'}\n"
            f"- Quizzes hechos: {m.get('quizzes_hechos', 0)}\n"
            f"- Errores registrados: {len(m.get('errores', []))}\n"
            f"- Reseñas guardadas: {len(m.get('resenas', []))}\n"
            f"- Flashcards: {len(m.get('flashcards', []))}\n"
            f"- Pendientes: {len(m.get('pendientes', []))}\n\n"
            f"## Bitácora ({proy})\n{lineas_log}\n"
        )
        archivo = discord.File(io.BytesIO(contenido.encode("utf-8")), filename="argo_estado.md")
        await interaction.response.send_message("Respaldo listo:", file=archivo, ephemeral=True)

    @discord.ui.button(label="Estado Ollama", style=discord.ButtonStyle.primary, row=1)
    async def btn_ollama(self, interaction: discord.Interaction, button: discord.ui.Button):
        estado = "Online" if ollama_online() else "Offline"
        await interaction.response.send_message(f"Ollama (`{MODELO_OLLAMA}`): **{estado}**", ephemeral=True)

# =========================================================
# BOT
# =========================================================

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
bot = commands.Bot(command_prefix="$", intents=intents)

@tasks.loop(hours=24)
async def nasa_diaria():
    if ID_CANAL_DIARIO == 0:
        return
    canal = bot.get_channel(ID_CANAL_DIARIO)
    if canal is None:
        return
    try:
        data = get_nasa_apod()
        embed = discord.Embed(title=f"NASA APOD: {data.get('title','')}", color=discord.Color.dark_blue())
        if data.get("media_type") == "image" and data.get("url"):
            embed.set_image(url=data["url"])
        await canal.send(embed=embed)
    except Exception:
        pass

@nasa_diaria.before_loop
async def antes_nasa():
    await bot.wait_until_ready()

@bot.event
async def on_ready():
    print(f"Sesión iniciada como {bot.user}")
    if not nasa_diaria.is_running():
        nasa_diaria.start()

# =========================================================
# OWNER Y PERFIL
# =========================================================

@bot.command(hidden=True)
async def soyowner(ctx, clave: str = ""):
    try:
        await ctx.message.delete()
    except Exception:
        pass
    if clave == CLAVE_OWNER:
        datos = cargar_json(ARCHIVO_DATOS, {})
        uid = asegurar_usuario(datos, ctx.author.id)
        datos[uid]["es_owner"] = True
        datos[uid]["rango"] = "OWNER"
        guardar_json(ARCHIVO_DATOS, datos)

@bot.command()
async def perfil(ctx, usuario: discord.Member = None):
    usuario = usuario or ctx.author
    datos = cargar_json(ARCHIVO_DATOS, {})
    mem = cargar_json(ARCHIVO_MEMORIA, {})
    uid = asegurar_usuario(datos, usuario.id)
    mid = asegurar_memoria(mem, usuario.id)
    guardar_json(ARCHIVO_DATOS, datos)
    guardar_json(ARCHIVO_MEMORIA, mem)

    info = datos[uid]
    m = mem[mid]
    es_owner = info.get("es_owner", False)
    color = discord.Color.gold() if es_owner else discord.Color.blue()

    embed = discord.Embed(title=f"Perfil de {usuario.display_name}", color=color)
    embed.add_field(name="Rango", value="**OWNER**" if es_owner else info["rango"], inline=True)
    embed.add_field(name="Nivel", value="**∞**" if es_owner else str(info["nivel"]), inline=True)
    embed.add_field(name="XP", value="**∞ / ∞**" if es_owner else f"{info['xp']} / {info['nivel']*100}", inline=True)
    embed.add_field(name="Proyecto activo", value=m["proyecto_activo"], inline=True)
    embed.add_field(name="Guía activa", value=m["guia_nombre"] or "Ninguna", inline=True)
    embed.add_field(name="Quizzes / Reseñas", value=f"{m['quizzes_hechos']} / {len(m['resenas'])}", inline=True)
    embed.add_field(name="Flashcards / Pendientes", value=f"{len(m['flashcards'])} / {len(m['pendientes'])}", inline=True)
    embed.add_field(name="Ollama", value="Online" if ollama_online() else "Offline", inline=True)
    embed.set_thumbnail(url=usuario.display_avatar.url)
    await ctx.send(embed=embed)

# =========================================================
# BLOQUE 2: GAMING, CINE, SERIES Y MÚSICA
# =========================================================

@bot.command()
async def recomendar(ctx, categoria: str = "juego", *, detalle: str = ""):
    async with ctx.typing():
        prompt = (
            f"Recomienda 3 opciones de {categoria} ({detalle or 'variado, buena duración y calidad'}). "
            "Incluye 1 línea por opción con por qué vale la pena."
        )
        resp = ask_ollama(prompt)
        await enviar_largo(ctx, f"Recomendaciones — {categoria}", resp, nombre_archivo="recomendaciones.md")

@bot.command()
async def ruleta(ctx, *, opciones: str = ""):
    lista = [x.strip() for x in opciones.split(",") if x.strip()]
    if len(lista) < 2:
        await ctx.send("Uso: `$ruleta Elden Ring, Hades, Portal 2`")
        return
    elegido = random.choice(lista)
    await ctx.send(f"🎯 Ruleta de A.R.G.O.: **{elegido}**")

@bot.command()
async def build(ctx, *, tema: str = ""):
    if not tema:
        await ctx.send("Uso: `$build RPG tanque hibrido`")
        return
    async with ctx.typing():
        prompt = (
            f"Propón una build o estrategia práctica para: {tema}. "
            "Incluye enfoque principal, stats/atributos clave, sinergias y 1 debilidad a cuidar."
        )
        resp = ask_ollama(prompt)
        await enviar_largo(ctx, f"Build — {tema}", resp, nombre_archivo="build.md")

@bot.command()
async def resena_rapida(ctx, *, datos_texto: str = ""):
    partes = [p.strip() for p in datos_texto.split("|")]
    if len(partes) < 2:
        await ctx.send("Uso: `$resena_rapida 9/10 | Interestelar | Banda sonora, ritmo, final`")
        return
    nota = partes[0]
    titulo = partes[1]
    puntos = partes[2] if len(partes) > 2 else "Sin puntos"

    mem = cargar_json(ARCHIVO_MEMORIA, {})
    uid = asegurar_memoria(mem, ctx.author.id)
    mem[uid]["resenas"].append({
        "fecha": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "nota": nota,
        "titulo": titulo,
        "puntos": puntos
    })
    mem[uid]["resenas"] = mem[uid]["resenas"][-50:]
    guardar_json(ARCHIVO_MEMORIA, mem)
    await ctx.send(f"Reseña guardada: **{titulo}** ({nota}) — {puntos}")

@bot.command()
async def playlist_vibe(ctx, *, actividad: str = "programar"):
    async with ctx.typing():
        prompt = (
            f"Sugiere una mini-playlist conceptual para '{actividad}': "
            "2 géneros/subgéneros, rango de BPM aproximado y 3 artistas/bandas representativas."
        )
        resp = ask_ollama(prompt)
        await enviar_largo(ctx, f"Vibe — {actividad}", resp, nombre_archivo="playlist.md")

# =========================================================
# BLOQUE 3: PROYECTOS, BITÁCORA Y TALLER
# =========================================================

@bot.command()
async def proyecto(ctx, *, nombre: str = ""):
    mem = cargar_json(ARCHIVO_MEMORIA, {})
    uid = asegurar_memoria(mem, ctx.author.id)
    if not nombre:
        activo = mem[uid]["proyecto_activo"]
        entradas = len(mem[uid]["proyectos"].get(activo, []))
        await ctx.send(f"Proyecto activo: **{activo}** ({entradas} entradas en bitácora).")
        return
    nombre_limpio = nombre.strip().upper()
    mem[uid]["proyecto_activo"] = nombre_limpio
    mem[uid]["proyectos"].setdefault(nombre_limpio, [])
    guardar_json(ARCHIVO_MEMORIA, mem)
    await ctx.send(f"Contexto cambiado a **{nombre_limpio}**.")

@bot.command()
async def bitacora(ctx, *, nota: str = ""):
    mem = cargar_json(ARCHIVO_MEMORIA, {})
    uid = asegurar_memoria(mem, ctx.author.id)
    proy = mem[uid]["proyecto_activo"]
    logs = mem[uid]["proyectos"].setdefault(proy, [])

    if not nota:
        if not logs:
            await ctx.send(f"No hay entradas en la bitácora de **{proy}**.")
            return
        texto = "\n".join(f"• `[{x['fecha']}]` {x['nota']}" for x in logs[-10:])
        await enviar_largo(ctx, f"Bitácora — {proy}", texto, nombre_archivo=f"bitacora_{proy.lower()}.md")
        return

    logs.append({
        "fecha": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "nota": nota.strip()
    })
    mem[uid]["proyectos"][proy] = logs[-100:]
    guardar_json(ARCHIVO_MEMORIA, mem)
    sumar_xp(ctx.author.id, 10)
    await ctx.send(f"Anotado en **{proy}**: {nota.strip()}")

@bot.command()
async def bom(ctx, *, alcance: str = ""):
    mem = cargar_json(ARCHIVO_MEMORIA, {})
    uid = asegurar_memoria(mem, ctx.author.id)
    proy = mem[uid]["proyecto_activo"]
    tema = alcance or proy
    async with ctx.typing():
        prompt = (
            f"Genera una lista BOM (piezas, electrónica, cables y consumibles) orientativa "
            f"para el proyecto '{proy}' — alcance: '{tema}'. Agrupa por categoría y marca notas de compatibilidad."
        )
        resp = ask_ollama(prompt)
        await enviar_largo(ctx, f"BOM — {proy}", resp, nombre_archivo=f"bom_{proy.lower()}.md")

@bot.command()
async def test_plan(ctx, *, montaje: str = ""):
    mem = cargar_json(ARCHIVO_MEMORIA, {})
    uid = asegurar_memoria(mem, ctx.author.id)
    proy = mem[uid]["proyecto_activo"]
    objetivo = montaje or proy
    async with ctx.typing():
        prompt = (
            f"Crea un checklist de pruebas antes de energizar '{objetivo}' (proyecto {proy}): "
            "continuidad/cortos, GND común, polaridad, límites PWM/corriente y prueba en vacío."
        )
        resp = ask_ollama(prompt)
        await enviar_largo(ctx, f"Test Plan — {objetivo}", resp, nombre_archivo="test_plan.md")

# =========================================================
# PRODUCTIVIDAD, FLASHCARDS Y REPASO
# =========================================================

@bot.command()
async def inbox(ctx, *, texto: str = ""):
    mem = cargar_json(ARCHIVO_MEMORIA, {})
    uid = asegurar_memoria(mem, ctx.author.id)
    items = mem[uid]["inbox"]

    if not texto:
        if not items:
            await ctx.send("Tu inbox está vacío. Usa `$inbox [idea rápida]`.")
            return
        lineas = [f"`{i+1}.` [{x['fecha']}] {x['texto']}" for i, x in enumerate(items[-15:])]
        await enviar_largo(ctx, "Inbox A.R.G.O.", "\n".join(lineas), nombre_archivo="inbox.md")
        return

    items.append({
        "fecha": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "texto": texto.strip()
    })
    mem[uid]["inbox"] = items[-100:]
    guardar_json(ARCHIVO_MEMORIA, mem)
    await ctx.send(f"Guardado en inbox: **{texto.strip()}**")

@bot.command()
async def pendientes(ctx, *, tarea: str = ""):
    mem = cargar_json(ARCHIVO_MEMORIA, {})
    uid = asegurar_memoria(mem, ctx.author.id)
    lista = mem[uid]["pendientes"]

    if not tarea:
        if not lista:
            await ctx.send("No tienes pendientes. Usa `$pendientes [tarea]`.")
            return
        lineas = [
            f"`{i+1}.` {'[x]' if t['hecho'] else '[ ]'} {t['texto']}"
            for i, t in enumerate(lista)
        ]
        await enviar_largo(ctx, "Pendientes", "\n".join(lineas), nombre_archivo="pendientes.md")
        return

    lista.append({"texto": tarea.strip(), "hecho": False})
    mem[uid]["pendientes"] = lista[-100:]
    guardar_json(ARCHIVO_MEMORIA, mem)
    await ctx.send(f"Pendiente añadido: **{tarea.strip()}**")

@bot.command()
async def hecho(ctx, indice: int = 0):
    mem = cargar_json(ARCHIVO_MEMORIA, {})
    uid = asegurar_memoria(mem, ctx.author.id)
    lista = mem[uid]["pendientes"]

    if indice < 1 or indice > len(lista):
        await ctx.send("Usa `$hecho [número]` según tu lista de `$pendientes`.")
        return

    lista[indice - 1]["hecho"] = True
    guardar_json(ARCHIVO_MEMORIA, mem)
    sumar_xp(ctx.author.id, 10)
    await ctx.send(f"Marcado como hecho: **{lista[indice - 1]['texto']}**")

@bot.command()
async def flashcard(ctx, *, tema: str = ""):
    mem = cargar_json(ARCHIVO_MEMORIA, {})
    uid = asegurar_memoria(mem, ctx.author.id)

    if not tema:
        tarjetas = mem[uid]["flashcards"]
        if not tarjetas:
            await ctx.send("Aún no tienes flashcards. Usa `$flashcard [tema]`.")
            return
        t = random.choice(tarjetas)
        await ctx.send(f"**Frente:** {t['frente']}\n**Reverso:** ||{t['reverso']}||")
        return

    async with ctx.typing():
        prompt = (
            f"Crea 1 flashcard breve de estudio sobre '{tema}' en formato exacto:\n"
            "FRENTE: <pregunta o concepto>\nREVERSO: <respuesta corta>"
        )
        resp = ask_ollama(prompt)
        frente, reverso = f"Repaso de {tema}", resp.strip()
        for linea in resp.splitlines():
            if linea.upper().startswith("FRENTE:"):
                frente = linea.split(":", 1)[1].strip()
            elif linea.upper().startswith("REVERSO:"):
                reverso = linea.split(":", 1)[1].strip()

        mem[uid]["flashcards"].append({"tema": tema, "frente": frente, "reverso": reverso})
        mem[uid]["flashcards"] = mem[uid]["flashcards"][-100:]
        guardar_json(ARCHIVO_MEMORIA, mem)
        sumar_xp(ctx.author.id, 10)
        await ctx.send(f"**Frente:** {frente}\n**Reverso:** ||{reverso}||")

@bot.command()
async def repaso(ctx):
    mem = cargar_json(ARCHIVO_MEMORIA, {})
    uid = asegurar_memoria(mem, ctx.author.id)
    errores = mem[uid]["errores"]

    if not errores:
        await ctx.send("No tienes errores guardados en `$debug` todavía.")
        return

    ultimos = errores[-5:]
    resumen_err = "\n".join(f"- [{e.get('fecha','')}] {e.get('resumen','')}" for e in ultimos)

    async with ctx.typing():
        prompt = (
            "Con base en estos errores previos del usuario, arma un mini-quiz de 3 preguntas "
            "para evitar repetirlos. Pon las respuestas en ||spoiler||:\n\n"
            f"{resumen_err}"
        )
        quiz_txt = ask_ollama(prompt)
        salida = f"**Últimos errores registrados:**\n{resumen_err}\n\n**Mini-quiz de repaso:**\n{quiz_txt}"
        await enviar_largo(ctx, "Repaso de Errores", salida, nombre_archivo="repaso.md")

# =========================================================
# SESIONES DE ESTUDIO, MEMORIA Y DEBUG
# =========================================================

async def extraer_adjunto(ctx):
    if not ctx.message.attachments:
        return None, None
    f = ctx.message.attachments[0]
    raw = await f.read()
    if f.filename.lower().endswith(".pdf"):
        lector = PdfReader(io.BytesIO(raw))
        texto = "\n".join(p.extract_text() or "" for p in lector.pages)
        return f.filename, texto
    return f.filename, raw.decode("utf-8", errors="ignore")

@bot.command()
async def cargar_guia(ctx):
    nombre, texto = await extraer_adjunto(ctx)
    if not texto or not texto.strip():
        await ctx.send("Adjunta un `.pdf`, `.txt`, `.py`, `.ino` o `.md` con texto legible.")
        return
    mem = cargar_json(ARCHIVO_MEMORIA, {})
    uid = asegurar_memoria(mem, ctx.author.id)
    mem[uid]["guia_nombre"] = nombre
    mem[uid]["guia_texto"] = texto[:12000]
    guardar_json(ARCHIVO_MEMORIA, mem)
    sumar_xp(ctx.author.id, 15)
    await ctx.send(f"Guía **{nombre}** cargada en memoria.")

@bot.command()
async def resumir(ctx, *, modo: str = "resumen"):
    nombre, texto = await extraer_adjunto(ctx)
    mem = cargar_json(ARCHIVO_MEMORIA, {})
    uid = asegurar_memoria(mem, ctx.author.id)
    if not texto:
        nombre, texto = mem[uid]["guia_nombre"], mem[uid]["guia_texto"]
    if not texto:
        await ctx.send("Adjunta un archivo o usa `$cargar_guia`.")
        return
    async with ctx.typing():
        prompt = (
            f"Genera 5 preguntas tipo examen basadas en:\n\n{texto[:7000]}"
            if "pregunta" in modo.lower() or "examen" in modo.lower()
            else f"Resume en español en viñetas claras:\n\n{texto[:7000]}"
        )
        resp = ask_ollama(prompt)
        sumar_xp(ctx.author.id, 20)
        await enviar_largo(ctx, f"Análisis — {nombre}", resp, nombre_archivo="resumen.md")

@bot.command()
async def quiz(ctx, *, tema: str = "guia"):
    mem = cargar_json(ARCHIVO_MEMORIA, {})
    uid = asegurar_memoria(mem, ctx.author.id)
    ctx_guia = mem[uid]["guia_texto"][:4000] if (tema.lower() == "guia" and mem[uid]["guia_texto"]) else ""
    async with ctx.typing():
        prompt = (
            f"Crea 3 preguntas cortas basadas en esta guía. Respuestas en ||spoiler||:\n\n{ctx_guia}"
            if ctx_guia else f"Crea 3 preguntas cortas sobre '{tema}'. Respuestas en ||spoiler||."
        )
        resp = ask_ollama(prompt)
        mem[uid]["quizzes_hechos"] += 1
        guardar_json(ARCHIVO_MEMORIA, mem)
        sumar_xp(ctx.author.id, 15)
        await enviar_largo(ctx, f"Quiz — {tema}", resp, nombre_archivo="quiz.md")

@bot.command()
async def dudas(ctx, *, pregunta: str = ""):
    if not pregunta:
        await ctx.send("Uso: `$dudas [pregunta]`")
        return
    mem = cargar_json(ARCHIVO_MEMORIA, {})
    uid = asegurar_memoria(mem, ctx.author.id)
    proy = mem[uid]["proyecto_activo"]
    guia = mem[uid]["guia_texto"][:4500]
    async with ctx.typing():
        prompt = f"Proyecto activo: {proy}.\nGuía:\n{guia}\n\nPregunta: {pregunta}" if guia else f"Proyecto activo: {proy}. {pregunta}"
        resp = ask_ollama(prompt)
        await enviar_largo(ctx, "Dudas", resp, nombre_archivo="dudas.md")

@bot.command()
async def debug(ctx, *, error_texto: str = ""):
    if not error_texto:
        await ctx.send("Uso: `$debug [error]`")
        return
    mem = cargar_json(ARCHIVO_MEMORIA, {})
    uid = asegurar_memoria(mem, ctx.author.id)
    proy = mem[uid]["proyecto_activo"]
    recientes = [e["resumen"] for e in mem[uid]["errores"][-3:]]
    async with ctx.typing():
        prompt = (
            f"Proyecto: {proy}. Errores previos: {recientes}\n"
            f"Analiza: 1) causa probable, 2) arreglo mínimo, 3) si repite patrón:\n{error_texto[:3000]}"
        )
        resp = ask_ollama(prompt)
        mem[uid]["errores"].append({"fecha": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "resumen": error_texto[:120]})
        mem[uid]["errores"] = mem[uid]["errores"][-25:]
        guardar_json(ARCHIVO_MEMORIA, mem)
        await enviar_largo(ctx, "Diagnóstico $debug", resp, nombre_archivo="debug.md")

@bot.command()
async def revisar(ctx, *, extra: str = ""):
    nombre, codigo = await extraer_adjunto(ctx)
    contenido = codigo or extra
    if not contenido:
        await ctx.send("Adjunta `.py`/`.ino` o pega código.")
        return
    async with ctx.typing():
        resp = ask_ollama(f"Revisa este código ({nombre or 'fragmento'}) buscando bugs, pines y mejoras:\n\n{contenido[:6500]}")
        await enviar_largo(ctx, f"Revisión — {nombre or 'código'}", resp, nombre_archivo="revision.md")

# =========================================================
# ELECTRÓNICA, MATES Y CIENCIA
# =========================================================

def parse_kv(args):
    out = {}
    for a in args:
        if "=" in a:
            k, v = a.lower().split("=", 1)
            try:
                out[k.strip()] = float(v.strip())
            except ValueError:
                pass
    return out

@bot.command()
async def ohm(ctx, *args):
    d = parse_kv(args)
    v, i, r, p = d.get("v"), d.get("i"), d.get("r"), d.get("p")
    if sum(x is not None for x in (v, i, r, p)) < 2:
        await ctx.send("Uso: `$ohm v=12 r=220`")
        return
    if v is None and i is not None and r is not None: v = i * r
    if i is None and v is not None and r: i = v / r
    if r is None and v is not None and i: r = v / i
    if p is None and v is not None and i is not None: p = v * i
    if v is None and p is not None and r is not None and r >= 0: v = math.sqrt(p * r)
    if i is None and p is not None and r: i = math.sqrt(p / r)
    if r is None and v is not None and p: r = (v ** 2) / p
    embed = discord.Embed(title="⚡ Ley de Ohm", color=discord.Color.orange())
    embed.add_field(name="V", value=f"{v:.4f} V" if v is not None else "—")
    embed.add_field(name="I", value=f"{i:.4f} A" if i is not None else "—")
    embed.add_field(name="R", value=fmt_ohm(r) if r is not None else "—")
    embed.add_field(name="P", value=f"{p:.4f} W" if p is not None else "—")
    await ctx.send(embed=embed)

@bot.command()
async def divisor(ctx, *args):
    d = parse_kv(args)
    vin, vout = d.get("vin"), d.get("vout")
    if not vin or not vout or not (0 < vout < vin):
        await ctx.send("Uso: `$divisor vin=12 vout=3.3`")
        return
    ratio_obj = vout / vin
    serie = resistencias_e24(1, 5)
    _, r1, r2 = min(
        ((abs((r2 / (r1 + r2)) - ratio_obj), r1, r2) for r1 in serie for r2 in serie),
        key=lambda x: x[0]
    )
    await ctx.send(f"R1={fmt_ohm(r1)} • R2={fmt_ohm(r2)} • Vout real=**{vin*(r2/(r1+r2)):.3f} V**")

@bot.command()
async def led(ctx, *args):
    d = parse_kv(args)
    vs = d.get("vs")
    vf = d.get("vf", 2.0)
    if_ma = d.get("if_ma", 20.0)
    if vs is None or vs <= vf or if_ma <= 0:
        await ctx.send("Uso: `$led vs=5 vf=2.0 if_ma=20`")
        return
    r_ideal = (vs - vf) / (if_ma / 1000.0)
    await ctx.send(f"R ideal={fmt_ohm(r_ideal)} • E24=**{fmt_ohm(r_e24_superior(r_ideal))}**")

@bot.command()
async def servo_pwr(ctx, cantidad: int = 0, corriente_a: float = 1.5):
    if cantidad <= 0 or corriente_a <= 0:
        await ctx.send("Uso: `$servo_pwr 6 1.5`")
        return
    nom = cantidad * corriente_a
    pico = nom * 1.6
    await ctx.send(f"Nominal: **{nom:.2f} A** • Pico: **{pico:.2f} A** • Fuente sugerida: **{pico*1.25:.2f} A**")

@bot.command()
async def pinout(ctx, *, comp: str = ""):
    k = comp.lower().strip()
    if k in PINOUTS_RAPIDOS:
        await ctx.send(PINOUTS_RAPIDOS[k])
        return
    if not k:
        await ctx.send("Disponibles: `arduino`, `esp32`, `pca9685`, `hc-sr04`, `mpu6050`, `l298n`.")
        return
    async with ctx.typing():
        await enviar_largo(ctx, f"Pinout — {comp}", ask_ollama(f"Pinout breve y riesgos de {comp}:"))

@bot.command()
async def unidades(ctx, valor: float = None, o: str = "", d: str = "", v: float = 5.0):
    if valor is None or not o or not d:
        await ctx.send("Uso: `$unidades 250 ma a` | `$unidades 25 c k` | `$unidades 10 wh mah 5`")
        return
    o, d = o.lower(), d.lower()
    if {o, d} <= {"mm", "cm", "m"}:
        m = {"mm": 0.001, "cm": 0.01, "m": 1.0}
        await ctx.send(f"**{(valor * m[o]) / m[d]:.4f} {d}**")
    elif {o, d} <= {"ma", "a"}:
        val = (valor * 0.001 if o == "ma" else valor) * (1000 if d == "ma" else 1)
        await ctx.send(f"**{val:.4f} {d}**")
    elif {o, d} <= {"c", "k"}:
        val = valor + 273.15 if (o == "c" and d == "k") else (valor - 273.15 if (o == "k" and d == "c") else valor)
        await ctx.send(f"**{val:.2f} {d.upper()}**")
    elif {o, d} == {"wh", "mah"} and v > 0:
        val = (valor * 1000.0 / v) if o == "wh" else (valor * v / 1000.0)
        await ctx.send(f"**{val:.2f} {d}** (@ {v}V)")
    else:
        await ctx.send("Conversión no soportada.")

@bot.command()
async def pasoapaso(ctx, *, problema: str = ""):
    if not problema:
        await ctx.send("Uso: `$pasoapaso resuelve 2x + 5 = 17`")
        return
    async with ctx.typing():
        await enviar_largo(ctx, "Paso a paso", ask_ollama(f"Resuelve sin saltarte álgebra:\n{problema}"), nombre_archivo="pasoapaso.md")

@bot.command()
async def formula(ctx, *, tema: str = ""):
    if not tema:
        await ctx.send("Uso: `$formula ley de ohm`")
        return
    async with ctx.typing():
        await enviar_largo(ctx, f"Fórmula — {tema}", ask_ollama(f"Explica fórmula, variables y 1 ejemplo de: {tema}"))

@bot.command()
async def ia(ctx, *, pregunta: str = ""):
    if not pregunta:
        await ctx.send("Uso: `$ia [pregunta]`")
        return
    mem = cargar_json(ARCHIVO_MEMORIA, {})
    proy = mem.get(str(ctx.author.id), {}).get("proyecto_activo", "HEXAPOD")
    async with ctx.typing():
        await enviar_largo(ctx, "IA Local", ask_ollama(f"[Contexto: {proy}] {pregunta}"))

@bot.command()
async def nasa(ctx):
    data = get_nasa_apod()
    embed = discord.Embed(title=f"🚀 {data.get('title','')}", description=data.get("explanation","")[:1000], color=discord.Color.dark_blue())
    if data.get("media_type") == "image" and data.get("url"):
        embed.set_image(url=data["url"])
    await ctx.send(embed=embed)

@bot.command()
async def astronautas(ctx):
    data = get_astronauts()
    lineas = [f"**{data.get('number',0)}** en el espacio:"] + [f"- {p['name']} ({p['craft']})" for p in data.get("people", [])]
    await ctx.send("\n".join(lineas))

@bot.command()
async def dato(ctx):
    await ctx.send(f"**Dato:** {get_random_fact()}")

@bot.command()
async def ayuda(ctx):
    await ctx.send(embed=embed_argo_inicio(), view=ArgoMenuView(ctx.author.id))


bot.run("token de discord")

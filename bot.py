import asyncio
from datetime import timedelta
import io
import threading
import time
import os
import re
import unicodedata
import edge_tts
from flask import Flask
import discord
from discord.ext import commands, tasks
from PIL import Image, ImageDraw, ImageFont, ImageOps

# --- CONFIGURACIÓN DE FLASK (Servidor Web para Render / Mantener Vivo) ---
app = Flask('')

@app.route('/')
def home():
    return "Bot está vivo!",200

@app.route('/status')
def status():
    return "OK"

# --- AJUSTES (se cambian en Render > Environment) ---
def env_id(nombre, defecto=0):
    return int(os.getenv(nombre) or defecto)

STAFF_ROLE_ID = env_id("STAFF_ROLE_ID")
CANAL_BIENVENIDA_ID = env_id("CANAL_BIENVENIDA_ID", 1508947735561371720)
ROL_NUEVOS_ID = env_id("ROL_NUEVOS_ID", 1503573657950097479)
CANAL_CREAR_VOZ_ID = env_id("CANAL_CREAR_VOZ_ID")
CANAL_STATS_ID = env_id("CANAL_STATS_ID")
CANAL_BOOSTS_ID = env_id("CANAL_BOOSTS_ID")
CANAL_PUBLICIDAD_ID = env_id("CANAL_PUBLICIDAD_ID")
CANAL_TICKETS_ID = env_id("CANAL_TICKETS_ID")
CANAL_STATS_TOTAL_ID = int(os.getenv("CANAL_STATS_TOTAL_ID") or 0)

WEB_URL = os.getenv("WEB_URL", "")
HORAS_PUBLICIDAD = float(os.getenv("HORAS_PUBLICIDAD") or 6)
MENSAJE_PUBLICIDAD = "🍌 ¡Visita nuestra página web y entérate de todo!"
PIE_TICKETS = "No abras tickets innecesarios • Máximo 1 ticket por persona"

_stats_lock = asyncio.Lock()
PREFIJO_SALA = "🔊│"  # así reconoce el bot las salas temporales

# --- TIPO DE LETRA ---
# Opciones: mono, sans, negrita, cursiva
ESTILO_LETRA = os.getenv("ESTILO_LETRA", "normal")
ESTILOS = {  # código Unicode de la A, la a y el 0
    "mono": (0x1D670, 0x1D68A, 0x1D7F6),
    "sans": (0x1D5A0, 0x1D5BA, 0x1D7E2),
    "negrita": (0x1D5D4, 0x1D5EE, 0x1D7EC),
    "cursiva": (0x1D608, 0x1D622, None),
}
# Lo que NO se debe transformar: menciones, emojis, links, código y comandos
NO_TOCAR = re.compile(
    r"(<a?:\w+:\d+>|<[@#][!&]?\d+>|<t:\d+(?::\w)?>|https?://\S+|discord\.gg/\S+"
    r"|`[^`]*`|@everyone|@here|![a-z_]+)"
)

def f(texto):
    """Aplica el tipo de letra del bot a un texto."""
    estilo = (ESTILO_LETRA or "normal").strip().lower()
    if estilo in ("normal", "none", "off", "sin"):
        return str(texto)
    mayus, minus, cero = ESTILOS.get(estilo, ESTILOS["mono"])
    tabla = {ord("A") + i: mayus + i for i in range(26)}
    tabla.update({ord("a") + i: minus + i for i in range(26)})
    if cero:
        tabla.update({ord("0") + i: cero + i for i in range(10)})
    partes = NO_TOCAR.split(str(texto))
    # Las posiciones impares son las protegidas
    return "".join(
        p if i % 2 else unicodedata.normalize("NFD", p).translate(tabla)
        for i, p in enumerate(partes)
    )

def crear_embed(titulo, descripcion, color, pie="Plátano-Bot"):
    embed = discord.Embed(title=f(titulo), description=f(descripcion), color=color)
    embed.set_footer(text=f(pie))
    return embed

def es_staff(member):
    return (
        member.id == member.guild.owner_id
        or member.guild_permissions.administrator
        or any(r.id == STAFF_ROLE_ID for r in member.roles)
    )

# --- CONFIGURACIÓN DEL BOT ---
intents = discord.Intents.default()
intents.message_content = True
intents.members = True  # Habilitado para detectar nuevos miembros
intents.voice_states = True

class PlatanoBot(commands.Bot):

    async def setup_hook(self):
        # Vistas persistentes: los botones siguen funcionando tras reiniciar
        self.add_view(PanelTicketsView())
        self.add_view(GestionTicketView())
        self.add_view(RenombrarSalaView())
        publicidad.start()
        loop_contadores_voz.start()

bot = PlatanoBot(command_prefix="!", intents=intents, help_command=None)

# 🔒 SEGURIDAD Y DEPURACIÓN
palabras_prohibidas = ["dox", "doxeo", "raid", "raideo"]
# \b = palabra completa (para no borrar "paradoxa", por ejemplo)
regex_prohibidas = re.compile(r"\b(" + "|".join(palabras_prohibidas) + r")\b")
usuarios_mensajes = {}

# =====================================================================
# TICKETS
# =====================================================================
TIPOS_TICKET = {
    "soporte": ("Soporte", "🛠️", "Dudas o problemas con el servidor",
                "¿En qué necesitas ayuda?"),
    "reporte": ("Reporte (jugador o staff)", "🚨", "Reporta a un jugador o a un staff",
                "¿A quién reportas, qué pasó y pruebas?"),
    "postulacion": ("Postulaciones", "📋", "Postula para formar parte del equipo",
                    "Edad, experiencia y a qué postulas"),
    "respaldo": ("Respaldo", "🛡️", "Solicita un respaldo",
                 "¿Qué respaldo necesitas?"),
}

class GestionTicketView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label=f("Cerrar Ticket"),
        style=discord.ButtonStyle.danger,
        emoji="🔒",
        custom_id="btn_cerrar_ticket",
    )
    async def cerrar_ticket(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        canal = interaction.channel
        if not isinstance(canal, discord.TextChannel) or not canal.name.startswith("ticket-"):
            return await interaction.response.send_message(
                f("⚠️ Este botón solo funciona dentro de un canal de ticket."),
                ephemeral=True,
            )

        await interaction.response.send_message(f(
            f"🔒 Ticket cerrado por {interaction.user.mention}. Eliminando canal"
            " en 3 segundos..."
        ))
        await asyncio.sleep(3)
        try:
            await canal.delete(reason=f"Ticket cerrado por {interaction.user}")
        except discord.Forbidden:
            await canal.send(f("❌ No tengo permisos para eliminar este canal de ticket."))
        except Exception as e:
            print(f"❌ Error al eliminar ticket: {e}")

class TicketModal(discord.ui.Modal):

    def __init__(self, tipo):
        nombre, _, _, pregunta = TIPOS_TICKET[tipo]
        super().__init__(title=nombre)
        self.tipo = tipo
        self.asunto = discord.ui.TextInput(label="Asunto", min_length=3, max_length=80)
        self.detalle = discord.ui.TextInput(
            label=pregunta,
            style=discord.TextStyle.long,
            min_length=10,
            max_length=800,
        )
        self.add_item(self.asunto)
        self.add_item(self.detalle)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        topic_tag = f"ticket_owner:{interaction.user.id}"

        # Evitar que un mismo usuario abra múltiples tickets activos
        for ch in guild.text_channels:
            if ch.name.startswith("ticket-") and ch.topic and ch.topic.endswith(topic_tag):
                return await interaction.followup.send(f(
                    f"⚠️ Ya tienes un ticket abierto en {ch.mention}. Ciérralo"
                    " antes de abrir otro."
                ), ephemeral=True)

        acceso = discord.PermissionOverwrite(
            read_messages=True, send_messages=True, attach_files=True
        )
        permisos = {
            guild.default_role: discord.PermissionOverwrite(read_messages=False),
            interaction.user: acceso,
            guild.me: discord.PermissionOverwrite(
                read_messages=True, send_messages=True, manage_channels=True
            ),
        }
        rol_staff = guild.get_role(STAFF_ROLE_ID)
        if rol_staff:
            permisos[rol_staff] = acceso

        numeros = [0]
        for ch in guild.text_channels:
            encontrado = re.fullmatch(r"ticket-\w+-(\d+)", ch.name)
            if encontrado:
                numeros.append(int(encontrado.group(1)))
        numero = max(numeros) + 1

        nombre, emoji, _, _ = TIPOS_TICKET[self.tipo]
        try:
            canal_ticket = await guild.create_text_channel(
                name=f"ticket-{self.tipo}-{numero}",
                overwrites=permisos,
                topic=f"{nombre} de {interaction.user.name} | {topic_tag}",
            )
        except discord.Forbidden:
            return await interaction.followup.send(
                f("❌ El bot no tiene permisos para crear canales."), ephemeral=True
            )

        embed = crear_embed(
            f"{emoji} {nombre} #{numero}",
            f"Hola {interaction.user.mention}, un miembro del staff te atenderá lo"
            " antes posible.\n\nUsa el botón **🔒 Cerrar Ticket** cuando hayas"
            " terminado.",
            discord.Color.green(),
        )
        # El texto del usuario se deja normal para que el staff lo lea bien
        embed.add_field(name=f("📌 Asunto"), value=self.asunto.value, inline=False)
        embed.add_field(name=f("📝 Detalle"), value=self.detalle.value, inline=False)

        await canal_ticket.send(
            content=interaction.user.mention, embed=embed, view=GestionTicketView()
        )
        await interaction.followup.send(
            f(f"✅ ¡Ticket creado! Ve a tu canal privado: {canal_ticket.mention}"),
            ephemeral=True,
        )

class PanelTicketsView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.select(
        custom_id="menu_tickets",
        placeholder=f("Selecciona el tipo de ticket"),
        options=[
            discord.SelectOption(label=f(n), value=clave, emoji=e, description=f(d))
            for clave, (n, e, d, _) in TIPOS_TICKET.items()
        ],
    )
    async def elegir(self, interaction: discord.Interaction, select: discord.ui.Select):
        await interaction.response.send_modal(TicketModal(select.values[0]))
        # Reinicia el menú para que se pueda volver a elegir la misma opción
        await interaction.message.edit(view=PanelTicketsView())

# =====================================================================
# SALAS DE VOZ TEMPORALES
# =====================================================================
class NombreSalaModal(discord.ui.Modal, title="Nombre de tu sala"):
    nombre = discord.ui.TextInput(label="¿Cómo se llamará?", min_length=1, max_length=40)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await interaction.channel.edit(name=f"{PREFIJO_SALA}{self.nombre.value}")
        await interaction.followup.send(f("✅ Nombre cambiado."), ephemeral=True)

class RenombrarSalaView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label=f("Poner nombre"),
        style=discord.ButtonStyle.primary,
        emoji="✏️",
        custom_id="btn_nombre_sala",
    )
    async def nombrar(self, interaction: discord.Interaction, button: discord.ui.Button):
        # El dueño es la persona mencionada en el mensaje del botón
        if interaction.user not in interaction.message.mentions:
            return await interaction.response.send_message(
                f("⚠️ Solo quien creó la sala puede cambiar el nombre."), ephemeral=True
            )
        await interaction.response.send_modal(NombreSalaModal())

def es_sala_temporal(canal):
    return (
        isinstance(canal, discord.VoiceChannel)
        and canal.id != CANAL_CREAR_VOZ_ID
        and canal.name.startswith(PREFIJO_SALA)
    )

async def borrar_si_vacia(canal):
    if not es_sala_temporal(canal) or any(not m.bot for m in canal.members):
        return
    try:
        voz = canal.guild.voice_client
        if voz and voz.channel == canal:  # el bot se quedó solo por el TTS
            await voz.disconnect()
        await canal.delete(reason="Sala temporal vacía")
    except discord.NotFound:
        pass
    except discord.Forbidden:
        print(f"❌ Sin permisos para eliminar la sala: {canal.name}")

@bot.event
async def on_voice_state_update(member, before, after):
    if before.channel == after.channel:  # solo se silenció, etc.
        return

    if before.channel:
        await borrar_si_vacia(before.channel)

    if after.channel and after.channel.id == CANAL_CREAR_VOZ_ID and not member.bot:
        try:
            sala = await member.guild.create_voice_channel(
                name=f"{PREFIJO_SALA}Sala de {member.display_name}",
                category=after.channel.category,
            )
        except discord.Forbidden:
            return print("❌ Falta el permiso Gestionar canales.")
        try:
            await member.move_to(sala)
        except discord.HTTPException as e:  # salió antes o falta Mover miembros
            print(f"❌ No pude mover a {member}: {e}")
            return await sala.delete()
        await sala.send(
            f(f"🎙️ {member.mention}, esta es tu sala. Ponle el nombre que quieras:"),
            view=RenombrarSalaView(),
        )

async def actualizar_contador_voz(guild: discord.Guild):
    async with _stats_lock:
        if guild.chunked is False:
            try:
                await guild.chunk(cache=True)
            except discord.HTTPException:
                pass
        total = guild.member_count or len(guild.members)
        bots = sum(1 for m in guild.members if m.bot)
        humanos = max(0, total - bots)

        objetivos = [
            (CANAL_STATS_TOTAL_ID, f"👤ᴍɪᴇᴍʙʀᴏꜱ: {humanos}")
        ]

        for canal_id, nuevo_nombre in objetivos:
            if not canal_id:
                continue
            canal = guild.get_channel(canal_id)
            if isinstance(canal, discord.VoiceChannel) and canal.name != nuevo_nombre:
                try:
                    await canal.edit(name= nuevo_nombre, reason = "Contador automático de miembros")
                except discord.HTTPException as e:
                    print(f"⚠️ No se pudo renombrar {canal_id}: {e}")

@tasks.loop(minutes=10)
async def loop_contadores_voz():
    for guild in bot.guilds:
        await actualizar_contador_voz(guild)

@loop_contadores_voz.before_loop
async def antes_contadores_voz():
    await bot.wait_until_ready()
    
# =====================================================================
# ESTADÍSTICAS
# Cada entrada/salida se guarda como mensaje en el canal privado, así no
# se pierde nada cuando Render reinicia (su disco gratuito se borra).
# =====================================================================
async def registrar(guild_id, icono, usuario, accion):
    canal = bot.get_channel(CANAL_STATS_ID)
    if canal and canal.guild.id == guild_id:
        nombre = discord.utils.escape_markdown(usuario.name)
        await canal.send(
            f"{icono} {usuario.mention} " + f(f"({nombre}) {accion}"),
            allowed_mentions=discord.AllowedMentions.none(),
        )

@bot.event
async def on_raw_member_remove(payload):
    await registrar(payload.guild_id, "📤", payload.user, "salió")

@bot.command()
@commands.guild_only()
async def stats(ctx, dias: int = 7):
    if not es_staff(ctx.author) or ctx.channel.id != CANAL_STATS_ID:
        return
    dias = max(1, min(dias, 90))
    desde = discord.utils.utcnow() - timedelta(days=dias)

    altas, bajas = [], []
    async for msg in ctx.channel.history(limit=None, after=desde):
        if msg.author != bot.user:
            continue
        if msg.content.startswith("📥"):
            altas.append(msg.content)
        elif msg.content.startswith("📤"):
            bajas.append(msg.content)

    conteo = await bot.fetch_guild(ctx.guild.id, with_counts=True)
    bots = sum(m.bot for m in ctx.guild.members)

    def lista(datos):  # solo las 10 más recientes
        return "\n".join(datos[-10:]) or f("Nadie")

    embed = crear_embed(
        f"📊 Estadísticas (últimos {dias} días)", "", discord.Color.gold()
    )
    embed.description = "\n".join([
        f(f"👥 Miembros en total: {ctx.guild.member_count} ({bots} bots)"),
        f(f"🟢 Conectados ahora: {conteo.approximate_presence_count}"),
        f(f"📥 Nuevos: {len(altas)}"),
        f(f"📤 Se fueron: {len(bajas)}"),
        "", f("**Últimos en entrar**"), lista(altas),
        "", f("**Últimos en salir**"), lista(bajas),
    ])
    await ctx.send(embed=embed)

# =====================================================================
# PUBLICIDAD
# Revisa cada 5 minutos y publica solo si ya pasó el tiempo. Así los
# reinicios de Render no repiten el anuncio.
# =====================================================================
@tasks.loop(minutes=5)
async def publicidad():
    canal = bot.get_channel(CANAL_PUBLICIDAD_ID)
    if not canal or not WEB_URL:
        return
    try:
        limite = discord.utils.utcnow() - timedelta(hours=HORAS_PUBLICIDAD)
        async for msg in canal.history(limit=None, after=limite):
            if msg.author == bot.user and WEB_URL in msg.content:
                return
        await canal.send(f"{f(MENSAJE_PUBLICIDAD)}\n{WEB_URL}")
    except discord.HTTPException as e:
        print(f"❌ Error en publicidad: {e}")

@publicidad.before_loop
async def antes_de_publicidad():
    await bot.wait_until_ready()

# =====================================================================
# EVENTOS
# =====================================================================
@bot.event
async def on_ready():
    # Borra salas que quedaron vacías mientras el bot estaba apagado
    for guild in bot.guilds:
        for canal in guild.voice_channels:
            await borrar_si_vacia(canal)
    print(f"✅ Bot conectado como {bot.user}")

@bot.event
async def on_member_join(member):
    guild = member.guild
    await registrar(guild.id, "📥", member, "entró")

    role = guild.get_role(ROL_NUEVOS_ID)
    if role:
        try:
            await member.add_roles(role)
        except discord.Forbidden:
            print(f"❌ No puedo dar el rol. ¿Mi rol está encima de '{role.name}'?")

    canal_bienvenida = guild.get_channel(CANAL_BIENVENIDA_ID)
    if canal_bienvenida:
        try:
            archivo_banner = None
            for extension in [
                "banner.png",
                "banner.jpg",
                "banner.jpeg",
                "Banner.jpg",
            ]:
                if os.path.exists(extension):
                    archivo_banner = extension
                    break

            if archivo_banner:
                background = Image.open(archivo_banner).convert("RGBA")
            else:
                background = Image.new(
                    "RGBA", (800, 400), color=(44, 47, 51, 255)
                )

            datos_avatar = await member.display_avatar.read()
            avatar_img = Image.open(io.BytesIO(datos_avatar)).convert("RGBA")

            avatar_size = (100, 100)
            avatar_img = avatar_img.resize(
                avatar_size, Image.Resampling.LANCZOS
            )

            mascara = Image.new("L", avatar_size, 0)
            draw_mask = ImageDraw.Draw(mascara)
            draw_mask.ellipse((0, 0) + avatar_size, fill=255)

            avatar_circular = ImageOps.fit(
                avatar_img, avatar_size, centering=(0.5, 0.5)
            )
            avatar_circular.putalpha(mascara)

            posicion_avatar = (160, 100)
            background.paste(avatar_circular, posicion_avatar, avatar_circular)

            draw = ImageDraw.Draw(background)

            color_borde = (255, 204, 0, 255)
            grosor_borde = 4

            x0 = posicion_avatar[0] - grosor_borde // 2
            y0 = posicion_avatar[1] - grosor_borde // 2
            x1 = posicion_avatar[0] + avatar_size[0] + grosor_borde // 2
            y1 = posicion_avatar[1] + avatar_size[1] + grosor_borde // 2

            draw.ellipse(
                [x0, y0, x1, y1], outline=color_borde, width=grosor_borde
            )

            texto_bienvenida = f"¡Bienvenido, {member.name}!"
            texto_miembro = f"Miembro #{len(guild.members)}"

            try:
                fuente_principal = ImageFont.truetype("BILLO___.TTF", 26)
                fuente_secundaria = ImageFont.truetype("BILLO___.TTF", 28)
            except IOError:
                try:
                    fuente_principal = ImageFont.truetype("impact.ttf", 28)
                    fuente_secundaria = ImageFont.truetype("impact.ttf", 18)
                except IOError:
                    fuente_principal = ImageFont.load_default()
                    fuente_secundaria = ImageFont.load_default()

            pos_x_texto = 70
            draw.text(
                (pos_x_texto, 250),
                texto_bienvenida,
                fill=(255, 255, 255, 255),
                anchor="ls",
                font=fuente_principal,
            )
            draw.text(
                (100, 285),
                texto_miembro,
                fill=(255, 204, 0, 255),
                anchor="ls",
                font=fuente_secundaria,
            )

            img_byte_arr = io.BytesIO()
            background.save(img_byte_arr, format="PNG")
            img_byte_arr.seek(0)

            archivo_discord = discord.File(
                fp=img_byte_arr, filename="bienvenida.png"
            )
            mensaje_personalizado = f(
                f"¡Hola {member.mention}! Bienvenido a **{guild.name}**"
            )

            await canal_bienvenida.send(
                content=mensaje_personalizado, file=archivo_discord
            )

        except Exception as e:
            print(f"Error al generar el banner de bienvenida: {e}")

@bot.event
async def on_message(message):
    if message.author == bot.user:
        return

    # 🚀 Boosts: Discord envía un mensaje de sistema por cada mejora.
    # Va antes del antispam para que varios boosts seguidos no silencien a nadie.
    if message.type in (
        discord.MessageType.premium_guild_subscription,
        discord.MessageType.premium_guild_tier_1,
        discord.MessageType.premium_guild_tier_2,
        discord.MessageType.premium_guild_tier_3,
    ):
        canal = bot.get_channel(CANAL_BOOSTS_ID)
        if canal and canal.guild == message.guild:
            await canal.send(embed=crear_embed(
                "🚀 ¡Nueva mejora del servidor!",
                f"¡Muchísimas gracias {message.author.mention} por mejorar el"
                f" servidor! 💜\nYa llevamos **{message.guild.premium_subscription_count}**"
                " mejoras.",
                discord.Color.magenta(),
            ), content=message.author.mention)
        return

    contenido = message.content.lower()

    # 🛡️ Filtros de Seguridad (Mensajes prohibidos)
    if regex_prohibidas.search(contenido):
        try:
            await message.delete()
        except discord.HTTPException:
            pass
        return await message.channel.send(
            f(f"{message.author.mention} 🚫 Mensaje prohibido."), delete_after=5
        )

    # ⏳ Control Antispam
    if not message.author.bot:
        ahora = time.time()
        recientes = [
            t for t in usuarios_mensajes.get(message.author.id, []) if ahora - t < 5
        ] + [ahora]
        usuarios_mensajes[message.author.id] = recientes

        if len(recientes) > 5:
            try:
                await message.author.timeout(
                    timedelta(minutes=10), reason="Spam detectado"
                )
                await message.channel.send(f(
                    f"🚫 {message.author.mention} ha sido silenciado 10 min por spam."
                ))
            except (discord.HTTPException, AttributeError):
                pass
            return

    # Procesar Comandos
    await bot.process_commands(message)

# --- COMANDOS DEL BOT ---

@bot.command()
@commands.guild_only()
async def soporte(ctx):
    """Publica el panel de tickets (solo staff y solo en su canal)."""
    if not es_staff(ctx.author) or ctx.channel.id != CANAL_TICKETS_ID:
        return

    embed = crear_embed(
        "",  # Dejamos el título del embed vacío para usar el encabezado grande (#) abajo
        "# 🎫 **CENTRO DE SOPORTE**\n"
        "ʙɪᴇɴᴠᴇɴɪᴅᴏ ᴀʟ sɪsᴛᴇᴍᴀ ᴅᴇ ᴛɪᴄᴋᴇᴛs. sᴇʟᴇᴄᴄɪᴏɴᴀ ᴇɴ ᴇʟ ᴍᴇɴᴜ́ ᴅᴇ ᴀʙᴀᴊᴏ ᴇʟ ᴍᴏᴛɪᴠᴏ ᴅᴇ ᴛᴜ ᴄᴏɴsᴜʟᴛᴀ.\n\n"
        "## 🌟 **CATEGORÍAS DISPONIBLES**\n\n"
        "🛠️ **SOPORTE**\n"
        "sᴇʟᴇᴄᴄɪᴏɴᴀ ᴘᴀʀᴀ ʀᴇᴄɪʙɪʀ sᴏᴘᴏʀᴛᴇ ɢᴇɴᴇʀᴀʟ.\n\n"
        "🚨 **REPORTES**\n"
        "sᴇʟᴇᴄᴄɪᴏɴᴀ ᴘᴀʀᴀ ʀᴇᴘᴏʀᴛᴀʀ ᴀ ᴜɴ ᴊᴜɢᴀᴅᴏʀ ᴏ ᴍɪᴇᴍʙʀᴏ ᴅᴇʟ sᴛᴀꜰꜰ.\n\n"
        "📋 **POSTULACIONES**\n"
        "sᴇʟᴇᴄᴄɪᴏɴᴀ ᴘᴀʀᴀ ᴘᴏsᴛᴜʟᴀʀᴛᴇ ᴄᴏᴍᴏ sᴛᴀꜰꜰ ᴅᴇʟ sᴇʀᴠɪᴅᴏʀ.\n\n"
        "🛡️ **RESPALDO**\n"
        "sᴇʟᴇᴄᴄɪᴏɴᴀ sɪ ɴᴇᴄᴇsɪᴛᴀs ᴀʏᴜᴅᴀ ᴄᴏɴ ᴛᴜ ᴄᴜᴇɴᴛᴀ ᴏ ʀᴇsᴘᴀʟᴅᴏ.\n\n"
        "✅ **sᴇʟᴇᴄᴄɪᴏɴᴀ ʟᴀ ᴄᴀᴛᴇɢᴏʀɪ́ᴀ ᴄᴏʀʀᴇᴄᴛᴀ** ᴘᴀʀᴀ ʀᴇᴄɪʙɪʀ ᴀʏᴜᴅᴀ ᴍᴀ́s ʀᴀ́ᴘɪᴅᴀ.\n"
        "⏳ **sᴇ́ ᴘᴀᴄɪᴇɴᴛᴇ**, ɴᴜᴇsᴛʀᴏ sᴛᴀꜰꜰ ᴛᴇ ᴀᴛᴇɴᴅᴇʀᴀ́ ʟᴏ ᴀɴᴛᴇs ᴘᴏsɪʙʟᴇ.",
        discord.Color.red(),
        pie=PIE_TICKETS,
    )
    await ctx.send(embed=embed, view=PanelTicketsView())
    try:
        await ctx.message.delete()
    except discord.HTTPException:
        pass


@bot.command(name="say", aliases=["tts"])
async def tts_say(ctx, *, texto: str):
    """Convierte texto a voz y lo reproduce en el canal del usuario."""
    if not ctx.author.voice:
        return await ctx.send(f(
            f"⚠️ {ctx.author.mention}, ¡debes estar en un canal de voz para usar"
            " este comando!"
        ))

    canal_voz = ctx.author.voice.channel
    voice_client = discord.utils.get(bot.voice_clients, guild=ctx.guild)

    if not voice_client:
        voice_client = await canal_voz.connect()
    elif voice_client.channel != canal_voz:
        await voice_client.move_to(canal_voz)

    archivo_audio = f"tts_{ctx.guild.id}.mp3"

    try:
        tts = f"{ctx.author.display_name} dice: {texto}"
        communicate = edge_tts.Communicate(tts, "es-AR-ElenaNeural")
        await communicate.save(archivo_audio)

        source_tts = discord.FFmpegPCMAudio(archivo_audio)

        def after_playing(error):
            if os.path.exists(archivo_audio):
                try:
                    os.remove(archivo_audio)
                except:
                    pass

        if voice_client.is_playing():
            voice_client.stop()

        voice_client.play(source_tts, after=after_playing)

    except Exception as e:
        await ctx.send(f(f"❌ Error al reproducir el TTS: {e}"))

# --- EJECUCIÓN SEGURA ---
TOKEN = os.getenv(
    "DISCORD_TOKEN")

def iniciar_bot():
    try:
        bot.run(TOKEN)
    except Exception as e:
        print(f"❌ Error al arrancar el bot de Discord: {e}")


if __name__ == "__main__":
    if TOKEN:
        print("🚀 Iniciando procesos en paralelo de Plátano-Bot...")

        # 1. Hilo secundario para Discord Bot
        t = threading.Thread(target=iniciar_bot)
        t.daemon = True
        t.start()

        # 2. Hilo principal para servidor Flask (Render detecta dinámicamente PORT)
        puerto = int(os.environ.get("PORT", 10000))
        try:
            app.run(
                host="0.0.0.0", port=puerto, debug=False, use_reloader=False
            )
        except KeyboardInterrupt:
            print("\n🛑 Servidor apagado localmente por el usuario.")
    else:
        print(
            "❌ ERROR: No se ha detectado la variable de entorno DISCORD_TOKEN."
        )

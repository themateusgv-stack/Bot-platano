import asyncio
from datetime import timedelta
import io
import threading
import time
import itertools
import os
import re
import unicodedata
import edge_tts
from flask import Flask
import discord
from discord.ext import commands, tasks
from PIL import Image, ImageDraw, ImageFont, ImageOps
import requests

# --- CONFIGURACIÓN DE FLASK (Servidor Web para Render / Mantener Vivo) ---
app = Flask('')

@app.route('/')
def home():
    return "Bot está vivo!",200

@app.route('/status')
def status():
    return "OK"

# --- CONFIGURACIÓN DEL BOT ---
intents = discord.Intents.default()
intents.message_content = True
intents.members = True  # Habilitado para detectar nuevos miembros
intents.voice_states = True

bot = commands.Bot(command_prefix="!", intents=intents)

# 🔒 SEGURIDAD Y DEPURACIÓN
palabras_prohibidas = ["dox", "doxeo", "raid", "raideo"]
link_regex = r"(https?://\S+|discord.gg/\S+)"
usuarios_mensajes = {}
invitaciones_cache = {}
salas_dinamicas = []

STAFF_ROLE_ID = int(os.getenv("STAFF_ROLE_ID", 0))

@bot.event
async def on_ready():
    bot.add_view(TicketConsultaView())
    bot.add_view(GestionTicketView())
    bot.add_view(SalaVozView())

    print(f"✅ Bot conectado como {bot.user}")

class GestionTicketView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Cerrar Ticket",
        style=discord.ButtonStyle.danger,
        emoji="🔒",
        custom_id="btn_cerrar_ticket",
    )
    async def cerrar_ticket(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        canal = interaction.channel
        if not isinstance(
            canal, discord.TextChannel
        ) or not canal.name.startswith("ticket-consulta-"):
            return await interaction.response.send_message(
                "⚠️ Este botón solo funciona dentro de un canal de ticket.",
                ephemeral=True,
            )

        await interaction.response.send_message(
            f"🔒 Ticket cerrado por {interaction.user.mention}. Eliminando canal"
            " en 3 segundos..."
        )
        await asyncio.sleep(3)
        try:
            await canal.delete(reason=f"Ticket cerrado por {interaction.user}")
        except discord.Forbidden:
            await canal.send(
                "❌ No tengo permisos para eliminar este canal de ticket."
            )
        except Exception as e:
            print(f"❌ Error al eliminar ticket: {e}")

class consultaModal(discord.ui.Modal, title="Formulario de Consulta"):
    asunto_consulta = discord.ui.TextInput(
        label="Asunto / tema corto",
        placeholder="Ej: Duda de evento / Reporte / Soporte",
        min_length=3,
        max_length=80,
    )
    detalle_consulta = discord.ui.TextInput(
        label="Escribe tu consulta detallada aquí",
        style=discord.TextStyle.long,
        placeholder=(
            "Escribe a detalle tu consulta para que el staff pueda ayudarte..."
        ),
        min_length=10,
        max_length=800,
    )

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        topic_tag = f"ticket_owner:{interaction.user.id}"

        # Evitar que un mismo usuario abra múltiples tickets activos
        for ch in guild.text_channels:
            if (
                ch.name.startswith("ticket-consulta-")
                and ch.topic
                and topic_tag in ch.topic
            ):
                return await interaction.response.send_message(
                    f"⚠️ Ya tienes un ticket abierto en {ch.mention}. Ciérralo"
                    " antes de abrir otro.",
                    ephemeral=True,
                )

        permisos = {
            guild.default_role: discord.PermissionOverwrite(
                read_messages=False
            ),
            interaction.user: discord.PermissionOverwrite(
                read_messages=True, send_messages=True, attach_files=True
            ),
            guild.me: discord.PermissionOverwrite(
                read_messages=True, send_messages=True, manage_channels=True
            ),
        }

        if STAFF_ROLE_ID:
            rol_staff = guild.get_role(STAFF_ROLE_ID)
            if rol_staff:
                permisos[rol_staff] = discord.PermissionOverwrite(
                    read_messages=True, send_messages=True, attach_files=True
                )

        numero_ticket = 1
        for channel in guild.channels:
            if channel.name.startswith("ticket-consulta-"):
                try:
                    num = int(channel.name.split("-")[-1])
                    if num >= numero_ticket:
                        numero_ticket = num + 1
                except ValueError:
                    pass

        try:
            canal_ticket = await guild.create_text_channel(
                name=f"ticket-consulta-{numero_ticket}",
                overwrites=permisos,
                topic=(
                    f"Consulta privada de {interaction.user.name} |"
                    f" {topic_tag}"
                ),
            )
        except discord.Forbidden:
            return await interaction.response.send_message(
                "❌ El bot no tiene permisos para crear canales de texto"
                " (`Manage Channels`).",
                ephemeral=True,
            )

        embed_soporte = discord.Embed(
            title=f"🎫 Consulta de Soporte #{numero_ticket}",
            description=(
                f"Hola {interaction.user.mention}, un miembro del staff"
                " atenderá tu consulta lo antes posible.\n\nUsa el botón"
                " **🔒 Cerrar Ticket** cuando hayas resuelto tu consulta."
            ),
            color=discord.Color.green(),
        )
        embed_soporte.add_field(
            name="📌 Asunto", value=self.asunto_consulta.value, inline=False
        )
        embed_soporte.add_field(
            name="📝 Detalle de la consulta",
            value=self.detalle_consulta.value,
            inline=False,
        )
        embed_soporte.set_footer(
            text="Plátano-Bot | Sistema de soporte",
            icon_url=guild.me.display_avatar.url,
        )

        await canal_ticket.send(
            content=interaction.user.mention,
            embed=embed_soporte,
            view=GestionTicketView(),
        )
        await interaction.response.send_message(
            f"✅ ¡Tu consulta fue creada! Ve a tu canal privado aquí:"
            f" {canal_ticket.mention}",
            ephemeral=True,
        )

class TicketConsultaView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Realizar consulta",
        style=discord.ButtonStyle.success,
        emoji="💬",
        custom_id="btn_realizar_consulta",
    )
    async def realizar_consulta(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        await interaction.response.send_modal(consultaModal())

class SalaVozView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Crear Sala de Voz",
        style=discord.ButtonStyle.primary,
        emoji="🔊",
        custom_id="btn_crear_sala_voz",
    )
    async def crear_sala(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        guild = interaction.guild

        nombre_canal = f"🔊 Sala de {interaction.user.display_name}"

        try:
            nuevo_canal = await guild.create_voice_channel(name=nombre_canal)
            salas_dinamicas.append(nuevo_canal.id)

            await interaction.response.send_message(
                f"✅ Tu sala de voz temporal ha sido creada:"
                f" {nuevo_canal.mention}\n*Se eliminará automáticamente cuando"
                " quede vacía.*",
                ephemeral=True,
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                "❌ El bot no tiene permisos para crear canales de voz.",
                ephemeral=True,
            )
        except Exception as e:
            await interaction.response.send_message(
                f"❌ Ocurrió un error: {e}", ephemeral=True
            )

@bot.event
async def on_member_join(member):
    ID_DEL_CANAL = 1508947735561371720
    ID_DEL_ROL = 1503573657950097479

    guild = member.guild

    role = member.guild.get_role(ID_DEL_ROL)
    if role:
        try:
            await member.add_roles(role)
            print(
                f"✅ Rol '{role.name}' asignado automáticamente a {member.name}"
            )
        except discord.Forbidden:
            print(
                f"❌ Error 403: El bot no tiene permisos suficientes. ¿Su rol"
                f" está por encima de '{role.name}'?"
            )
    else:
        print(
            f"❌ Error: No se encontró ningún rol con el ID {ID_DEL_ROL} en este"
            " servidor."
        )

    canal_bienvenida = guild.get_channel(ID_DEL_CANAL)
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

            avatar_url = member.display_avatar.url
            response = requests.get(avatar_url)
            avatar_img = Image.open(io.BytesIO(response.content)).convert("RGBA")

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
            mensaje_personalizado = (
                f"¡Hola {member.mention}! Bienvenido a **{guild.name}**"
            )

            await canal_bienvenida.send(
                content=mensaje_personalizado, file=archivo_discord
            )

        except Exception as e:
            print(f"Error al generar el banner de bienvenida: {e}")

@bot.event
async def on_voice_state_update(member, before, after):
    if before.channel is not None:
        canal_previo = before.channel
        if canal_previo.id in salas_dinamicas and len(canal_previo.members) == 0:
            try:
                await canal_previo.delete(reason="Sala dinámica vacía.")
                salas_dinamicas.remove(canal_previo.id)
                print(
                    f"🗑️ Sala de voz temporal '{canal_previo.name}' eliminada"
                    " por quedarse vacía."
                )
            except discord.Forbidden:
                print(
                    "❌ Sin permisos para eliminar la sala de voz vacía:"
                    f" {canal_previo.name}"
                )
            except Exception as e:
                print(f"❌ Error al intentar borrar sala dinámica: {e}")

@bot.event
async def on_message(message):
    if message.author == bot.user:
        return

    contenido = message.content.lower() if message.content else ""

    # 🛡️ Filtros de Seguridad (Mensajes prohibidos)
    for palabra in palabras_prohibidas:
        if palabra in contenido:
            try:
                await message.delete()
            except:
                pass
            return await message.channel.send(
                f"{message.author.mention} 🚫 Mensaje prohibido.", delete_after=5
            )

    # ⏳ Control Antispam
    if not message.author.bot:
        ahora = time.time()
        u_id = message.author.id
        if u_id not in usuarios_mensajes:
            usuarios_mensajes[u_id] = []

        usuarios_mensajes[u_id].append(ahora)
        usuarios_mensajes[u_id] = [
            t for t in usuarios_mensajes[u_id] if ahora - t < 5
        ]

        if len(usuarios_mensajes[u_id]) > 5:
            try:
                await message.author.timeout(
                    timedelta(minutes=10), reason="Spam detectado"
                )
                await message.channel.send(
                    f"🚫 {message.author.mention} ha sido silenciado 10 min por"
                    " spam."
                )
            except:
                pass
            return

    # Procesar Comandos
    await bot.process_commands(message)

# --- COMANDOS DEL BOT ---


@bot.command()
async def sala_voz(ctx):
    embed = discord.Embed(
        title="🔊 Canales de Voz Temporales",
        description=(
            "¿Necesitas una sala pública para hablar con tus amigos o tu"
            " team?\n\nPresiona el botón de abajo para crear una sala al"
            " instante. ¡Se borrará sola cuando todos salgan!"
        ),
        color=discord.Color.blue(),
    )
    embed.set_footer(text="Plátano-Bot • Sistema de Voz")

    await ctx.send(embed=embed, view=SalaVozView())
    try:
        await ctx.message.delete()
    except:
        pass

@bot.command()
async def soporte(ctx):
    embed = discord.Embed(
        title="⚙️ Centro de Consultas y Soporte Técnico",
        description=(
            "¿Tienes alguna duda, reporte o inconveniente con el servidor?\n\n"
            "Presiona el botón de **💬 Realizar consulta** aquí abajo para"
            " abrir un canal privado y comunicarte directamente con la"
            " administración."
        ),
        color=discord.Color.teal(),
    )
    embed.set_footer(text="Plátano-Bot • Soporte del Servidor")

    await ctx.send(embed=embed, view=TicketConsultaView())
    try:
        await ctx.message.delete()
    except:
        pass

@bot.command(name="say", aliases=["tts"])
async def tts_say(ctx, *, texto: str):
    """Convierte texto a voz y lo reproduce en el canal del usuario."""
    if not ctx.author.voice:
        return await ctx.send(
            f"⚠️ {ctx.author.mention}, ¡debes estar en un canal de voz para usar"
            " este comando!"
        )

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
        await ctx.send(f"❌ Error al reproducir el TTS: {e}")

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

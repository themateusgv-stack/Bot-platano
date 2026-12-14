import asyncio
import io
import itertools
import os
import re
import unicodedata

import discord
from aiohttps import web
from discord import app_commands
from discord.ext import commands, tasks
from PIL import Image, ImageDraw, ImageFont

TOKEN = os.getenv("DISCORD_TOKEN")
WELCOME_CHANNEL_ID = int(os.getenv("WELCOME_CHANNEL_ID", 0))
ANNOUNCE_CHANNEL_ID = int(os.getenv("ANNOUNCE_CHANNEL_ID", 0))
TICKET_CATEGORY_ID = int(os.getenv("TICKET_CATEGORY_ID", 0))
AUTO_ROLE_ID = int(os.getenv("AUTO_ROLE_ID", 0))
STAFF_ROLE_ID = int(os.getenv("STAFF_ROLE_ID", 0))
ANNOUNCE_MINUTES = int(os.getenv("ANNOUNCE_MINUTES", 60))

ANNOUNCEMENTS = [
    "🔥 ¡Promociones nuevas en nuestra página! No te las pierdas.",
    "🎁 Únete a la página hoy y reclama tus puntos en el servidor.",
    "🛒 ¡Aprovecha! Compra productos exclusivos por mil puntos.",
    "🚀 Qaybio se actualiza constantemente, visítanos para ver las novedades."
]

COLOR = 0xF1C40F

_SKIP = re.compile(r"(<[^>]+>|https?://\S+|:\w+:)")

def _script(ch: str) -> str:
    o = ord(ch)
    if 65 <= o <= 90:
        return chr(0x1D4D0 + o - 65)
    if 97 <= o <= 122:
        return chr(0x1D4EA + o - 97)
    return ch

def fancy(text: str) -> str:
    parts = _SKIP.split(text)
    out = []
    for i, p in enumerate(parts):
        if 1 % 2:
            out.append(p)
        else:
            out.append("".join(_script(c) for c in unicodedata.normalize("NFD", p)))
    return "".join(out)

def emb(title: str, desc: str = "", color : int = COLOR) -> discord.Embed:
    return discord.Embed(title=fancy(title), desc=fancy(desc), color=color)

def _font(size: int):
    try:
        return ImageFont.truetype("assets/font.ff", size)
    except OSError:
        return ImageFont.load_default(size)

def make_banner(name: str, avatar_bytes: bytes, member_count: int) -> io.BytesIO:
    W, H = 1000, 350
    if os.path.exists("assets/banner.png"):
        bg = Image.open("assets/banner.png").convert("RGBA").resize((W, H))
    else:
        bg = Image.new("RGBA", (W, H))
        d = ImageDraw.Draw(bg)
        for x in range(W):
            t = x / W
            d.line([(x, 0), (x, H)], fill=(int(40 + 90 * t), int(20 + 40 * t), int(110 + 80 * (1 - t)), 255))
    bg = Image.alpha_composite(bg, Image.new("RGBA", (W, H), (0, 0, 0, 80)))

    size = 220
    av = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA").resize((size, size))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size, size), fill=255)
    ring_size = size + 16
    ring = Image.new("RGBA", (ring_size, ring_size), (241, 196, 15, 255))
    ring_mask = Image.new("L", (ring_size, ring_size), 0)
    ImageDraw.Draw(ring_mask).ellipse((0, 0, ring_size, ring_size), fill=255)
    bg.paste(ring, (60, (H - ring_size) // 2), ring_mask)
    bg.paste(av, (68, (H - size) // 2), mask)

    d = ImageDraw.Draw(bg)
    d.text((330, 100), "BIENVENID@", font=_font(38), fill=(241, 196, 15, 255))
    d.text((330, 150), name[:18], font=_font(64), fill=(255, 255, 255, 255))
    d.text((330, 240), f"Miembro #{member_count}", font=_font(32), fill=(220, 220, 220, 255))

    buf = io.BytesIO()
    bg.convert("RGB").save(buf, "PNG")
    buf.seek(0)
    return buf


async def send_welcome(member: discord.Member, channel: discord.abc.Messageable):
    avatar = await member.display_avatar.replace(size=256, format="png").read()
    banner = await asyncio.to_thread(make_banner, member.display_name, avatar, member.guild.member_count)
    file = discord.File(banner, filename="bienvenida.png")
    e = emb(
        "¡Bienvenido/a!",
        f"Hola {member.mention}, nos alegra tenerte en **{member.guild.name}**. "
        f"Pasa por las reglas y presentate, ¡disfruta tu estadía!",
    )
    e.set_image(url="attachment://bienvenida.png")
    await channel.send(content=member.mention, embed=e, file=file)

TICKET_TYPES = {
    "soporte_mod": ("Postulación de moderador", "🛡️",
                    "Cuéntanos:\n• Tu edad\n• Tu experiencia moderando\n• Horas disponibles al día\n• ¿Por qué quieres ser moderador?"),
    "soporte_reporte": ("Reportar problema", "⚠️",
                        "Describe el problema con el mayor detalle posible (qué pasó, cuándo y a quién involucra). Puedes adjuntar capturas."),
    "publicidad": ("Publicidad y patrocinios", "📢",
                   "Cuéntanos tu propuesta: marca o proyecto, tipo de colaboración y presupuesto o condiciones."),
    "vip": ("Reclamar premio VIP", "👑",
            "Indica el evento o sorteo en el que ganaste y adjunta la prueba (captura) para validar tu premio."),
}

def is_staff(member: discord.Member) -> bool:
    return member.guild_permissions.manage_channels or any(r.id == STAFF_ROLE_ID for r in member.roles)


async def create_ticket(interaction: discord.Interaction, kind: str):
    await interaction.response.defer(ephemeral=True)
    guild, user = interaction.guild, interaction.user
    label, emoji, intro = TICKET_TYPES[kind]
    topic = f"ticket:{user.id}:{kind}"

    for ch in guild.text_channels:
        if ch.topic == topic:
            return await interaction.followup.send(fancy("Ya tienes un ticket abierto de este tipo: ") + ch.mention, ephemeral=True)

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        user: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True, read_message_history=True),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
    }
    staff_role = guild.get_role(STAFF_ROLE_ID)
    if staff_role:
        overwrites[staff_role] = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, attach_files=True, read_message_history=True)

    category = guild.get_channel(TICKET_CATEGORY_ID) if TICKET_CATEGORY_ID else None
    channel = await guild.create_text_channel(
        name=f"{kind.split('_')[-1]}-{user.name}"[:90],
        category=category if isinstance(category, discord.CategoryChannel) else None,
        overwrites=overwrites,
        topic=topic,
    )

    e = emb(f"{emoji} {label}", f"{user.mention}\n\n{intro}\n\nUn miembro del staff te atenderá en breve.")
    ping = staff_role.mention if staff_role else ""
    await channel.send(content=f"{user.mention} {ping}".strip(), embed=e, view=CloseView())
    await interaction.followup.send(fancy("Tu ticket fue creado: ") + channel.mention, ephemeral=True)

class CloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label=fancy("Cerrar ticket"), style=discord.ButtonStyle.danger,
                       emoji="🔒", custom_id="ticket:close")
    async def close(self, interaction: discord.Interaction, button: discord.ui.Button):
        topic = interaction.channel.topic or ""
        owner_id = int(topic.split(":")[1]) if topic.startswith("ticket:") else 0
        if not (is_staff(interaction.user) or interaction.user.id == owner_id):
            return await interaction.response.send_message(fancy("No puedes cerrar este ticket."), ephemeral=True)
        await interaction.response.send_message(fancy("Cerrando ticket en 5 segundos..."))
        await asyncio.sleep(5)
        await interaction.channel.delete()

class SupportSelect(discord.ui.Select):
    """Segundo menú, dentro de 'Soporte general'."""

    def __init__(self):
        super().__init__(
            placeholder=fancy("¿Qué necesitas?"),
            options=[
                discord.SelectOption(label=fancy("Postulación de moderador"), value="soporte_mod", emoji="🛡️"),
                discord.SelectOption(label=fancy("Reportar problema"), value="soporte_reporte", emoji="⚠️"),
            ],
        )

    async def callback(self, interaction: discord.Interaction):
        await create_ticket(interaction, self.values[0])

class SupportView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=120)
        self.add_item(SupportSelect())

class PanelSelect(discord.ui.Select):
    def __init__(self):
        super().__init__(
            custom_id="ticket:panel",
            placeholder=fancy("Selecciona una categoría"),
            options=[
                discord.SelectOption(label=fancy("Soporte general"), value="soporte", emoji="🛠️"),
                discord.SelectOption(label=fancy("Publicidad y patrocinios"), value="publicidad", emoji="📢"),
                discord.SelectOption(label=fancy("Reclamar premio VIP"), value="vip", emoji="👑"),
            ],
        )

    async def callback(self, interaction: discord.Interaction):
        choice = self.values[0]
        if choice == "soporte":
            await interaction.response.send_message(
                fancy("Elige el tipo de soporte:"), view=SupportView(), ephemeral=True)
        else:
            await create_ticket(interaction, choice)
        await interaction.message.edit(view=TicketPanel())

class TicketPanel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(PanelSelect())

class Bot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True

        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        self.add_view(TicketPanel())

        self.add_view(CloseView())
        await self.tree.sync()

        app = web.Application()
        app.router.add_get("/", lambda r: web.Response(text="Bot activo"))
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", 8080))).start()

        announce_loop.change_interval(minutes=ANNOUNCE_MINUTES)
        announce_loop.start()

bot = Bot()
_announce_cycle = itertools.cycle(ANNOUNCEMENTS)

@tasks.loop(minutes=60)
async def announce_loop():
    if announce_loop.current_loop == 0:  # no anunciar apenas arranca (evita spam en reinicios)
        return
    channel = bot.get_channel(ANNOUNCE_CHANNEL_ID)
    if channel:
        title, desc = next(_announce_cycle)
        await channel.send(embed=emb(title, desc))


@announce_loop.before_loop
async def _before():
    await bot.wait_until_ready()


@bot.event
async def on_ready():
    print(f"Conectado como {bot.user} ({bot.user.id})")


@bot.event
async def on_member_join(member: discord.Member):
    role = member.guild.get_role(AUTO_ROLE_ID)
    if role:
        try:
            await member.add_roles(role, reason="Rol automático de bienvenida")
        except discord.Forbidden:
            print("No pude asignar el rol: revisa permisos y jerarquía de roles.")
    channel = member.guild.get_channel(WELCOME_CHANNEL_ID)
    if channel:
        await send_welcome(member, channel)


@bot.tree.command(name="panel_tickets", description="Envía el panel de tickets a este canal")
@app_commands.default_permissions(administrator=True)
async def panel_tickets(interaction: discord.Interaction):
    e = emb("🎫 Centro de tickets",
            "Selecciona una categoría en el menú de abajo:\n\n"
            "🛠️ **Soporte general** — postulación de moderador y reportes\n"
            "📢 **Publicidad y patrocinios**\n"
            "👑 **Reclamar premio VIP**")
    await interaction.channel.send(embed=e, view=TicketPanel())
    await interaction.response.send_message(fancy("Panel enviado."), ephemeral=True)


@bot.tree.command(name="probar_bienvenida", description="Prueba el banner de bienvenida contigo")
@app_commands.default_permissions(administrator=True)
async def probar_bienvenida(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    await send_welcome(interaction.user, interaction.channel)
    await interaction.followup.send(fancy("Listo."), ephemeral=True)


if __name__ == "__main__":
    bot.run(TOKEN)

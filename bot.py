import discord
from discord.ext import commands, tasks
import aiohttp
from bs4 import BeautifulSoup
import json
import os
import re
from datetime import datetime

# ─────────────────────────────────────────────
#  CONFIGURACIÓN  ← Edita estos valores
# ─────────────────────────────────────────────
DISCORD_TOKEN = "MTUwNTMxNTA3NzU4MTA0OTk1Ng.GJgCtx.l6zJhXceNuyKkKuIT_QI8YPe1zRDckLAATaSvY"
CHANNEL_ID    = 1505317334368124958   # ID del canal donde se enviarán las alertas
INTERVAL_MIN  = 30                   # cada cuántos minutos revisa el precio
# ─────────────────────────────────────────────

DATA_FILE = "products.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "es-MX,es;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

# ── Persistencia ──────────────────────────────
def load_products():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

def save_products(data):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

# ── Scraper de Amazon ─────────────────────────
async def fetch_price(url: str):
    """Devuelve (nombre, precio_float, precio_str) o lanza excepción."""
    async with aiohttp.ClientSession(headers=HEADERS) as session:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
            if resp.status != 200:
                raise ValueError(f"HTTP {resp.status} al consultar Amazon")
            html = await resp.text()

    soup = BeautifulSoup(html, "html.parser")

    # Nombre del producto
    title_tag = soup.find(id="productTitle")
    name = title_tag.get_text(strip=True)[:80] if title_tag else "Producto sin nombre"

    # Precio — Amazon usa varios selectores según el tipo de producto
    price_selectors = [
        ("span", {"class": "a-price-whole"}),
        ("span", {"id": "priceblock_ourprice"}),
        ("span", {"id": "priceblock_dealprice"}),
        ("span", {"class": "a-offscreen"}),
    ]

    raw_price = None
    for tag, attrs in price_selectors:
        el = soup.find(tag, attrs)
        if el:
            raw_price = el.get_text(strip=True)
            break

    if not raw_price:
        raise ValueError("No se pudo encontrar el precio. El producto puede estar agotado o la URL es incorrecta.")

    # Limpiar precio → float
    clean = re.sub(r"[^\d.,]", "", raw_price)
    # Manejar formatos: 1,299.00 / 1.299,00 / 1299.00
    if "," in clean and "." in clean:
        if clean.index(",") < clean.index("."):
            clean = clean.replace(",", "")      # 1,299.00 → 1299.00
        else:
            clean = clean.replace(".", "").replace(",", ".")  # 1.299,00
    elif "," in clean:
        clean = clean.replace(",", ".")

    price_float = float(clean)
    price_str   = f"${price_float:,.2f} MXN"

    return name, price_float, price_str

# ── Bot ───────────────────────────────────────
intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)
products = load_products()   # { id: {url, name, last_price, added_by} }

# ── Tarea periódica ───────────────────────────
@tasks.loop(minutes=INTERVAL_MIN)
async def check_prices():
    channel = bot.get_channel(CHANNEL_ID)
    if not channel or not products:
        return

    for pid, info in list(products.items()):
        try:
            name, price_float, price_str = await fetch_price(info["url"])

            old = info.get("last_price")
            products[pid]["last_price"] = price_float
            products[pid]["name"]       = name
            save_products(products)

            embed = discord.Embed(
                title=f"📦 {name}",
                url=info["url"],
                color=discord.Color.orange(),
                timestamp=datetime.utcnow()
            )
            embed.add_field(name="💰 Precio actual", value=price_str, inline=True)

            if old is not None and old != price_float:
                diff  = price_float - old
                arrow = "📈 Subió" if diff > 0 else "📉 Bajó"
                embed.add_field(
                    name=arrow,
                    value=f"${abs(diff):,.2f} MXN (antes ${old:,.2f})",
                    inline=True
                )
                embed.color = discord.Color.red() if diff > 0 else discord.Color.green()
            else:
                embed.add_field(name="Sin cambio", value="Mismo precio", inline=True)

            embed.set_footer(text=f"ID: {pid} • Revisión cada {INTERVAL_MIN} min")
            await channel.send(embed=embed)

        except Exception as e:
            await channel.send(f"⚠️ Error revisando `{pid}`: {e}")

@check_prices.before_loop
async def before_check():
    await bot.wait_until_ready()

# ── Comandos ──────────────────────────────────
@bot.command(name="agregar", aliases=["add"])
async def agregar(ctx, url: str, *, alias: str = ""):
    """!agregar <URL de Amazon> [alias opcional]"""
    if "amazon" not in url.lower():
        await ctx.send("❌ La URL debe ser de Amazon (amazon.com.mx, amazon.com, etc.)")
        return

    # Extraer ASIN como ID
    m = re.search(r"/dp/([A-Z0-9]{10})", url)
    pid = m.group(1) if m else str(len(products) + 1)

    if pid in products:
        await ctx.send(f"⚠️ Este producto ya está en seguimiento (ID: `{pid}`)")
        return

    msg = await ctx.send("🔍 Obteniendo precio inicial...")

    try:
        name, price_float, price_str = await fetch_price(url)
        display_name = alias if alias else name

        products[pid] = {
            "url":        url,
            "name":       display_name,
            "last_price": price_float,
            "added_by":   str(ctx.author),
        }
        save_products(products)

        embed = discord.Embed(
            title=f"✅ Producto agregado",
            description=f"**{display_name}**",
            color=discord.Color.green()
        )
        embed.add_field(name="Precio actual", value=price_str)
        embed.add_field(name="ID",            value=f"`{pid}`")
        embed.add_field(name="Actualización", value=f"Cada {INTERVAL_MIN} min")
        await msg.edit(content=None, embed=embed)

    except Exception as e:
        await msg.edit(content=f"❌ Error: {e}")


@bot.command(name="lista", aliases=["list"])
async def lista(ctx):
    """!lista — muestra todos los productos en seguimiento"""
    if not products:
        await ctx.send("📭 No hay productos en seguimiento. Usa `!agregar <URL>`")
        return

    embed = discord.Embed(title="📋 Productos en seguimiento", color=discord.Color.blurple())
    for pid, info in products.items():
        price_str = f"${info['last_price']:,.2f} MXN" if info.get("last_price") else "—"
        embed.add_field(
            name=f"`{pid}` — {info['name'][:40]}",
            value=f"💰 {price_str}\n🔗 [Ver en Amazon]({info['url']})",
            inline=False
        )
    await ctx.send(embed=embed)


@bot.command(name="precio", aliases=["price"])
async def precio(ctx, pid: str):
    """!precio <ID> — consulta el precio ahora mismo"""
    if pid not in products:
        await ctx.send(f"❌ No se encontró el producto `{pid}`. Usa `!lista` para ver los IDs.")
        return

    msg = await ctx.send("🔍 Consultando precio...")
    try:
        name, price_float, price_str = await fetch_price(products[pid]["url"])
        products[pid]["last_price"] = price_float
        save_products(products)

        embed = discord.Embed(title=f"💰 {name[:60]}", color=discord.Color.orange())
        embed.add_field(name="Precio actual", value=price_str)
        embed.add_field(name="Consultado",    value=f"<t:{int(datetime.utcnow().timestamp())}:R>")
        await msg.edit(content=None, embed=embed)
    except Exception as e:
        await msg.edit(content=f"❌ Error: {e}")


@bot.command(name="eliminar", aliases=["remove", "del"])
async def eliminar(ctx, pid: str):
    """!eliminar <ID> — deja de rastrear un producto"""
    if pid not in products:
        await ctx.send(f"❌ No se encontró `{pid}`.")
        return
    name = products[pid]["name"]
    del products[pid]
    save_products(products)
    await ctx.send(f"🗑️ Se eliminó **{name}** (`{pid}`) del seguimiento.")


@bot.command(name="ayuda", aliases=["help_bot"])
async def ayuda(ctx):
    embed = discord.Embed(title="🤖 Amazon Price Bot — Comandos", color=discord.Color.blurple())
    embed.add_field(name="!agregar <URL> [alias]", value="Agrega un producto al seguimiento",       inline=False)
    embed.add_field(name="!lista",                  value="Muestra todos los productos",              inline=False)
    embed.add_field(name="!precio <ID>",            value="Consulta el precio ahora mismo",          inline=False)
    embed.add_field(name="!eliminar <ID>",          value="Deja de rastrear un producto",            inline=False)
    embed.set_footer(text=f"Precios actualizados cada {INTERVAL_MIN} minutos automáticamente")
    await ctx.send(embed=embed)


@bot.event
async def on_ready():
    print(f"✅ Bot conectado como {bot.user} (ID: {bot.user.id})")
    print(f"   Canal de alertas: {CHANNEL_ID}")
    print(f"   Intervalo: cada {INTERVAL_MIN} minutos")
    check_prices.start()

bot.run(DISCORD_TOKEN)

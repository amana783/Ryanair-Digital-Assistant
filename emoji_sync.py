"""Custom Discord emoji integration for the Ryanair bot."""

import re
import discord

EMOJIS = {
    "737_800": "737_800",
    "737_8AS": "737_8AS",
    "737_8200": "737_8200",
    "boeing": "Boeing_logo",
    "malta_airport": "Malta_Airport_Logo",
    "ryanair_white": "Ryanair_harp_white",
    "ryanair_yellow": "Ryanair_harp_yellow",
    "buzz": "Buzz_Logo",
    "krakow": "Krackow_Logo",
    "lauda": "Lauda_Logo",
    "malta_air": "Malta_air_logo",
    "tick": "Ryanair_Tick",
    "cross": "Ryanair_Cross",
    "stansted": "Stansted",
    "document": "Document",
    "passenger": "Passanger",
}

FALLBACK = {
    "tick": "✅", "cross": "❌", "document": "📄", "passenger": "👥",
    "stansted": "🔷", "ryanair_yellow": "✈️", "ryanair_white": "✈️",
    "737_800": "✈️", "737_8AS": "✈️", "737_8200": "✈️", "boeing": "✈️",
    "malta_airport": "✈️", "malta_air": "✈️", "buzz": "✈️",
    "krakow": "✈️", "lauda": "✈️",
}

KEYWORDS = [
    (re.compile(r"\b(PASSANGER|PASSENGER|PASS|PASSED|APPROVED)\b", re.I), "tick"),
    (re.compile(r"\b(FAIL|FAILED|DENIED)\b", re.I), "cross"),
    (re.compile(r"\b(CONSIDER|CONSIDERATION|DOCUMENT)\b", re.I), "document"),
    (re.compile(r"\bSTANSTED\b", re.I), "stansted"),
    (re.compile(r"\bKRAKOW\b|\bKRACKOW\b", re.I), "krakow"),
    (re.compile(r"\bMALTA AIR\b", re.I), "malta_air"),
    (re.compile(r"\bMALTA\b", re.I), "malta_airport"),
    (re.compile(r"\bBUZZ\b", re.I), "buzz"),
    (re.compile(r"\bLAUDA\b", re.I), "lauda"),
    (re.compile(r"\b737[\s-]?8200\b", re.I), "737_8200"),
    (re.compile(r"\b737[\s-]?8AS\b", re.I), "737_8AS"),
    (re.compile(r"\b737[\s-]?800\b", re.I), "737_800"),
    (re.compile(r"\bBOEING\b", re.I), "boeing"),
]


def find(guild, key):
    if not guild:
        return None
    wanted = EMOJIS.get(key, key).casefold()
    return next((e for e in guild.emojis if e.name.casefold() == wanted), None)


def get(guild, key):
    return find(guild, key) or FALLBACK.get(key, "")


def text(guild, key):
    return str(get(guild, key))


def _support_context(app, message):
    if not message.guild:
        return False
    name = getattr(message.channel, "name", "").casefold()
    if any(x in name for x in ("support", "ticket", "application", "career", "help")):
        return True
    try:
        return message.channel.id in {int(v) for v in app.tickets.values()}
    except Exception:
        return False


def setup(app):
    if getattr(app, "_emoji_sync_loaded", False):
        return
    app._emoji_sync_loaded = True
    app.server_emoji = get
    app.server_emoji_text = text
    app.server_emoji_names = EMOJIS

    async def support_reactions(message):
        if message.author.bot or not _support_context(app, message):
            return
        used = set()
        for pattern, key in KEYWORDS:
            if key in used or not pattern.search(message.content or ""):
                continue
            try:
                await message.add_reaction(get(message.guild, key))
                used.add(key)
            except (discord.Forbidden, discord.HTTPException, TypeError):
                pass
            if len(used) >= 3:
                break

    async def report_ready():
        for guild in app.bot.guilds:
            found_count = sum(1 for key in EMOJIS if find(guild, key))
            print(f"EMOJI SYNC — {guild.name}: {found_count}/{len(EMOJIS)} found", flush=True)

    app.bot.add_listener(support_reactions, "on_message")
    app.bot.add_listener(report_ready, "on_ready")
    print("Emoji sync loaded.", flush=True)

# Small original airline-themed symbols. These are not replicas of third-party
# logos; users can supply their own logo assets through Discord if desired.
def _symbol_png(kind):
    import struct
    import zlib
    size = 128
    navy, yellow, white = (7, 53, 144, 255), (241, 201, 51, 255), (255, 255, 255, 255)
    transparent = (0, 0, 0, 0)
    pixels = [[navy if (x-63.5)**2 + (y-63.5)**2 < 59**2 else transparent
               for x in range(size)] for y in range(size)]
    def line(x1, y1, x2, y2, colour=yellow, width=8):
        steps = max(abs(x2-x1), abs(y2-y1), 1)
        for i in range(steps+1):
            x, y = round(x1+(x2-x1)*i/steps), round(y1+(y2-y1)*i/steps)
            for yy in range(max(0,y-width), min(size,y+width+1)):
                for xx in range(max(0,x-width), min(size,x+width+1)):
                    if (xx-x)**2+(yy-y)**2<=width**2:
                        pixels[yy][xx]=colour
    if kind == "tick":
        line(32,65,52,86);line(52,86,96,40)
    elif kind == "cross":
        line(36,36,92,92);line(92,36,36,92)
    elif kind == "document":
        for a,b,c,d in ((41,28,87,28),(41,28,41,100),(87,28,87,100),(41,100,87,100)):
            line(a,b,c,d,white,4)
        for y in (49,64,80):line(50,y,77,y,yellow,3)
    elif kind == "passenger":
        for y in range(27,54):
            for x in range(50,79):
                if (x-64)**2+(y-40)**2<=14**2:pixels[y][x]=yellow
        line(42,88,64,65);line(64,65,86,88);line(42,88,86,88)
    elif kind == "airport":
        line(34,92,34,37,white,5);line(94,92,94,37,white,5);line(34,37,94,37,white,5)
        line(64,45,64,95,yellow,4);line(50,63,78,63,yellow,4)
    else:
        line(64,26,64,101,yellow,6);line(64,53,28,77);line(64,53,100,77)
        line(64,92,46,104,yellow,4);line(64,92,82,104,yellow,4)
    def chunk(name, data):
        return struct.pack(">I", len(data))+name+data+struct.pack(">I",zlib.crc32(name+data)&0xffffffff)
    raw=b''.join(b'\x00'+bytes(v for pixel in row for v in pixel) for row in pixels)
    return b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack(">IIBBBBB",size,size,8,6,0,0,0))+chunk(b'IDAT',zlib.compress(raw))+chunk(b'IEND',b'')


async def ensure_original_emojis(guild):
    symbols = {"Ryanair_Tick":"tick", "Ryanair_Cross":"cross", "Document":"document",
               "Passanger":"passenger", "Stansted":"airport", "737_800":"plane",
               "737_8AS":"plane", "737_8200":"plane"}
    existing = {emoji.name.casefold() for emoji in guild.emojis}
    missing = {name:kind for name,kind in symbols.items() if name.casefold() not in existing}
    if not missing:
        return 0, []
    p = guild.me.guild_permissions
    if not (getattr(p, "manage_expressions", False) or getattr(p, "manage_emojis_and_stickers", False)
            or getattr(p, "create_expressions", False)):
        return 0, ["Emoji creation skipped: bot needs Create/Manage Expressions."]
    created, errors = 0, []
    for name, kind in missing.items():
        try:
            await guild.create_custom_emoji(name=name, image=_symbol_png(kind), reason="Owner-confirmed Ryanair setup")
            created += 1
        except (discord.Forbidden, discord.HTTPException) as exc:
            errors.append(f"Emoji {name}: {type(exc).__name__}")
    return created, errors

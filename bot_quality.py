"""Quality-of-life layer for the Ryanair Digital Assistant.

Staff operations, exact role labels, private leave records, command help, rotating
presence and startup diagnostics. Reuses existing top-level command slots.
"""

import asyncio
import contextlib

import discord
from discord import app_commands


# Persistent, private LOA records. No medical/personal reason is required.
import datetime
import math
import sqlite3
from pathlib import Path

_LOA_DB = Path("loa_requests.sqlite3")


def _latency(app):
    value = app.bot.latency
    return f"{round(value * 1000)} ms" if math.isfinite(value) and value >= 0 else "Unavailable"


def _staff_title(app, member):
    """Prefer a real assigned job title over umbrella/access roles."""
    generic = {"executive access", "executive board", "executive team",
               "executive management team", "senior management", "ryanair senior management",
               "staff", "ryanair staff", "management", "director", "directors"}
    role_levels = {name.casefold(): level for level, names in app.ROLE_LEVEL_NAMES.items()
                   for name in names}
    roles = [role for role in member.roles if role.name.casefold() in role_levels]
    exact = [role for role in roles if role.name.casefold() not in generic]
    if exact:
        return max(exact, key=lambda r: (
            r.name.casefold() == "chairman & group ceo",
            r.name.casefold() == "vice chairman",
            role_levels[r.name.casefold()], r.position
        )).name
    if roles:
        return max(roles, key=lambda r: (role_levels[r.name.casefold()], r.position)).name
    return {5: "Owner / Executive Access", 4: "Executive or Director",
            3: "Management / Support", 2: "Operational Staff",
            1: "Recruitment Talent Pool"}.get(_user_level(app, member), "Community Member")


def _loa_db():
    db = sqlite3.connect(_LOA_DB, timeout=2)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS loa (
        id INTEGER PRIMARY KEY, guild_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL, submitted_level INTEGER NOT NULL,
        start_date TEXT NOT NULL, end_date TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        reviewer_id INTEGER, reviewed_at TEXT
    )""")
    return db


def _loa_dates(start, end, today):
    a = datetime.date.fromisoformat(start)
    b = datetime.date.fromisoformat(end)
    if a.isoformat() != start or b.isoformat() != end:
        raise ValueError("Use YYYY-MM-DD for both dates.")
    if a < today or b < a:
        raise ValueError("Start must be today or later, and end must be on or after start.")
    return a.isoformat(), b.isoformat()


def _loa_submit(guild_id, user_id, level, start, end):
    with contextlib.closing(_loa_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        overlapping = db.execute("""SELECT id FROM loa WHERE guild_id=? AND user_id=?
            AND status IN ('pending', 'approved') AND start_date<=? AND end_date>=?""",
            (guild_id, user_id, end, start)).fetchone()
        if overlapping:
            return None
        return db.execute("""INSERT INTO loa
            (guild_id,user_id,submitted_level,start_date,end_date) VALUES (?,?,?,?,?)""",
            (guild_id, user_id, level, start, end)).lastrowid


def _loa_list(guild_id, user_id=None, pending=False, offset=0, active_date=None):
    where, args = "guild_id=?", [guild_id]
    if user_id is not None:
        where += " AND user_id=?"
        args.append(user_id)
    if pending:
        where += " AND status='pending'"
    if active_date is not None:
        where += " AND status='approved' AND start_date<=? AND end_date>=?"
        args.extend((active_date, active_date))
    with contextlib.closing(_loa_db()) as db:
        return db.execute(f"SELECT * FROM loa WHERE {where} ORDER BY id DESC LIMIT 11 OFFSET ?",
                          (*args, offset)).fetchall()


def _loa_get(guild_id, request_id):
    with contextlib.closing(_loa_db()) as db:
        return db.execute("SELECT * FROM loa WHERE guild_id=? AND id=?",
                          (guild_id, request_id)).fetchone()


def _loa_transition(guild_id, request_id, new_status, actor_id, owner_id=None):
    sql = """UPDATE loa SET status=?,reviewer_id=?,reviewed_at=?
        WHERE guild_id=? AND id=? AND status='pending'"""
    args = [new_status, actor_id, datetime.datetime.now(datetime.timezone.utc).isoformat(),
            guild_id, request_id]
    if owner_id is not None:  # self-service cancellation is owner-scoped
        sql += " AND user_id=?"
        args.append(owner_id)
    with contextlib.closing(_loa_db()) as db, db:
        return db.execute(sql, args).rowcount == 1


def _visible_tickets(app, interaction):
    result = []
    for channel_id in set(app.tickets.values()):
        channel = interaction.guild.get_channel(channel_id)
        if not channel:
            continue
        perms = channel.permissions_for(interaction.user)
        if perms.view_channel and perms.read_message_history:
            priority = str(app.ticket_priority.get(channel_id, "normal")).replace("\n", " ")[:24]
            result.append((channel, priority))
    return sorted(result, key=lambda pair: pair[0].id)


def _setup_ops(app, guild_obj):
    group = app_commands.Group(name="ops", description="Staff operations and leave requests")

    def card(title, description=None):
        return _brand(discord.Embed(title=title, description=description, color=app.RYANAIR_BLUE,
                                   timestamp=app.now()), app)

    async def send(interaction, message=None, embed=None):
        await interaction.response.send_message(content=message, embed=embed, ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())

    async def guard(interaction, level=1):
        if (interaction.guild and interaction.guild.id == app.GUILD_ID
                and isinstance(interaction.user, discord.Member)
                and _user_level(app, interaction.user) >= level):
            return True
        await send(interaction, "This action is restricted to the appropriate staff ranks.")
        return False

    async def safe_db(interaction, fn, *args, **kwargs):
        try:
            return True, fn(*args, **kwargs)
        except (sqlite3.Error, OSError):
            print("OPS: Leave database unavailable.", flush=True)
            await send(interaction, "Leave storage is temporarily unavailable. Please try again later.")
            return False, None

    @group.command(name="health", description="View live bot and staff operations health")
    async def health(interaction: discord.Interaction):
        if not await guard(interaction):
            return
        guild = interaction.guild
        e = card("Operations • Bot Health", f"Your rank: **{discord.utils.escape_markdown(_staff_title(app, interaction.user))}**")
        e.add_field(name="Gateway", value=_latency(app))
        e.add_field(name="Slash Commands", value=str(len(app.tree.get_commands(guild=guild_obj))))
        e.add_field(name="Active Flights", value=str(sum(1 for f in app.active_flights.values()
            if f.get("status") not in {"landed", "cancelled", "ended", "boarded"})))
        e.add_field(name="Visible Tickets", value=str(len(_visible_tickets(app, interaction))))
        e.add_field(name="Ticket Assistant", value="Enabled" if app.ai_ticket_enabled else "Disabled")
        await send(interaction, embed=e)

    @group.command(name="briefing", description="View your shift checklist and quick commands")
    async def briefing(interaction: discord.Interaction):
        if not await guard(interaction, 2):
            return
        e = card("Staff • Shift Briefing", f"**Rank:** {discord.utils.escape_markdown(_staff_title(app, interaction.user))}")
        e.add_field(name="Before your shift", value="Read staff announcements, check your department's instructions and review scheduled flights.", inline=False)
        e.add_field(name="During your shift", value="Use /ops queue to check tickets you can access. Escalate issues to the correct department.", inline=False)
        e.add_field(name="Leave of absence", value="/ops loa-request • /ops loa-status • /ops loa-cancel", inline=False)
        if app.is_senior(interaction.user):
            e.add_field(name="Executive tools", value="/ops loa-inbox • /ops loa-review • /ops loa-active • /ops channelcheck • /createflight • /status", inline=False)
        await send(interaction, embed=e)

    @group.command(name="queue", description="View open tickets you have permission to read")
    async def queue(interaction: discord.Interaction):
        if not await guard(interaction, 2):
            return
        visible = _visible_tickets(app, interaction)
        lines = [f"{channel.mention} — {discord.utils.escape_markdown(priority)}"
                 for channel, priority in visible[:15]]
        e = card("Support • Ticket Queue", "\n".join(lines) or "No accessible open tickets.")
        e.set_footer(text=f"Showing {min(15, len(visible))} of {len(visible)} accessible tickets")
        await send(interaction, embed=e)

    @group.command(name="channelcheck", description="Inspect a channel's permissions without modifying them")
    async def channelcheck(interaction: discord.Interaction, channel: discord.TextChannel, role: discord.Role):
        if not await guard(interaction, 4):
            return
        if not channel.permissions_for(interaction.user).view_channel:
            await send(interaction, "You cannot inspect a channel you cannot view.")
            return
        perms = channel.permissions_for(role)
        e = card("Server • Channel Permission Check",
                 f"Channel: {channel.mention}\nRole: **{discord.utils.escape_markdown(role.name)}**")
        for name in ("view_channel", "send_messages", "read_message_history", "manage_messages",
                     "add_reactions", "attach_files"):
            e.add_field(name=name.replace("_", " ").title(), value="Allowed" if getattr(perms, name) else "Denied")
        e.set_footer(text="Single-role result; other member roles, overrides and administrator status can change access.")
        await send(interaction, embed=e)

    @group.command(name="loa-request", description="Request a leave of absence using start and end dates")
    @app_commands.describe(start="First day, YYYY-MM-DD", end="Last day, YYYY-MM-DD")
    async def loa_request(interaction: discord.Interaction, start: str, end: str):
        if not await guard(interaction, 2):
            return
        try:
            today = app.to_uk_time(app.now()).date()
            start, end = _loa_dates(start, end, today)
        except ValueError:
            await send(interaction, "Enter valid YYYY-MM-DD dates. The start must be today or later and the end must not precede it.")
            return
        ok, request_id = await safe_db(interaction, _loa_submit, interaction.guild_id,
                                        interaction.user.id, _user_level(app, interaction.user), start, end)
        if not ok:
            return
        if request_id is None:
            await send(interaction, "You already have a pending or approved request overlapping those dates.")
            return
        await send(interaction, embed=card("Leave • Request Submitted",
            f"**LOA #{request_id}**\n{start} → {end}\nStatus: Pending executive review.\nUse /ops loa-status to check your request."))

    @group.command(name="loa-status", description="See your own recent leave requests")
    async def loa_status(interaction: discord.Interaction):
        if not await guard(interaction, 1):
            return
        ok, rows = await safe_db(interaction, _loa_list, interaction.guild_id, interaction.user.id)
        if not ok:
            return
        lines = [f"**#{r['id']}** — {r['start_date']} → {r['end_date']} • {r['status'].title()}" for r in rows[:10]]
        await send(interaction, embed=card("Leave • Your Requests", "\n".join(lines) or "No leave requests found."))

    @group.command(name="loa-cancel", description="Withdraw your own pending leave request")
    async def loa_cancel(interaction: discord.Interaction, request_id: int):
        if not await guard(interaction, 1):
            return
        ok, changed = await safe_db(interaction, _loa_transition, interaction.guild_id, request_id,
                                    "cancelled", interaction.user.id, interaction.user.id)
        if ok:
            await send(interaction, "Your pending request was withdrawn." if changed else "No matching pending request was found.")

    @group.command(name="loa-inbox", description="Executive review queue for pending leave requests")
    async def loa_inbox(interaction: discord.Interaction, page: app_commands.Range[int, 1, 100] = 1):
        if not await guard(interaction, 4):
            return
        ok, rows = await safe_db(interaction, _loa_list, interaction.guild_id, pending=True, offset=(page-1)*10)
        if not ok:
            return
        lines = []
        for r in rows[:10]:
            member = interaction.guild.get_member(r["user_id"])
            title = discord.utils.escape_markdown(_staff_title(app, member)) if member else "Former / unavailable member"
            lines.append(f"**#{r['id']}** • <@{r['user_id']}> — {title}\n{r['start_date']} → {r['end_date']}")
        e = card("Leave • Executive Inbox", "\n\n".join(lines) or "No pending requests on this page.")
        e.set_footer(text=f"Page {page}" + (" • More requests available" if len(rows) > 10 else ""))
        await send(interaction, embed=e)

    @group.command(name="loa-active", description="View staff currently on approved leave")
    async def loa_active(interaction: discord.Interaction, page: app_commands.Range[int, 1, 100] = 1):
        if not await guard(interaction, 4):
            return
        today = app.to_uk_time(app.now()).date().isoformat()
        ok, rows = await safe_db(interaction, _loa_list, interaction.guild_id,
                                 active_date=today, offset=(page-1)*10)
        if not ok:
            return
        lines = [f"<@{r['user_id']}> — {r['start_date']} → {r['end_date']}" for r in rows[:10]]
        e = card("Leave • Currently Approved", "\n".join(lines) or "No approved active leave on this page.")
        e.set_footer(text=f"Page {page}" + (" • More requests available" if len(rows) > 10 else ""))
        await send(interaction, embed=e)

    @group.command(name="loa-review", description="Approve or decline a pending leave request")
    @app_commands.choices(decision=[app_commands.Choice(name="Approve", value="approved"),
                                   app_commands.Choice(name="Decline", value="declined")])
    async def loa_review(interaction: discord.Interaction, request_id: int, decision: str):
        if not await guard(interaction, 4):
            return
        if decision not in {"approved", "declined"}:
            await send(interaction, "Select Approve or Decline.")
            return
        ok, row = await safe_db(interaction, _loa_get, interaction.guild_id, request_id)
        if not ok:
            return
        if not row or row["status"] != "pending":
            await send(interaction, "No matching pending request was found.")
            return
        if row["user_id"] == interaction.user.id:
            await send(interaction, "You cannot review your own request.")
            return
        if decision == "approved" and row["end_date"] < app.to_uk_time(app.now()).date().isoformat():
            await send(interaction, "This leave period has ended; decline it or ask the member to submit a new request.")
            return
        member = interaction.guild.get_member(row["user_id"])
        target_level = max(row["submitted_level"], _user_level(app, member) if member else 0)
        if not app.is_server_owner(interaction.user) and _user_level(app, interaction.user) <= target_level:
            await send(interaction, "Requests from equal or higher ranks must be reviewed by the server owner or a higher rank.")
            return
        ok, changed = await safe_db(interaction, _loa_transition, interaction.guild_id, request_id,
                                    decision, interaction.user.id)
        if not ok:
            return
        if not changed:
            await send(interaction, "This request has already been reviewed or withdrawn.")
            return
        await send(interaction, embed=card("Leave • Decision Recorded", f"LOA **#{request_id}** was {decision}. The requester can view the decision with /ops loa-status."))
        if member:
            with contextlib.suppress(discord.HTTPException):
                await member.send(f"Your Ryanair Roblox leave request #{request_id} ({row['start_date']} to {row['end_date']}) was {decision}. Use /ops loa-status in the server to check.")

    async def staff_directory(interaction, page, online_only):
        if not await guard(interaction):
            return
        members = [m for m in interaction.guild.members if not m.bot and _user_level(app, m) >= 1
                   and (not online_only or m.status in (discord.Status.online, discord.Status.idle, discord.Status.dnd))]
        members.sort(key=lambda m: (-_user_level(app, m), -m.top_role.position, m.display_name.casefold()))
        entries = members[(page-1)*15:page*15]
        lines = [
            f"**{discord.utils.escape_markdown(m.display_name)[:70]}** — {discord.utils.escape_markdown(_staff_title(app, m))[:90]}"
            for m in entries
        ]
        e = card("Online Staff" if online_only else "Staff Directory", "\n".join(lines) or "No staff found on this page.")
        e.set_footer(text=f"Page {page} • {len(members)} matching staff • Actual assigned job titles")
        await send(interaction, embed=e)

    @app_commands.command(name="stafflist", description="View staff members and their actual assigned ranks")
    async def stafflist(interaction: discord.Interaction, page: app_commands.Range[int, 1, 100] = 1):
        await staff_directory(interaction, page, False)

    @app_commands.command(name="onlinestaff", description="View online staff members and their assigned ranks")
    async def onlinestaff(interaction: discord.Interaction, page: app_commands.Range[int, 1, 100] = 1):
        await staff_directory(interaction, page, True)

    app.tree.add_command(stafflist, guild=guild_obj, override=True)
    app.tree.add_command(onlinestaff, guild=guild_obj, override=True)
    # Replace one redundant health command so the 100-command limit is unchanged.
    removed = app.tree.remove_command("botstatus", guild=guild_obj)
    try:
        app.tree.add_command(group, guild=guild_obj, override=True)
    except Exception:
        if removed is not None:
            app.tree.add_command(removed, guild=guild_obj, override=True)
        raise
    app.get_staff_role_name = lambda member: _staff_title(app, member)


CATEGORY_CHOICES = [
    app_commands.Choice(name="Tickets", value="tickets"),
    app_commands.Choice(name="Staff Operations & Leave", value="ops"),
    app_commands.Choice(name="Moderation", value="moderation"),
    app_commands.Choice(name="Flight", value="flight"),
    app_commands.Choice(name="Announcements", value="announcements"),
    app_commands.Choice(name="AI", value="ai"),
    app_commands.Choice(name="General", value="general"),
    app_commands.Choice(name="All", value="all"),
]


def _brand(embed, app, interaction=None):
    user = getattr(app.bot, "user", None)
    if user:
        with contextlib.suppress(Exception):
            embed.set_author(name="Ryanair Digital Assistant", icon_url=user.display_avatar.url)
    embed.set_footer(text="Ryanair Roblox • Digital Operations")
    if interaction and interaction.guild:
        with contextlib.suppress(Exception):
            if interaction.guild.icon:
                embed.set_thumbnail(url=interaction.guild.icon.url)
    return embed


def _user_level(app, member):
    try:
        return int(app.get_user_level(member))
    except Exception:
        return 5 if app.is_server_owner(member) else 0


def _command_line(*names):
    return " ".join(f"`/{name}`" for name in names)


async def _presence_loop(app):
    await app.bot.wait_until_ready()
    while not app.bot.is_closed():
        guild = app.bot.get_guild(app.GUILD_ID)
        members = guild.member_count if guild else 0
        activities = [
            discord.Activity(type=discord.ActivityType.watching, name="Ryanair Roblox"),
            discord.Activity(type=discord.ActivityType.watching, name=f"{members:,} community members"),
            discord.Activity(type=discord.ActivityType.listening, name="support requests"),
            discord.Game(name="Flights • Careers • Support"),
        ]
        for activity in activities:
            if app.bot.is_closed():
                return
            try:
                await app.bot.change_presence(status=discord.Status.online, activity=activity)
            except Exception as exc:
                print(f"BOT QUALITY PRESENCE WARNING — {type(exc).__name__}: {exc}", flush=True)
            await asyncio.sleep(180)


async def _health_report(app):
    await app.bot.wait_until_ready()
    await asyncio.sleep(5)
    guild = app.bot.get_guild(app.GUILD_ID)
    if not guild:
        print(f"BOT QUALITY HEALTH — configured guild {app.GUILD_ID} is not available to the bot.", flush=True)
        return

    me = guild.me
    missing = []
    if me:
        perms = me.guild_permissions
        required = (
            "manage_channels",
            "manage_roles",
            "manage_messages",
            "moderate_members",
            "view_audit_log",
        )
        missing = [name for name in required if not getattr(perms, name, False)]

    remote_names = set()
    remote_count = 0
    try:
        remote = await app.tree.fetch_commands(guild=discord.Object(id=app.GUILD_ID))
        remote_count = len(remote)
        remote_names = {cmd.name.casefold() for cmd in remote}
    except Exception as exc:
        print(f"BOT QUALITY COMMAND CHECK WARNING — {type(exc).__name__}: {exc}", flush=True)

    latency_ms = _latency(app)
    print(
        "BOT QUALITY HEALTH — "
        f"guild={guild.name!r} ({guild.id}), members={guild.member_count}, "
        f"channels={len(guild.channels)}, roles={len(guild.roles)}, latency={latency_ms}, "
        f"slash_commands={remote_count}/100, "
        f"/channel={'YES' if 'channel' in remote_names else 'NO'}, "
        f"/ping={'YES' if 'ping' in remote_names else 'NO'}, "
        f"/commands={'YES' if 'commands' in remote_names else 'NO'}, "
        f"/ops={'YES' if 'ops' in remote_names else 'NO'}, "
        f"/massrole={'YES' if 'massrole' in remote_names else 'NO'}, "
        f"/unconnected={'YES' if 'unconnected' in remote_names else 'NO'}, "
        f"missing_permissions={','.join(missing) if missing else 'none'}",
        flush=True,
    )


def setup(app):
    if getattr(app, "_bot_quality_loaded", False):
        return
    app._bot_quality_loaded = True

    guild_obj = discord.Object(id=app.GUILD_ID)

    # Replace stale informational commands without consuming additional
    # top-level Discord command slots.
    app.tree.remove_command("update", guild=guild_obj)
    app.tree.remove_command("commands", guild=guild_obj)

    @app_commands.command(
        name="update",
        description="View the current Ryanair Digital Assistant systems and status",
    )
    async def update_cmd(interaction: discord.Interaction):
        guild = interaction.guild
        members = guild.member_count if guild else 0
        open_tickets = len(getattr(app, "tickets", {}) or {})
        active_flights = len(getattr(app, "active_flights", {}) or {})
        latency = _latency(app)

        embed = discord.Embed(
            title="Ryanair Digital Assistant",
            description=(
                "The community operations bot for support, flights, moderation, "
                "server management and staff tools."
            ),
            color=app.RYANAIR_BLUE,
            timestamp=app.now(),
        )
        embed.add_field(
            name="Live Status",
            value=(
                f"**Latency:** {latency}\n"
                f"**Members:** {members:,}\n"
                f"**Open Tickets:** {open_tickets}\n"
                f"**Active Flights:** {active_flights}"
            ),
            inline=True,
        )
        embed.add_field(
            name="Applications",
            value=(
                "Applications are handled on the website. "
                "Use `/apply` or `/application` to be directed to `#website`."
            ),
            inline=True,
        )
        embed.add_field(
            name="Support & Tickets",
            value=(
                "Department-aware ticket access, Digital Assistant handover, ticket notes, "
                "priorities, transfers and weekly staff grammar qualification."
            ),
            inline=False,
        )
        embed.add_field(
            name="Flights",
            value=(
                "Passenger flight creation, departures posts, scheduled events and live status updates."
            ),
            inline=False,
        )
        embed.add_field(
            name="Moderation & Safety",
            value=(
                "Warnings, timeouts, kicks, bans, anti-raid protection, moderation history, "
                "staff safeguards and approval workflows."
            ),
            inline=False,
        )
        embed.add_field(
            name="Server Operations",
            value=(
                "Use /ops briefing for staff tools and /ops loa-request for leave."
            ),
            inline=False,
        )
        embed.add_field(
            name="AI & Automation",
            value=(
                "AI assistance, AI ticket mode, presets, Digital Assistant handover and "
                "automated server utilities."
            ),
            inline=False,
        )
        _brand(embed, app, interaction)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(
        name="commands",
        description="View the commands available to you by category",
    )
    @app_commands.describe(category="Which category to view")
    @app_commands.choices(category=CATEGORY_CHOICES)
    async def commands_cmd(interaction: discord.Interaction, category: str = "all"):
        if not app.is_level1(interaction.user):
            await interaction.response.send_message(
                "This command is for Ryanair staff members.",
                ephemeral=True,
            )
            return

        level = _user_level(app, interaction.user)
        embeds = []

        def add_embed(title, description, fields):
            embed = discord.Embed(
                title=title,
                description=description,
                color=app.RYANAIR_BLUE,
                timestamp=app.now(),
            )
            for name, value in fields:
                embed.add_field(name=name, value=value, inline=False)
            embed.set_footer(text=f"Ryanair Digital Assistant • {_staff_title(app, interaction.user)} • Level {level}")
            embeds.append(embed)

        if category in ("tickets", "all"):
            fields = [
                (
                    "Common Ticket Tools",
                    _command_line(
                        "connect", "closerequest", "close", "onhold",
                        "ticketnote", "ticketsummary", "requeststaff", "anonreply",
                        "aideal", "say", "supporttickets", "ticketpreset welcome", "ticketpreset pause", "ticketpreset new-staff",
                        "ticketpreset update", "ticketpreset resolved",
                    ),
                )
            ]
            if level >= 4:
                fields.append((
                    "Management Ticket Tools",
                    _command_line(
                        "forceopen", "ticketrename", "tickettransfer", "ticketpriority",
                        "ticketban", "ticketunban", "pingstaff",
                    ),
                ))
            if level >= 5:
                fields.append((
                    "Owner Ticket Tools",
                    _command_line("closeall", "ticketchannel", "grammer"),
                ))
            add_embed("Ticket & Support Commands", "Customer support and ticket operations.", fields)

        if category in ("moderation", "all") and level >= 4:
            fields = [(
                "Moderation",
                _command_line(
                    "warn", "warnings", "clearwarnings", "timeout", "untimeout", "kick",
                    "ban", "unban", "softban", "purge", "slowmode", "nick", "role",
                    "roleemoji", "lockdown", "unlockdown", "strike", "modhistory", "warndm",
                    "dm", "embed",
                ),
            )]
            if level >= 5:
                fields.append((
                    "Owner Moderation",
                    _command_line(
                        "clearstrikes", "fire", "modunlock", "logs", "allow", "usernick",
                        "resetraids", "readonly", "blacklist", "unblacklist", "viewblacklist",
                    ),
                ))
            add_embed("Moderation Commands", "Server safety and moderation tools.", fields)

        if category in ("flight", "all") and level >= 4:
            add_embed(
                "Flight Operations Commands",
                "Passenger flight creation and live operations.",
                [(
                    "Flight Operations",
                    _command_line(
                        "createflight", "status",
                    ),
                )],
            )

        if category in ("announcements", "all") and level >= 4:
            fields = [(
                "Publishing",
                _command_line("announce", "announcechannel", "channelembed", "notifydm", "announcedm", "embed"),
            )]
            if level >= 5:
                fields.append((
                    "Permanent Channel Content",
                    "`/channel annoucments` refreshes Rules, Verify Help, Travel Assistant and Ryanair Help.",
                ))
            add_embed("Announcement Commands", "Formal server publishing tools.", fields)

        if category in ("ai", "all"):
            add_embed(
                "AI & Digital Assistant Commands",
                "AI assistance and ticket automation.",
                [(
                    "AI",
                    _command_line("ai", "aiask", "ai_toggle", "ai_ticket_toggle", "ai_preset_add", "ai_preset_remove", "aideal", "ticketsummary"),
                )],
            )

        if category in ("ops", "all"):
            fields = [("Health and leave status", _command_line("ops health", "ops loa-status", "ops loa-cancel"))]
            if level >= 2:
                fields.append(("Staff operations", _command_line("ops briefing", "ops queue", "ops loa-request")))
            if level >= 4:
                fields.append(("Executive tools", _command_line("ops loa-inbox", "ops loa-review", "ops loa-active", "ops channelcheck")))
            add_embed("Staff Operations & Leave", "Private staff tools and leave workflows.", fields)

        if category in ("general", "all"):
            fields = [(
                "General",
                _command_line("update", "commands", "apply", "application", "careers", "info"),
            )]
            if level >= 5:
                fields.append((
                    "Owner Server Tools",
                    "`/setup server` • `/setup export` • `/channel annoucments` • `/grammer`",
                ))
            add_embed("General & Server Commands", "Information and server management.", fields)

        if not embeds:
            embed = discord.Embed(
                title="No Commands Available",
                description="There are no commands in that category for your current access level.",
                color=app.RYANAIR_BLUE,
            )
            embed.set_footer(text=f"Ryanair Digital Assistant • {_staff_title(app, interaction.user)} • Level {level}")
            embeds = [embed]

        await interaction.response.send_message(embeds=embeds[:10], ephemeral=True)

    app.tree.add_command(update_cmd, guild=guild_obj, override=True)
    app.tree.add_command(commands_cmd, guild=guild_obj, override=True)
    _setup_ops(app, guild_obj)

    async def on_ready_quality():
        task = getattr(app, "_quality_presence_task", None)
        if task is None or task.done():
            app._quality_presence_task = asyncio.create_task(_presence_loop(app))

        health = getattr(app, "_quality_health_task", None)
        if health is None or health.done():
            app._quality_health_task = asyncio.create_task(_health_report(app))

    app.bot.add_listener(on_ready_quality, "on_ready")

    print(
        "Bot quality layer loaded: polished /update + /commands, rotating presence and startup health checks.",
        flush=True,
    )


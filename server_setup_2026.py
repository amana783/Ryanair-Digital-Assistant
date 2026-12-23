"""Owner-controlled Ryanair Virtual server setup.

A preview is read-only. REBUILD makes a structure-only backup, stages new
channels, then removes the original channels after the new layout succeeds.
No work is performed on a live guild simply by starting the bot.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
from datetime import datetime, timezone

import discord
from discord import app_commands

import role_sync
import server_export
import server_layout_v7 as legacy_layout

LOG = logging.getLogger(__name__)
BLUE = 0x073590
YELLOW = 0xF1C933
REASON = "Owner confirmed Ryanair Virtual 2026 setup"
CONFIRMATION = "REBUILD"

# Public names captured from the reference server; unobserved/internal entries
# are the existing project's roles and our proposed extensions.
PUBLIC = {
    "Verification": [("verify-help", "read"), ("verify", "verify")],
    "Information": [("rules", "read"), ("information", "read"), ("ryanair-help", "read"),
                    ("travel-assistant", "read"), ("website", "read")],
    "Notices": [("announcements", "news"), ("press-releases", "news"),
                ("development", "news"), ("careers", "news"),
                ("off-topic-announcements", "read"), ("boosters", "read"), ("departures", "news")],
    "Public": [("chat", "member"), ("photo-gallery", "member"), ("aviation", "member"),
               ("bot-commands", "member")],
    "Community": [("community-events", "read"), ("community-posts", "member"),
                  ("Community Lounge", "voice"), ("Aviation Chat", "voice")],
    "Support": [("support", "read"), ("support-faq", "read")],
}
PRIVATE = {
    "Staff Hub": [("staff-announcements", "staff-read"), ("staff-chat", "staff"),
                  ("staff-commands", "staff"), ("staff-resources", "staff-read"),
                  ("staff-points", "staff-read"), ("staff-absence", "staff"),
                  ("Staff Lounge", "staff-voice")],
    "Management": [("management", "management"), ("management-announcements", "management"),
                   ("directors", "directors"), ("executive", "executives")],
    "Flight Operations": [("flight-operations", "flight"), ("flight-schedule", "flight"),
                          ("flight-assignments", "flight"), ("flight-reports", "flight"),
                          ("cabin-operations", "cabin"), ("ground-operations", "ground")],
    "Recruitment & Training": [("recruitment-training", "recruitment"), ("people-recruitment", "recruitment"),
                               ("training-schedule", "recruitment"), ("staff-applications", "recruitment")],
    "Customer Support": [("customer-support", "support"), ("support-team", "support"), ("ticket-commands", "support")],
    "Support Tickets": [],
    "Development Team": [("development-team", "development"), ("bug-reports", "development")],
    "Logs": [("action-logs", "directors-read"), ("moderation-logs", "directors-read"),
             ("ticket-logs", "support-read")],
}


def names_for_level(app, minimum):
    return set().union(*(app.ROLE_LEVEL_NAMES.get(n, set()) for n in range(minimum, 6)))


def access_sets(app):
    executive = names_for_level(app, 5) | (set(role_sync.LEVELS[4]) - {
        "Director of Operations", "Director of Inflight", "Director of Ground & Airport Operations",
        "Director of People & Recruitment", "Director of Digital Development"
    })
    directors = names_for_level(app, 4)
    managers = names_for_level(app, 3)
    staff = names_for_level(app, 2)
    legacy = legacy_layout.access_map(app)
    return {
        "staff": staff, "management": managers, "directors": directors, "executives": executive,
        "flight": legacy["flight-operations"] | directors,
        "cabin": legacy["cabin-operations"] | directors,
        "ground": legacy["ground-operations"] | directors,
        "recruitment": legacy["people-recruitment"] | directors,
        "support": executive | {"Customer Support Manager", "Customer Support Officer"},
        "development": legacy["development-team"] | directors,
    }


def perms(view=True, send=False, voice=False):
    return discord.PermissionOverwrite(view_channel=view, read_message_history=view,
        send_messages=send, send_messages_in_threads=send, create_public_threads=send,
        create_private_threads=False, add_reactions=send, use_application_commands=send,
        connect=voice, speak=voice)


def channel_overwrites(app, guild, roles, name, kind):
    access = access_sets(app)
    bot_overwrite = discord.PermissionOverwrite(view_channel=True, send_messages=True,
        read_message_history=True, manage_channels=True, manage_messages=True,
        manage_roles=True, embed_links=True, attach_files=True, add_reactions=True,
        connect=True, speak=True)
    overwrites = {guild.default_role: perms(False), guild.me: bot_overwrite}
    if kind in {"read", "news", "verify", "member", "voice"}:
        public = kind in {"read", "news", "verify"}
        overwrites[guild.default_role] = perms(public, kind == "verify")
        if kind in {"member", "voice"}:
            for role_name in {"Verified", "Verified Passenger", "Verified Member", "Member", "Passenger", "Community Member", "Ryanair Priority"} | access["staff"]:
                if role_name in roles:
                    overwrites[roles[role_name]] = perms(True, True, kind == "voice")
        elif kind in {"read", "news"}:
            publishers = legacy_layout.public_publishers(app, name) | access["executives"]
            if name in {"ryanair-help", "support", "support-faq"}:
                publishers |= access["support"]
            for role_name in publishers:
                if role_name in roles:
                    overwrites[roles[role_name]] = perms(True, True)
    else:
        audience = kind.removesuffix("-read").removesuffix("-voice")
        readonly = kind.endswith("-read")
        voice = kind.endswith("-voice")
        for role_name in access[audience]:
            if role_name in roles:
                can_send = not readonly or (audience == "staff" and role_name in access["management"])
                overwrites[roles[role_name]] = perms(True, can_send, voice)
    return overwrites


async def ensure_roles(app, guild):
    """Reuse exact roles, preserve memberships and managed roles; create missing."""
    existing = await guild.fetch_roles()
    by_name = {r.name: r for r in existing if not r.is_default()}
    resolved = {}
    editable = []
    managed_names = set()
    for spec in app.ROLE_BLUEPRINTS:
        name = spec["target"]
        if name in resolved:
            continue
        role = by_name.get(name)
        if role is None and "Ryanair" in name:
            former = by_name.get(name.replace("Ryanair", "Jet2"))
            if former and not former.managed and former < guild.me.top_role:
                role = former
        if not role and not spec.get("create_if_missing", True):
            continue
        # Do not rename ambiguous aliases or grant administrative permissions.
        permissions = app.make_permissions(spec["permissions"] - {
            "administrator", "manage_guild", "manage_roles", "manage_channels", "manage_webhooks"
        })
        if role and (role.managed or role >= guild.me.top_role):
            resolved[name] = role
            managed_names.add(name)
            continue
        if name.startswith("━"):
            colour = BLUE
        elif name in access_sets(app)["executives"] or name == "Ryanair Priority":
            colour = YELLOW
        else:
            colour = BLUE if name in names_for_level(app, 2) else YELLOW
        props = dict(colour=discord.Colour(colour), permissions=permissions,
                     hoist=spec["hoist"], mentionable=spec["mentionable"], reason=REASON)
        if role:
            app.bot._setup_expected_role_updates.add(role.id)
            role = await role.edit(name=name, **props)
        else:
            role = await guild.create_role(name=name, **props)
        resolved[name] = role
        editable.append(role)
    # Use a fresh top role position after creates. Keep Discord integration roles intact.
    refreshed = await guild.fetch_roles()
    fresh_by_id = {r.id: r for r in refreshed}
    top_id = guild.me.top_role.id
    top = fresh_by_id.get(top_id, guild.me.top_role).position
    positions = {fresh_by_id.get(r.id, r): top-i-1 for i, r in enumerate(editable) if top-i-1 > 0}
    if positions:
        app.bot._setup_expected_role_updates.update(r.id for r in positions)
        await guild.edit_role_positions(positions=positions, reason=REASON)
    return resolved, managed_names


def snapshot(guild, channels, roles):
    # Intentionally omit topic/message/member content; backup structure, IDs and overwrites only.
    return {
        "guild_id": guild.id, "generated_utc": datetime.now(timezone.utc).isoformat(),
        "notice": "Structure only; deleted messages, threads and original Discord IDs cannot be restored.",
        "roles": [server_export._role_payload(r) for r in roles],
        "channels": [{**server_export._channel_payload(c), "topic": None} for c in channels],
        "emojis": [{"name": e.name, "id": e.id, "animated": e.animated} for e in guild.emojis],
    }


def backup_file(data, guild_id):
    return discord.File(io.BytesIO(json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")),
                        filename=f"ryanair-structure-{guild_id}.json")


async def make_layout(app, guild, roles, created):
    new = {}
    for category_name, specs in (PUBLIC | PRIVATE).items():
        kinds = {kind for _, kind in specs}
        if category_name in PUBLIC:
            category_permissions = {guild.default_role: perms(True), guild.me: perms(True, True, True)}
        else:
            # Staff can see only their departments; no broad category grants.
            category_permissions = {guild.default_role: perms(False), guild.me: perms(True, True, True)}
            access = access_sets(app)
            audience = set().union(*(access.get(kind.removesuffix("-read").removesuffix("-voice"), set()) for kind in kinds))
            if category_name == "Support Tickets":
                audience = access["support"]
            for name in audience:
                if name in roles:
                    category_permissions[roles[name]] = perms(True, category_name == "Support Tickets")
        category = await guild.create_category(category_name, overwrites=category_permissions, reason=REASON)
        created.append(category)
        new[category_name] = category
        for name, kind in specs:
            overwrites = channel_overwrites(app, guild, roles, name, kind)
            if kind.endswith("voice"):
                channel = await guild.create_voice_channel(name, category=category, overwrites=overwrites, reason=REASON)
            else:
                channel = await guild.create_text_channel(name, category=category, overwrites=overwrites,
                                                           news=(kind == "news" and "COMMUNITY" in guild.features),
                                                           reason=REASON)
            created.append(channel)
            new[name] = channel
    return new


def bind_runtime(app, new, roles):
    for name, attr in (("Support Tickets", "TICKET_CATEGORY_ID"), ("announcements", "ANNOUNCEMENT_CHANNEL_ID"),
                       ("departures", "DEPARTURES_CHANNEL_ID"), ("action-logs", "LOG_CHANNEL_ID"),
                       ("action-logs", "ACTION_LOG_CHANNEL_ID"), ("moderation-logs", "MODERATION_LOG_CHANNEL_ID"),
                       ("ticket-logs", "TICKET_LOG_CHANNEL_ID")):
        setattr(app, attr, new[name].id)
    cfg = app.level_config.setdefault(str(app.GUILD_ID), {})
    for level, name in {"5":"Executive Access", "4":"Executive Board", "3":"Senior Management",
                        "2":"Ryanair Staff Team", "1":"Recruitment Talent Pool",
                        "ticket_role":"Customer Support Officer"}.items():
        if name in roles:
            cfg[level] = str(roles[name].id)


async def delete_channel(app, channel, errors):
    app.bot._setup_expected_deletions.add(channel.id)
    try:
        await channel.delete(reason=REASON)
        return True
    except discord.NotFound:
        return True
    except (discord.Forbidden, discord.HTTPException) as error:
        errors.append(f"{channel.name}: {type(error).__name__}")
        return False


def clear_deleted_ticket_state(app, deleted):
    for user_id, channel_id in list(app.tickets.items()):
        if channel_id in deleted:
            app.tickets.pop(user_id, None)
            app.connected_staff.pop(user_id, None)
            for attr in ("ticket_ai_active", "ticket_ai_history", "last_activity",
                         "ticket_assigned_staff", "staff_ping_warned"):
                getattr(app, attr, {}).pop(channel_id, None)


def setup(app):
    if getattr(app, "_setup_2026_loaded", False):
        return
    app._setup_2026_loaded = True
    app.bot._setup_expected_deletions = set()
    app.bot._setup_expected_role_updates = set()
    # Add passenger/verification roles omitted by the older role sync.
    for name in ("Verified", "Verified Passenger", "Verified Member", "Member", "Ryanair News", "Server Booster", "Trainee Cabin Crew",
                 "Staff on Leave", "Partner Representative"):
        app.ROLE_BLUEPRINTS.append(app.role_spec(name, set(), YELLOW, app.BASE_MEMBER_PERMISSIONS))
    for name in ("Suspended Staff", "Strike 1", "Strike 2", "Strike 3"):
        app.ROLE_BLUEPRINTS.append(app.role_spec(name, set(), BLUE, set()))
    lock = asyncio.Lock()
    guild_obj = discord.Object(id=app.GUILD_ID)
    app.tree.remove_command("setupserver", guild=guild_obj)
    app.tree.remove_command("setup", guild=guild_obj)
    group = app_commands.Group(name="setup", description="Owner-only Ryanair Virtual server setup",
                               guild_only=True, default_permissions=discord.Permissions.none())

    @group.command(name="server", description="Preview or rebuild the Ryanair Virtual server (owner only)")
    @app_commands.describe(confirm="Leave blank to preview. Type REBUILD to permanently replace all existing channels.")
    async def server(interaction: discord.Interaction, confirm: str = ""):
        guild = interaction.guild
        if not guild or guild.id != app.GUILD_ID or interaction.user.id != guild.owner_id:
            await interaction.response.send_message("Only the configured Discord server's actual owner can run this.", ephemeral=True)
            return
        total = len(PUBLIC) + len(PRIVATE) + sum(map(len, PUBLIC.values())) + sum(map(len, PRIVATE.values()))
        if confirm != CONFIRMATION:
            embed = discord.Embed(title="Ryanair Virtual • Server setup", color=BLUE,
                description=f"Preview: {len(PUBLIC)+len(PRIVATE)} categories and {total-len(PUBLIC)-len(PRIVATE)} channels. Existing channels: {len(guild.channels)}.\n\n**REBUILD permanently deletes every old channel and its messages.** Existing roles and emojis are kept; expected roles are created/updated. A structure-only backup is sent privately.\n\nUse `/setup server confirm:REBUILD` only when ready.")
            embed.set_footer(text="Ryanair Digital Assistant • 2026")
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return
        if lock.locked():
            await interaction.response.send_message("A server rebuild is already running.", ephemeral=True)
            return
        if not guild.me or not (guild.me.guild_permissions.manage_channels and guild.me.guild_permissions.manage_roles):
            await interaction.response.send_message("The bot needs Manage Channels and Manage Roles, with its role above the configured ranks.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with lock:
            old = await guild.fetch_channels()
            old_roles = await guild.fetch_roles()
            if len(old) + total > 500:
                await interaction.followup.send("Not enough room to stage the new layout safely. No changes made.", ephemeral=True)
                return
            if "COMMUNITY" in guild.features and not guild.me.guild_permissions.manage_guild:
                await interaction.followup.send("Community servers also require Manage Server to reconnect the rules and updates channels. No changes made.", ephemeral=True)
                return
            if any(not c.permissions_for(guild.me).manage_channels for c in old):
                await interaction.followup.send("Cannot manage every existing channel. No changes made.", ephemeral=True)
                return
            try:
                await interaction.user.send("Structure backup before the owner-requested rebuild. **This does not back up messages.**",
                                            file=backup_file(snapshot(guild, old, old_roles), guild.id))
            except (discord.Forbidden, discord.HTTPException):
                await interaction.followup.send("Could not deliver your private backup. Enable DMs and retry; no changes made.", ephemeral=True)
                return
            created, errors = [], []
            try:
                roles, protected = await ensure_roles(app, guild)
                new = await make_layout(app, guild, roles, created)
                if "COMMUNITY" in guild.features:
                    await guild.edit(rules_channel=new["rules"], public_updates_channel=new["action-logs"], reason=REASON)
                # Do not delete the old layout unless the new destinations are ready.
                bind_runtime(app, new, roles)
            except (discord.Forbidden, discord.HTTPException, TypeError, ValueError) as exc:
                LOG.exception("Staging failed; original channels preserved")
                asyncio.get_running_loop().call_later(60, app.bot._setup_expected_role_updates.clear)
                await interaction.followup.send(f"Staging failed ({type(exc).__name__}). Old channels were not deleted. Some new roles/channels may have been created; inspect them before retrying.", ephemeral=True)
                return
            deleted = set()
            # Child channels first, categories second, invocation channel last.
            ordered = sorted(old, key=lambda c: (c.id == interaction.channel_id, isinstance(c, discord.CategoryChannel)))
            for c in ordered:
                if await delete_channel(app, c, errors):
                    deleted.add(c.id)
            clear_deleted_ticket_state(app, deleted)
            app.save_data()
            from emoji_sync import ensure_original_emojis
            emoji_created, emoji_errors = await ensure_original_emojis(guild)
            errors.extend(emoji_errors)
            from channel_announcements import publish_all
            try:
                results = await publish_all(app, guild, channels=new)
                errors.extend(str(detail) for ok, detail in results if not ok)
                from channel_announcements import RyanairHelpRequestView
                support_embed = discord.Embed(title="Ryanair Virtual • Customer support", color=BLUE,
                    description="Use the button below to request help from our virtual airline support team.")
                support_embed.set_footer(text="Ryanair Digital Assistant • 2026")
                await new["support"].send(embed=support_embed, view=RyanairHelpRequestView(app))
                await new["support-faq"].send(embed=discord.Embed(title="Support FAQ", color=BLUE,
                    description="For verification, use #verify-help. For flight updates, see #departures. For other questions, open a support ticket."))
                if app.RYANAIR_WEBSITE_URL:
                    await new["website"].send(embed=discord.Embed(title="Ryanair Virtual website", color=BLUE,
                        description=app.RYANAIR_WEBSITE_URL))
                await new["information"].send(embed=discord.Embed(title="Welcome to Ryanair Virtual", color=BLUE,
                    description="A Roblox virtual airline community. Check #rules, #announcements, #departures and #ryanair-help to get started."))
            except Exception as exc:
                errors.append(f"Information embeds: {type(exc).__name__}")
            summary = discord.Embed(title="Ryanair Virtual • Rebuild " + ("completed with issues" if errors else "complete"),
                color=YELLOW, description=f"New channels/categories: **{len(created)}**\nOld channels removed: **{len(deleted)}/{len(old)}**\nRoles connected: **{len(roles)}**\nProtected roles retained: **{len(protected)}**\nNew generic custom emojis: **{emoji_created}**")
            if errors:
                summary.add_field(name="Issues", value="\n".join(errors)[:1024], inline=False)
            summary.set_footer(text="Ryanair Digital Assistant • 2026")
            try:
                await interaction.user.send(embed=summary)
            except discord.HTTPException:
                await new["action-logs"].send(embed=summary)
            # Keep only expected event IDs for a short period; late gateway events
            # are independently checked against the audit log's bot actor.
            loop = asyncio.get_running_loop()
            loop.call_later(60, app.bot._setup_expected_deletions.difference_update, deleted)
            role_updates = set(app.bot._setup_expected_role_updates)
            loop.call_later(60, app.bot._setup_expected_role_updates.difference_update, role_updates)

    @group.command(name="export", description="Privately export the current server structure (owner only)")
    async def export(interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or guild.id != app.GUILD_ID or interaction.user.id != guild.owner_id:
            await interaction.response.send_message("Server owner only.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        await interaction.followup.send("Structure backup (no message contents or member list).",
            file=backup_file(snapshot(guild, await guild.fetch_channels(), await guild.fetch_roles()), guild.id), ephemeral=True)

    app.tree.add_command(group, guild=guild_obj, override=True)

    async def resolve_on_ready():
        guild = app.bot.get_guild(app.GUILD_ID)
        if guild:
            legacy_layout.resolve_ids(app, guild)
    app.bot.add_listener(resolve_on_ready, "on_ready")

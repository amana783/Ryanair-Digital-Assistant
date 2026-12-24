"""Load Ryanair integrations, including non-destructive rank locks and ticket presets."""
from collections import Counter
import asyncio
import io
import json

import discord
from discord import app_commands

from channel_announcements import BANNER_PRESETS
import server_layout_v7 as legacy_layout
import server_layout_v16 as layout16
from server_layout_v4 import EXTRA_LEVEL_ROLES

# Only named, known channels are managed. No role/channel CRUD, no category
# syncing, no access changes in open tickets, and no changes on startup.
PUBLIC_READ = {
    "ryanair-regulations", "rules", "information", "website", "verify-help",
    "ryanair-help", "travel-assistant", "announcements", "press-releases",
    "development", "careers", "off-topic-announcements",
    "departures", "community-events", "support", "support-faq",
}
BOOSTER_CHANNELS = {"boosters", "booster-chat", "booster-channel"}
BOOSTER_NAMES = {"server booster", "server boosters", "booster", "boosters", "ryanair booster", "ryanair boosters"}

PRIVATE_CHANNELS = {
    "staff-announcements": ("staff", "senior"),
    "staff-resources": ("staff", "senior"),
    "staff-points": ("staff", "management"),
    "staff-chat": ("staff", "staff"),
    "staff-commands": ("staff", "staff"),
    "staff-absence": ("staff", "staff"),
    "management": ("management", "management"),
    "management-announcements": ("management", "senior"),
    "directors": ("directors", "directors"),
    "executive": ("executives", "executives"),
    "flight-operations": ("flight", "flight"),
    "flight-schedule": ("flight", "flight-publish"),
    "flight-assignments": ("flight", "flight-publish"),
    "flight-reports": ("flight", "flight"),
    "cabin-operations": ("cabin", "cabin"),
    "ground-operations": ("ground", "ground"),
    "recruitment-training": ("recruitment", "recruitment"),
    "people-recruitment": ("recruitment", "recruitment"),
    "training-schedule": ("recruitment", "careers-publish"),
    "staff-applications": ("recruitment", "recruitment"),
    "customer-support": ("support", "support"),
    "support-team": ("support", "support"),
    "ticket-commands": ("support", "support"),
    "development-team": ("development", "development"),
    "bug-reports": ("development", "development"),
    "action-logs": ("directors", None),
    "moderation-logs": ("directors", None),
    "ticket-logs": ("support", None),
}
SEND_FIELDS = ("send_messages", "send_messages_in_threads", "create_public_threads",
               "create_private_threads", "add_reactions", "use_application_commands")


def _existing_access(app):
    def level(minimum):
        return set().union(*(set(app.ROLE_LEVEL_NAMES.get(n, ())) | set(EXTRA_LEVEL_ROLES.get(n, ()))
                             for n in range(minimum, 6)))

    executives = set(layout16.EXECUTIVE_LEADERSHIP) | level(5) | {"Chief Marketing Officer"}
    directors = level(4) | executives | {
        "Director of Safety & Security", "Director of Communications",
        "Director of Flight Operations", "Director of Airport Operations",
    }
    management = level(3) | directors | {"Security Manager", "Team Leader"}
    staff = level(2) | management | {
        "Ryanair Roblox Staff Team", "Ryanair Staff Team", "Staff",
        "SEP Instructor", "Line Training Captain",
    }
    senior = directors | {"Senior Management", "Senior Manager", "Executive Management Team"}
    careers_publish = senior | {
        "Director of People & Recruitment", "Director of Recruitment & Human Resources",
        "Director of Recruitment & People", "Director of Talent", "Director of Training",
        "Human Resources Manager", "Human Resources Officer", "Recruitment Manager",
        "Recruitment Assessor", "Recruitment Officer", "Training Manager", "Careers Manager",
        "Careers Officer", "Careers Team", "Careers Staff", "Recruitment Team",
    }
    development_publish = senior | {
        "Developer", "Senior Developer", "Development Manager", "Director of Digital Development",
        "Development Team", "Development Staff", "Digital Development Team",
    }
    flight_publish = senior | {
        "Flight Operations Dispatcher", "Flight Dispatcher", "Airline Operations Manager",
        "Airport Operations Manager", "Base Manager", "Station Manager", "Base Supervisor",
        "European Bases Manager", "Chief Pilot", "Director of Flight Operations",
        "Director of Airport Operations",
    }
    support_publish = senior | set(layout16.CORE_SUPPORT) | {
        "Director of Customer Service", "Director of Customer Experience",
        "Customer Support Team", "Customer Support Staff", "Support Team", "Support Staff",
        "Verification Team", "Verification Staff",
    }
    community_publish = senior | {
        "Director of Community", "Events Officer", "Community Affairs Officer",
        "Community Engagement Officer", "Community Manager", "Events Team",
    }
    media_publish = senior | {
        "Director of Corporate Affairs", "Director of Communications",
        "Corporate Affairs Manager", "Public Affairs Officer", "Media & Communications Officer",
        "Media Team", "Media Manager", "Communications Officer", "Chief Marketing Officer",
    }
    departments = legacy_layout.access_map(app)
    return {
        "senior": senior, "careers-publish": careers_publish,
        "development-publish": development_publish, "flight-publish": flight_publish,
        "support-publish": support_publish, "community-publish": community_publish,
        "media-publish": media_publish,
        "executives": executives, "directors": directors, "management": management, "staff": staff,
        "flight": set(departments["flight-operations"]) | flight_publish | {"Line Training Captain", "SEP Instructor"},
        "cabin": set(departments["cabin-operations"]) | directors | {"SEP Instructor"},
        "ground": set(departments["ground-operations"]) | directors | {"Security Manager"},
        "recruitment": set(departments["people-recruitment"]) | careers_publish,
        "development": set(departments["development-team"]) | development_publish,
        "support": set(layout16.CORE_SUPPORT) | executives,
    }


def _publisher_access(name, access):
    # Exact per-channel editorial teams: generic staff/trainees do not publish.
    department = {
        "development": "development-publish",
        "careers": "careers-publish",
        "travel-assistant": "flight-publish",
        "departures": "flight-publish",
        "ryanair-help": "support-publish",
        "support": "support-publish",
        "support-faq": "support-publish",
        "verify-help": "support-publish",
        "website": "development-publish",
        "press-releases": "media-publish",
        "off-topic-announcements": "community-publish",
        "community-events": "community-publish",
    }.get(name, "senior")
    return set(access[department])


def _premium_role(role):
    return bool(role.is_premium_subscriber())


def _booster_role(role, counts):
    return _premium_role(role) or (
        not role.managed and counts[role.name] == 1 and role.name.casefold() in BOOSTER_NAMES
    )


def _clone(overwrite):
    return discord.PermissionOverwrite.from_pair(*overwrite.pair())


def _send(overwrite, allow):
    for flag in SEND_FIELDS:
        setattr(overwrite, flag, allow)
    # Thread creation is not needed to publish official announcements.
    if allow:
        overwrite.create_private_threads = False


def _key(overwrites):
    return {(type(target).__name__, target.id): tuple(p.value for p in overwrite.pair())
            for target, overwrite in overwrites.items()}


def _plan_channel(app, guild, channel, all_roles, access):
    name = channel.name.casefold()
    booster = name in BOOSTER_CHANNELS
    private = booster or name in PRIVATE_CHANNELS
    if not private and name not in PUBLIC_READ:
        return None, "unmanaged"
    if app.is_ticket_channel(channel.id):
        return None, "active ticket"
    counts = Counter(role.name for role in all_roles)
    known = {role.id: role for role in all_roles}
    if booster:
        allowed_roles = {r for r in all_roles if not r.is_default() and _booster_role(r, counts)}
        viewers = publishers = set()
        if not allowed_roles:
            return None, "no existing booster role found; channel left unchanged"
        booster_ids = {r.id for r in allowed_roles}
    else:
        if private:
            viewer_key, publisher_key = PRIVATE_CHANNELS[name]
            viewers = set(access[viewer_key])
            publishers = (set(access[publisher_key]) & viewers) if publisher_key else set()
        else:
            viewers = None
            publishers = _publisher_access(name, access)
        # Duplicate names are ambiguous; never grant an unfamiliar role.
        allowed_roles = {r for r in all_roles if not r.is_default() and not r.managed
                         and counts[r.name] == 1 and (r.name in publishers or (private and r.name in viewers))}
        if private and not any(role.name in viewers for role in allowed_roles):
            return None, "no unambiguous audience roles found"
        if not private and not allowed_roles:
            return None, "no unambiguous publisher roles found"
        booster_ids = set()

    old = channel.overwrites
    # Resolve uncached role overwrite targets against the freshly fetched roles.
    updated = {known.get(target.id, target) if not isinstance(target, discord.Member) else target: _clone(ow)
               for target, ow in old.items()}
    default = updated.get(guild.default_role, discord.PermissionOverwrite())
    _send(default, False)
    if private:
        default.view_channel = False
        default.read_message_history = False
    # Keep the old public visibility and history settings exactly as they were.
    updated[guild.default_role] = default

    old_ids = {target.id for target in old}
    for target in set(updated) | allowed_roles:
        if target.id == guild.default_role.id or target.id == guild.me.id:
            continue
        role = known.get(target.id) if isinstance(target, discord.Role) else None
        if role and role.managed and (not booster or role.is_bot_managed()):
            # Preserve bot integrations. For boosters, the native premium role
            # is explicitly allowed, and other human managed roles are not.
            continue
        if isinstance(target, discord.Member) and (target.bot or target.id == guild.owner_id):
            continue
        if not role and not isinstance(target, discord.Member):
            # Unknown/uncached overwrite subjects are kept rather than guessed.
            continue
        ow = updated.get(target, discord.PermissionOverwrite())
        names = {role.name} if role and counts[role.name] == 1 else (
            {r.name for r in target.roles if counts[r.name] == 1} if isinstance(target, discord.Member) else set()
        )
        if private:
            if booster:
                can_view = role.id in booster_ids if role else any(r.id in booster_ids for r in target.roles)
                can_write = can_view
            else:
                can_view = bool(names & viewers)
                can_write = bool(names & publishers)
            if role:
                if can_view:
                    # Explicit per-role deny is preserved rather than widened.
                    if booster or ow.view_channel is not False:
                        ow.view_channel = True
                        ow.read_message_history = True
                        _send(ow, can_write)
                else:
                    if target.id in old_ids:
                        ow.view_channel = False
                        ow.read_message_history = False
                        _send(ow, False)
            elif target.id in old_ids:
                # Member-specific denies and existing task-specific exceptions
                # are never converted into grants.
                if not can_view:
                    ow.view_channel = False
                    ow.read_message_history = False
                    _send(ow, False)
                elif not can_write:
                    _send(ow, False)
        else:
            can_write = bool(names & publishers)
            if role and can_write and ow.view_channel is not False:
                _send(ow, True)
            elif target.id in old_ids and not can_write:
                _send(ow, False)
        if not ow.is_empty():
            updated[target] = ow
    # Keep the bot's effective pre-change channel permissions on a member
    # overwrite if it does not have administrator bypass. No new privilege.
    bot_perms = channel.permissions_for(guild.me)
    if not bot_perms.administrator:
        bot_ow = updated.get(guild.me, discord.PermissionOverwrite())
        for flag in ("view_channel", "read_message_history", "send_messages", "send_messages_in_threads",
                     "embed_links", "attach_files", "add_reactions", "manage_channels", "manage_roles", "manage_messages"):
            if getattr(bot_perms, flag, False):
                setattr(bot_ow, flag, True)
        if not bot_ow.is_empty():
            updated[guild.me] = bot_ow
    if _key(updated) == _key(old):
        return None, "already compliant"
    return updated, ("booster-role only" if booster else "private rank lock" if private else "department publishers only; everyone else read-only")


def _permission_backup(plan):
    data = {
        "notice": "Channel overwrite backup only. No messages or memberships are included.",
        "channels": [
            {"id": ch.id, "name": ch.name, "overwrites": [
                {"id": t.id, "type": type(t).__name__, "allow": o.pair()[0].value, "deny": o.pair()[1].value}
                for t, o in ch.overwrites.items()
            ]}
            for ch, _, _ in plan
        ],
    }
    return discord.File(io.BytesIO(json.dumps(data, indent=2).encode("utf-8")),
                        filename="ryanair-channel-permissions-backup.json")


def setup_permissions(app):
    group = app.tree.get_command("setup", guild=discord.Object(id=app.GUILD_ID))
    if not isinstance(group, app_commands.Group):
        raise RuntimeError("The owner setup group is missing")
    guard = asyncio.Lock()

    @group.command(name="permissions", description="Preview or apply existing channel rank locks; never rebuild")
    @app_commands.describe(confirm="Leave blank for preview. Type APPLY to update existing channel permissions.")
    async def permissions(interaction: discord.Interaction, confirm: str = ""):
        guild = interaction.guild
        if not guild or guild.id != app.GUILD_ID or interaction.user.id != guild.owner_id:
            await interaction.response.send_message("Only the configured server owner can do this.", ephemeral=True)
            return
        if guard.locked():
            await interaction.response.send_message("A permission update is already running.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with guard:
            if not guild.me or not guild.me.guild_permissions.manage_channels or not guild.me.guild_permissions.manage_roles:
                await interaction.followup.send("I need Manage Channels and Manage Roles. No changes made.", ephemeral=True)
                return
            channels = await guild.fetch_channels()
            roles = await guild.fetch_roles()
            access = _existing_access(app)
            plan, skipped = [], []
            for ch in channels:
                if not isinstance(ch, discord.TextChannel):
                    continue
                new, reason = _plan_channel(app, guild, ch, roles, access)
                if new is None:
                    if reason not in {"unmanaged", "active ticket", "already compliant"}:
                        skipped.append(f"#{ch.name}: {reason}")
                    continue
                if not ch.permissions_for(guild.me).manage_roles or not ch.permissions_for(guild.me).manage_channels:
                    skipped.append(f"#{ch.name}: missing channel management permissions")
                    continue
                plan.append((ch, new, reason))
            preview = discord.Embed(title="Ryanair Virtual • Channel permissions",
                description=f"**{len(plan)}** existing channels need changes. **{len(roles)}** roles and **{len(channels)}** channels remain intact. "
                            "No channel, role, message, emoji or membership is deleted or created.",
                color=app.RYANAIR_BLUE)
            preview.set_image(url=BANNER_PRESETS["general"])
            preview.set_footer(text="Ryanair Digital Assistant • Owner only")
            details = chr(10).join(f"#{ch.name}: {reason}" for ch, _, reason in plan) or "No changes required."
            preview.add_field(name="Permission plan", value=details[:1024], inline=False)
            if skipped:
                preview.add_field(name="Skipped", value=chr(10).join(skipped)[:1024], inline=False)
            if confirm.strip().upper() != "APPLY":
                preview.add_field(name="Next step", value="Use /setup permissions confirm:APPLY to apply this plan. "
                                  "Unmanaged channels, active tickets, existing public visibility and unresolved or integration-specific overwrites are left alone.", inline=False)
                await interaction.followup.send(embed=preview, ephemeral=True)
                return
            if not plan:
                await interaction.followup.send(embed=preview, ephemeral=True)
                return
            # Deliver the exact pre-change overwrites privately before editing.
            await interaction.followup.send(embed=preview, file=_permission_backup(plan), ephemeral=True)
            done, errors = [], []
            for ch, new, _ in plan:
                try:
                    await ch.edit(overwrites=new, reason="Owner confirmed non-destructive Ryanair channel rank locks")
                    verified = await guild.fetch_channel(ch.id)
                    if _key(verified.overwrites) != _key(new):
                        errors.append(f"#{ch.name}: could not verify every overwrite")
                    else:
                        done.append(ch.name)
                except (discord.Forbidden, discord.HTTPException, ValueError, TypeError) as exc:
                    errors.append(f"#{ch.name}: {type(exc).__name__}")
                await asyncio.sleep(0.25)
            result = discord.Embed(title="Permission repair complete", color=app.RYANAIR_BLUE,
                description=f"Verified: **{len(done)}/{len(plan)}** channels. Existing roles and channels retained.")
            if errors:
                result.add_field(name="Not verified", value=chr(10).join(errors)[:1024], inline=False)
            result.set_footer(text="Ryanair Digital Assistant")
            await interaction.followup.send(embed=result, ephemeral=True)


TICKET_PRESETS = {
    "welcome": ("Welcome to Ryanair Support", "Thank you for contacting Ryanair Virtual Customer Support. "
                "A member of our team is here to help. Please tell us what you need assistance with, including "
                "any relevant details or screenshots. Do not share passwords or private account information.", "help"),
    "pause": ("Support update", "We need a little more time to look into your request. Your ticket is still open. "
              "Thank you for your patience; we'll provide an update as soon as we have more information.", "support"),
    "new-staff": ("A new member of staff is assisting", "Your ticket has been handed to another member of our support team. "
                  "We'll review the conversation so you don't have to repeat yourself. Thank you for your patience.", "help"),
    "update": ("We're looking into your request", "Our team is reviewing your request and will update you when we have more information. "
               "If anything has changed, please let us know here.", "support"),
    "resolved": ("Is everything resolved?", "We hope your issue has been resolved. Please confirm whether you need any further help. "
                 "Your ticket stays open until our team closes it.", "help"),
}


def setup_ticket_presets(app):
    guild_obj = discord.Object(id=app.GUILD_ID)
    for old in ("snippet", "snippetadd", "snippetlist", "snippetdelete", "ticketpreset"):
        app.tree.remove_command(old, guild=guild_obj)
    group = app_commands.Group(name="ticketpreset", description="Send polished customer support replies in an active ticket")

    def make_callback(preset):
        async def callback(interaction: discord.Interaction):
            guild = interaction.guild
            channel = interaction.channel
            if not guild or guild.id != app.GUILD_ID or not isinstance(channel, discord.TextChannel):
                await interaction.response.send_message("Use this in a support ticket.", ephemeral=True)
                return
            if not app.is_ticket_channel(channel.id):
                await interaction.response.send_message("This is not an active support ticket.", ephemeral=True)
                return
            if not (interaction.user.id == guild.owner_id or app.is_support_staff(interaction.user)):
                await interaction.response.send_message("Only authorised, qualified support staff can send ticket presets.", ephemeral=True)
                return
            if not channel.permissions_for(interaction.user).send_messages:
                await interaction.response.send_message("You don't have permission to reply in this ticket.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True, thinking=True)
            user_id = app.get_user_id_from_channel(channel.id)
            if not user_id:
                await interaction.followup.send("The customer account for this ticket could not be found.", ephemeral=True)
                return
            title, body, banner = TICKET_PRESETS[preset]
            embed = discord.Embed(title=title, description=body, color=app.RYANAIR_BLUE, timestamp=app.now())
            embed.set_author(name="Ryanair Virtual • Customer Support")
            embed.set_image(url=BANNER_PRESETS[banner])
            embed.set_footer(text="Ryanair Digital Assistant")
            try:
                user = app.bot.get_user(int(user_id)) or await app.bot.fetch_user(int(user_id))
                await user.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            except (discord.Forbidden, discord.HTTPException, ValueError, TypeError):
                await interaction.followup.send("The customer could not receive the DM. No preset was sent.", ephemeral=True)
                return
            app.last_activity[channel.id] = app.now()
            app.save_data()
            record = embed.copy()
            record.set_footer(text=f"Preset sent by {interaction.user.display_name} • Ryanair Digital Assistant")
            try:
                await channel.send(embed=record, allowed_mentions=discord.AllowedMentions.none())
            except (discord.Forbidden, discord.HTTPException):
                await interaction.followup.send("Preset delivered to the customer, but I could not record it in this ticket.", ephemeral=True)
                return
            await interaction.followup.send("Preset delivered to the customer and logged in this ticket.", ephemeral=True)
        return callback

    for preset, (title, _, _) in TICKET_PRESETS.items():
        group.add_command(app_commands.Command(name=preset, description=title, callback=make_callback(preset)))
    app.tree.add_command(group, guild=guild_obj, override=True)
    print("TICKET PRESETS READY: welcome, pause, new-staff, update, resolved; old snippet commands retired.", flush=True)


def setup(app):
    import role_sync
    role_sync.setup(app)

    # Retire four old top-level commands first; this frees capacity for the
    # existing grammar and application modules. Saved snippet data is retained.
    setup_ticket_presets(app)

    import server_setup_2026
    server_setup_2026.setup(app)
    setup_permissions(app)

    import ticket_grammar_access
    ticket_grammar_access.setup(app)

    import log_channels
    log_channels.setup(app)

    import emoji_sync
    emoji_sync.setup(app)

    import application_commands
    application_commands.setup(app)

    import command_slot_swap
    command_slot_swap.setup(app)

    import channel_announcements
    channel_announcements.setup(app)

    import slash_command_repair
    slash_command_repair.setup(app)

    import aideal_toggle
    aideal_toggle.setup(app)

    print("Ryanair server sync ready: non-destructive channel rank locks, ticket presets, setup, grammar and announcements.", flush=True)

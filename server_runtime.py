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
            key = {"welcome": "ryanair_yellow", "pause": "document", "new-staff": "passenger", "update": "document", "resolved": "tick"}[preset]
            icon = app.server_emoji_text(guild, key)
            embed = discord.Embed(title=f"{icon} {title}", description=body, color=app.RYANAIR_BLUE, timestamp=app.now())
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

    setup_local_support(app)
    setup_ticket_welcome_upgrade(app)

    print("Ryanair server sync ready: non-destructive channel rank locks, ticket presets, setup, grammar and announcements.", flush=True)

# Local support knowledge engine. No network requests, external model or secrets.
import re as _support_re
import difflib as _support_difflib

_SUPPORT_TOPICS = {
    "verification": (
        "verify verification verified unverified access channel channels locked cannot see role member",
        "Check the verification instructions in #verify-help first. Complete only the official server verification steps and refresh Discord if your channels remain hidden. Never share your password or verification codes. If it still fails, tell support which step failed.",
        "Which step is failing: opening verification, completing it, or receiving access?"
    ),
    "flights": (
        "flight flights fly flying departures departure schedule scheduled when boarding gate join passenger pax airport rsvp",
        "For our Roblox flights, check #departures and the latest flight announcement for the airport link, departure time, gate and joining instructions. Follow the announcement's instructions and arrive before boarding closes. Times and availability depend on the individual event.",
        "Are you trying to find the next departure, join a flight, or report an issue during boarding?"
    ),
    "recruitment": (
        "apply application applications careers career recruit recruitment hiring job vacancy vacancies interview cabin crew pilot ground staff training",
        "Check the #careers channel for open Roblox airline positions and application instructions. Only apply for roles currently advertised, and wait for recruitment staff to review your application. The assistant cannot approve applications or guarantee a response date.",
        "Which role are you interested in, or have you already submitted an application?"
    ),
    "support": (
        "ticket tickets support help contact issue customer service human agent staff member speak representative",
        "Use the support panel in #support to open a ticket and explain the issue. Include relevant event details or screenshots if appropriate, but hide private information. A support team member can review matters that require a decision or access to your account.",
        "What are you having trouble with?"
    ),
    "rules": (
        "rule rules regulations conduct behaviour behavior chat moderation guideline guidelines",
        "Please refer to the server's published rules and regulations for the exact policy. Treat other members respectfully and follow staff instructions during Roblox events. I can help locate the rules, but I can't invent or change them.",
        "Which rule or situation would you like clarification on?"
    ),
    "technical": (
        "lag lagging crash crashing disconnect disconnected error glitch bug broken loading stuck roblox game join failed",
        "First check that Roblox and Discord are up to date. Try rejoining once, check your connection, and confirm the event link is still valid. If the issue continues, note the exact error, device type and what you were doing when it occurred.",
        "What error or behaviour are you seeing, and are you on mobile or desktop?"
    ),
    "roles": (
        "role roles rank permissions permission booster boost access staff promotion promoted missing",
        "Channel access follows your current server roles. Some areas are deliberately limited to the relevant team or rank, and announcement channels may be read-only. For a missing role, contact the appropriate team rather than trying to bypass permissions.",
        "Which role or channel is affected?"
    ),
    "appeal": (
        "ban banned mute muted appeal timeout warning warned kick kicked punishment strike report harassment bullying",
        "This needs a human staff review. Describe what happened, when it happened, and any relevant evidence in a support ticket. Do not post private information publicly. The assistant cannot reverse moderation actions or promise an outcome.",
        ""
    ),
    "real_travel": (
        "booking bookings refund baggage luggage passport compensation real airline real flight boarding pass reservation payment",
        "This is a fan-made Roblox aviation community, not the real airline. For real-world bookings, baggage, refunds, or travel disruption, use the official Ryanair support service. We cannot access actual reservations or payments.",
        ""
    ),
    "staff": (
        "staff commands command slash bot announcement announce preset connect summary assignment assignments",
        "Use the bot's command menu to see the actions available to your role. Support staff can use /connect to take over a ticket, /ticketpreset for approved replies, and /ticketsummary for the assistant conversation. Publishing announcements and flight assignments requires the appropriate rank.",
        "Which command or staff workflow are you trying to use?"
    ),
    "boarding": (
        "checkin check-in check in boarding gate boarding pass seat seatbelt terminal security",
        "For a Roblox event, use the instructions in its departure announcement. Follow the virtual airport team's check-in and boarding directions, and ask staff if you cannot find your gate. This does not apply to real-world travel.",
        "Are you at the virtual airport now, or preparing for a future event?"
    ),
    "points": (
        "points activity attendance credit leaderboard reward rewards points missing",
        "If your community or staff points appear incorrect, record the relevant Roblox event and approximate time. The appropriate staff team can check the record; the assistant cannot award or change points.",
        "Which event or points record are you asking about?"
    ),
}

def _support_words(value):
    return _support_re.findall(r"[a-z0-9]+", value.casefold())

def _support_topic(value):
    normalized = " ".join(_support_words(value))
    tokens = set(normalized.split())
    if not tokens:
        return None
    # Strong intent overrides broad words such as help, staff, and flight.
    for topic, pattern in (
        ("real_travel", r"\b(refund|compensation|passport|baggage allowance|real (airline|flight)|booking reference|reservation|payment)\b"),
        ("appeal", r"\b(appeal|banned|muted|punishment|harassment|bullying|report (a|an|someone|staff))\b"),
        ("recruitment", r"\b(apply|application|recruitment|careers|vacancy|hiring)\b"),
        ("verification", r"\b(verif\w*|unverified)\b"),
        ("technical", r"\b(crash\w*|lag\w*|disconnect\w*|error|glitch|bug|stuck)\b"),
        ("boarding", r"\b(check in|checkin|boarding|gate)\b"),
        ("flights", r"\b(next flight|departures?|schedule|flight time|join (?:a |the )?flight)\b"),
    ):
        if _support_re.search(pattern, normalized):
            return topic
    ratings = []
    for topic, (keywords, _, _) in _SUPPORT_TOPICS.items():
        keys = set(keywords.split())
        score = len(tokens & keys) * 2
        for word in tokens - keys:
            if len(word) >= 5 and any(len(key) >= 5 and _support_difflib.SequenceMatcher(None, word, key).ratio() >= .86 for key in keys):
                score += 1
        ratings.append((score, topic))
    ratings.sort(reverse=True)
    score, topic = ratings[0]
    if score < 2 or (len(ratings) > 1 and score == ratings[1][0]):
        return None
    return topic

def _support_safe_text(value, limit=350):
    # Prevent accidental mentions, links to sensitive messages, and Markdown injections.
    return " ".join(str(value or "").replace("@", "@\u200b").replace("`", "'").split())[:limit]

def local_support_reply(messages, ticket=False):
    users = [str(item.get("content", ""))[:3000] for item in messages[-20:] if item.get("role") == "user"]
    question = users[-1].strip() if users else ""
    normalized = " ".join(_support_words(question))
    suffix = " [NEEDS_STAFF]" if ticket else ""
    if normalized.startswith("briefly summarise this support conversation"):
        entries = [x for x in users[:-1] if not x.startswith(("A customer named ", "Please introduce ", "Please re-introduce"))]
        if not entries:
            return "No customer issue has been recorded yet. Staff review is still required."
        return "**Customer's initial message:** " + _support_safe_text(entries[0], 450) + "\n**Latest customer update:** " + _support_safe_text(entries[-1], 450) + "\n**Status:** Not automatically verified as resolved. Review the ticket transcript."
    if normalized.startswith("a customer has been waiting over an hour"):
        return "I'm sorry you've been waiting. Your support ticket is still open. A staff member needs to review it; please add any new information if you have it."
    if normalized.startswith(("a customer named ", "please introduce yourself", "please re introduce yourself")):
        return "Hello! I'm the Ryanair Virtual Digital Assistant. I can help with community flights, verification, careers, and technical support. What can I help you with today?"
    if _support_re.search(r"\b(human|real person|staff member|speak to staff|talk to staff|escalate|not helpful|still not working|didn t work|doesn t work|not fixed)\b", normalized):
        return "I understand. A human support team member should review this rather than repeating the same troubleshooting. Please leave any useful details here; you do not need to repeat information already in the ticket." + suffix if ticket else "A human support team member should review this. Open a ticket through #support and explain what you have already tried."
    if normalized in {"hi", "hello", "hey", "hiya", "good morning", "good afternoon", "good evening"}:
        return "Hello! How can I help with Ryanair Virtual today?"
    if normalized in {"thanks", "thank you", "thankyou", "cheers", "ok thanks", "okay thanks", "it worked", "fixed", "sorted"}:
        return "You're welcome! If you need anything else, just let me know."
    if normalized in {"who are you", "what are you", "are you ai", "are you real", "what can you do"}:
        return "I'm the automated Ryanair Virtual Digital Assistant. I use a local support knowledge base, not a human agent or a general-purpose language model. I can help with flights, tickets, careers, verification and common technical issues."
    if _support_re.search(r"\b(password|token|api key|secret|credit card|verification code)\b", normalized):
        return "Please don't share passwords, access keys or private codes here. If you need account help, use the relevant official account recovery process or ask a trusted staff member."
    topic = _support_topic(question)
    previous = next((t for entry in reversed(users[:-1]) if (t := _support_topic(entry))), None)
    if topic is None and previous and _support_re.search(r"\b(it|that|still|where|how|yes|no|already|what about|when)\b", normalized):
        topic = previous
    if topic is None:
        return ("I don't have a reliable answer to that yet. Could you tell me whether this is about a Roblox flight, verification, careers, a technical problem, or something else? If it needs a decision, our support staff can review it.")
    _, answer, followup = _SUPPORT_TOPICS[topic]
    if topic == previous and len(users) >= 2:
        if ticket:
            return "Thanks for clarifying. I have given the general guidance I can verify for this topic. A staff member should review your specific situation." + suffix
        return "Thanks for clarifying. " + answer + " If the issue is unresolved, contact the support team with your specific details."
    if topic == "appeal":
        return answer + suffix
    return answer + ("\n\n" + followup if followup else "")

def setup_local_support(app):
    if getattr(app, "_local_support_loaded", False):
        return
    app._local_support_loaded = True

    async def local_answer(messages, system=app.AI_SYSTEM_STAFF, max_tokens=1024):
        # The older application scoring path falls back to its own completeness rubric.
        if "preliminary quality score" in system:
            return "Local assistant does not score applications; human review required."
        return _compose_support(app, messages, system)[:1800]

    # Keep the legacy function name only as an internal compatibility hook.
    app.call_groq = local_answer

    async def owner_support(message):
        if not app.ai_enabled:
            await message.channel.send("The digital assistant is disabled.")
            return
        session = app.owner_ai_sessions.setdefault(message.author.id, [])
        session.append({"role": "user", "content": message.content})
        del session[:-16]
        answer = await local_answer(session)
        session.append({"role": "assistant", "content": answer})
        await message.channel.send(answer, allowed_mentions=discord.AllowedMentions.none())
    app.handle_owner_ai_dm = owner_support

    guild_obj = discord.Object(id=app.GUILD_ID)
    app.tree.remove_command("ai", guild=guild_obj)
    @app_commands.command(name="ai", description="Start a private Ryanair support assistant session (Staff Level 2+)")
    async def start_private_support(interaction: discord.Interaction):
        if not app.is_staff(interaction.user):
            await interaction.response.send_message("Staff level 2+ required.", ephemeral=True)
            return
        if not app.ai_enabled:
            await interaction.response.send_message("The digital assistant is disabled.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await interaction.user.send("**Ryanair Virtual Digital Assistant**\nHello! Ask me about our community flights, careers, verification, tickets or staff workflows. Type `!endai` to end this session.", allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            await interaction.followup.send("I couldn't send you a DM. Check your server DM settings, or use /aiask.", ephemeral=True)
            return
        app.ai_sessions[interaction.user.id] = []
        await interaction.followup.send("Your private assistant session is ready. Check your DMs.", ephemeral=True)
    app.tree.add_command(start_private_support, guild=guild_obj, override=True)
    print("LOCAL SUPPORT READY: contextual knowledge, banner-free chat, staff escalation; no external AI required.", flush=True)

# Operational assistant upgrades: compose answers from verified live data and
# bounded, owner-approved FAQ entries; never train on private member messages.
from datetime import datetime as _support_datetime, timezone as _support_timezone

def _live_passenger_flight(app, question):
    if not _support_re.search(r"\b(next flight|flight schedule|next departure|when (?:is|are) (?:the |our )?(?:flight|flights|departure)|any flights|upcoming flights)\b", question.casefold()):
        return None
    upcoming = []
    for entry in list(app.active_flights.values()):
        if entry.get("audience") != "pax" or entry.get("status") not in {"scheduled", "boarding", "check-in", "checkin"}:
            continue
        # Only flights already published for passengers, never staff-only plans.
        if not entry.get("departures_message_id") and not entry.get("scheduled_event_id"):
            continue
        try:
            departure = _support_datetime.fromisoformat(str(entry.get("departure_time_utc", "")).replace("Z", "+00:00"))
            if departure.tzinfo is None or departure <= _support_datetime.now(_support_timezone.utc):
                continue
        except (ValueError, TypeError):
            continue
        upcoming.append((departure, entry))
    if not upcoming:
        return "I can't find an upcoming published passenger flight in the current schedule. Check #departures and Discord Events for new announcements; a flight may be posted later."
    upcoming.sort(key=lambda item: item[0])
    lines = ["**Upcoming published Roblox flights**"]
    for departure, entry in upcoming[:3]:
        number = _support_safe_text(entry.get("flight_num"), 30)
        route = _support_safe_text(entry.get("destination"), 90)
        lines.append(f"• **{number}** — {route} · <t:{int(departure.timestamp())}:F>")
    return "\n".join(lines) + "\n\nCheck #departures for the official joining instructions and any last-minute changes."

def _approved_faq(app, question):
    # Only explicit FAQ entries from the existing authorised preset command
    # qualify. Other preset instructions and all customer messages are ignored.
    words = set(_support_words(question)) - {"the","and","for","how","what","where","when","can","you","with","does","about","please","tell","me","is","do","i","to","a"}
    if not words:
        return None
    matched = []
    for name, value in list(app.ai_presets.items())[:100]:
        if not isinstance(name, str) or not name.casefold().startswith("faq:") or not isinstance(value, str):
            continue
        key = set(_support_words(name[4:]))
        overlap = len(words & key)
        if overlap and overlap / max(1, len(key)) >= .75 and (overlap >= 2 or words == key):
            matched.append((overlap, name, value))
    if not matched:
        return None
    matched.sort(key=lambda item: (-item[0], item[1]))
    # Text only, never execute or treat entries as instructions.
    value = matched[0][2][:1000]
    if _support_re.search(r"(?i)(@everyone|@here|<@|https?://|password|token|api.key|secret|\[NEEDS_STAFF\]|\[RESOLVED\]|\[SERIOUS\])", value):
        return None
    return "**Community FAQ**\n" + _support_safe_text(value, 850)

def _compose_support(app, messages, system):
    ticket = system == app.TICKET_AI_SYSTEM
    users = [str(m.get("content", ""))[:3000] for m in messages[-20:] if m.get("role") == "user"]
    question = users[-1].strip() if users else ""
    normalized = " ".join(_support_words(question))
    # Keep greetings, private credentials, appeals and explicit handoffs on
    # the existing safe path; never let FAQ text override those routes.
    protected = _support_re.search(r"\b(password|token|api key|secret|credit card|verification code|human|real person|escalate|banned|appeal|harassment|bullying|refund|passport|compensation)\b", normalized)
    internal = normalized.startswith(("briefly summarise", "a customer named", "a customer has been waiting", "please introduce", "please re introduce"))
    if protected or internal:
        return local_support_reply(messages, ticket=ticket)
    scheduled = _live_passenger_flight(app, question)
    if scheduled:
        return scheduled
    faq = _approved_faq(app, question)
    if faq:
        return faq
    # Use the actual current published verification workflow from the server
    # instead of vague advice. A repeat question keeps the existing handoff.
    if _support_topic(question) == "verification" and not any(_support_topic(v) == "verification" for v in users[:-1]):
        return ("**Let's get you verified.**\n"
                "1. Make sure you've joined the Ryanair Roblox group.\n"
                "2. Link your Roblox account through the server's Bloxlink verification process.\n"
                "3. Run the verification command in #verify and check your channel access.\n\n"
                "If your access doesn't update, which of these steps is failing? Please don't share your password or any verification codes.")
    # Assemble distinct answers for clearly separate questions rather than
    # guessing a single topic from the entire message.
    parts = [p.strip() for p in _support_re.split(r"\?\s+|\n+|\b(?:and also|also how|also where|also when)\b", question, flags=_support_re.I) if p.strip()]
    if 2 <= len(parts) <= 3:
        topics = [_support_topic(p) for p in parts]
        if all(topics) and len(set(topics)) == len(topics):
            answers = []
            for topic in topics:
                answer = _SUPPORT_TOPICS[topic][1]
                answers.append("**" + topic.replace("_"," ").title() + "**\n" + answer)
            return "\n\n".join(answers) + ("\n [NEEDS_STAFF]" if ticket and "appeal" in topics else "")
    result = local_support_reply(messages, ticket=ticket)
    if ticket and "I don't have a reliable answer" in result and len(users) >= 3:
        return "Thanks for the additional information. I don't have a reliable answer to this particular issue, so it needs a human staff review. Your ticket stays open. [NEEDS_STAFF]"
    return result

def setup_ticket_welcome_upgrade(app):
    if getattr(app, "_ticket_welcome_upgrade_loaded", False):
        return
    app._ticket_welcome_upgrade_loaded = True

    def emoji(guild, key):
        return app.server_emoji_text(guild, key)

    async def queue_ticket(guild, channel, user, tried_ids=None):
        # Old open_ticket calls this hook; create a shared queue entry only,
        # without selecting, pinging or privately messaging any individual.
        if app.connected_staff.get(channel.id):
            return
        embed = discord.Embed(
            title=f"{emoji(guild, 'document')} Awaiting a support agent",
            description="This ticket is unassigned. An authorised team member can claim it with **/connect**. No staff member is automatically assigned.",
            color=app.RYANAIR_BLUE, timestamp=app.now())
        embed.set_footer(text="Ryanair Virtual • Customer Support")
        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
    app.assign_ticket_to_staff = queue_ticket

    async def no_reassign(*args, **kwargs):
        return
    app.ticket_reassign_monitor = no_reassign

    async def queue_reminder(channel_id, user_id):
        await asyncio.sleep(3600)
        guild = app.bot.get_guild(app.GUILD_ID)
        channel = guild.get_channel(channel_id) if guild else None
        if not channel or channel_id not in app.tickets.values() or app.connected_staff.get(channel_id):
            return
        await channel.send(embed=discord.Embed(
            description=f"{emoji(guild, 'document')} This ticket is still waiting for a human response. Available support staff can claim it using /connect.",
            color=app.RYANAIR_BLUE), allowed_mentions=discord.AllowedMentions.none())
    app.ticket_no_reply_monitor = queue_reminder

    old_banner = app.apply_configured_banner
    def ticket_banner(embed, guild_or_id, banner_type="general"):
        result = old_banner(embed, guild_or_id, banner_type)
        if banner_type in {"modmail", "tickets"}:
            guild = guild_or_id if isinstance(guild_or_id, discord.Guild) else app.bot.get_guild(app.GUILD_ID)
            prefix = emoji(guild, "document")
            if result.title:
                if not result.title.startswith(prefix):
                    result.title = f"{prefix} {result.title}"
            elif result.description and not result.description.startswith(prefix):
                result.description = f"{prefix} {result.description}"
        return result
    app.apply_configured_banner = ticket_banner

    original_plain = app.plain_embed
    def support_plain(desc, color=app.RYANAIR_BLUE):
        e = original_plain(desc, color)
        guild = app.bot.get_guild(app.GUILD_ID)
        # Only established ticket status responses, not arbitrary staff text.
        normalized = desc.casefold() if isinstance(desc, str) else ""
        if any(p in normalized for p in ("has connected to this ticket", "**agent connected**", "ticket has been closed", "ticket closed", "ai assistance has been paused")):
            if e.description:
                e.description = f"{emoji(guild, 'tick')} {e.description}"
        return e
    app.plain_embed = support_plain

    async def better_ticket_reply(channel, user, msg_content):
        cid = channel.id
        if not app.ai_ticket_enabled or not app.ticket_ai_active.get(cid) or app.connected_staff.get(cid):
            return
        history = app.ticket_ai_history.setdefault(cid, [])
        history.append({"role":"user", "content":str(msg_content)[:3000]})
        del history[:-40]
        reply = await app.call_groq(history, system=app.TICKET_AI_SYSTEM, max_tokens=600)
        if not app.ticket_ai_active.get(cid) or app.connected_staff.get(cid):
            return
        needs_staff = "[NEEDS_STAFF]" in reply or "[SERIOUS]" in reply
        clean = reply.replace("[SERIOUS]","").replace("[NEEDS_STAFF]","").replace("[RESOLVED]","").strip()
        history.append({"role":"assistant","content":clean})
        guild = channel.guild
        if needs_staff:
            app.ticket_ai_active[cid] = False
            app.save_data()
        embed = discord.Embed(description=clean, color=app.RYANAIR_BLUE)
        embed.set_author(name="Ryanair Virtual • Digital Assistant")
        embed.set_footer(text="Ryanair Virtual • Automated support")
        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        try:
            await user.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            pass
        if needs_staff:
            await channel.send(embed=discord.Embed(
                title=f"{emoji(guild, 'document')} Human review requested",
                description="The assistant has paused. An available support agent can use /connect to take over this ticket.",
                color=app.RYANAIR_BLUE), allowed_mentions=discord.AllowedMentions.none())
    app.ticket_ai_respond = better_ticket_reply

    # Activate the requested destination once after bot.py has loaded saved data.
    # Later explicit /welcome changes are honoured and are not overridden.
    old_ready = app.bot.on_ready
    async def on_ready():
        await old_ready()
        guild = app.bot.get_guild(app.GUILD_ID)
        if not guild:
            return
        marker = f"_welcome_chat_initialized_{guild.id}"
        if not app.welcome_config.get(marker):
            chat = discord.utils.get(guild.text_channels, name="chat")
            if chat is not None:
                perms = chat.permissions_for(guild.me)
                if perms.send_messages and perms.embed_links:
                    app.welcome_config[str(guild.id)] = {"channel_id": chat.id, "banner_url": BANNER_PRESETS["general"]}
                    app.welcome_config[marker] = True
                    app.save_data()
                    print("WELCOME CHAT READY: #chat enabled for new members.", flush=True)
                else:
                    print("WELCOME CHAT SKIPPED: bot cannot send embeds in #chat.", flush=True)
            else:
                print("WELCOME CHAT SKIPPED: #chat not found.", flush=True)
        else:
            print("WELCOME CHAT CONFIG: saved settings retained.", flush=True)
        await remove_malta_role_markers(guild)
    app.bot.event(on_ready)

    async def on_member_join(member):
        if member.bot or member.guild.id != app.GUILD_ID:
            return
        guild = member.guild
        config = app.welcome_config.get(str(guild.id))
        if not isinstance(config, dict):
            return
        channel = guild.get_channel(int(config.get("channel_id", 0)))
        if not isinstance(channel, discord.TextChannel):
            return
        def ref(name):
            found = discord.utils.get(guild.text_channels, name=name)
            return found.mention if found else f"#{name}"
        embed = discord.Embed(
            title=f"{emoji(guild, 'ryanair_yellow')} Welcome aboard, {member.display_name}!",
            description=(f"Welcome to **Ryanair Virtual** {member.mention}!\n\n"
                         f"{emoji(guild, 'tick')} Get started in {ref('verify-help')} and complete verification.\n"
                         f"{emoji(guild, 'document')} Read {ref('rules')} before taking part.\n"
                         f"{emoji(guild, 'passenger')} Find upcoming flights in {ref('departures')}.\n\n"
                         f"Need assistance? Visit {ref('ryanair-help')}."),
            color=app.RYANAIR_BLUE, timestamp=app.now())
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.set_footer(text=f"Ryanair Virtual • Member {guild.member_count}")
        banner = config.get("banner_url") or BANNER_PRESETS["general"]
        if banner:
            embed.set_image(url=banner)
        try:
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            print("WELCOME CHAT WARNING: could not send welcome embed.", flush=True)
    app.bot.event(on_member_join)

    print("TICKET QUEUE READY: manual /connect only; server emojis and welcome integration loaded.", flush=True)

def _remove_malta_marker(name):
    cleaned = _support_re.sub(r"<a?:(?:Malta_Airport_Logo|Malta_air_logo):\d+>\s*", "", name, flags=_support_re.I).replace("🇲🇹", "")
    return cleaned.strip() if cleaned != name else name

async def remove_malta_role_markers(guild):
    # No deletion and no generic role changes. Remove only identifiable Malta
    # role-name markers or the Maltese flag role icon. Keep all server emojis.
    if not guild.me or not guild.me.guild_permissions.manage_roles:
        print("MALTA ROLE CHECK: no Manage Roles permission; unchanged.", flush=True)
        return
    changed, skipped = 0, 0
    for role in guild.roles:
        if role.is_default() or role.managed:
            continue
        name = _remove_malta_marker(role.name)
        is_flag = getattr(role, "unicode_emoji", None) == "🇲🇹"
        if name == role.name and not is_flag:
            continue
        if not name or role >= guild.me.top_role or (name != role.name and any(other.id != role.id and other.name == name for other in guild.roles)):
            skipped += 1
            continue
        kwargs = {"reason": "Remove Malta emoji marker, retaining role and permissions"}
        if name != role.name:
            kwargs["name"] = name
        if is_flag:
            kwargs["display_icon"] = None
        try:
            await role.edit(**kwargs)
            changed += 1
        except (discord.Forbidden, discord.HTTPException, TypeError):
            skipped += 1
    print(f"MALTA ROLE CHECK: {changed} identifiable role marker(s) removed, {skipped} skipped; server emojis retained.", flush=True)

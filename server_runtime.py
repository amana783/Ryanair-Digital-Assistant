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
    "departures", "community-events", "support", "support-faq", "reaction-roles",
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
    setup_advanced_ticket_ops(app)
    setup_website_onboarding(app)
    setup_community_panels(app)
    setup_simple_flights(app)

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
    # Resolve common follow-ups without immediately repeating generic advice.
    previous_topic = next((t for v in reversed(users[:-1]) if (t := _support_topic(v))), None)
    topic = _support_topic(question) or previous_topic
    if topic == "verification" and _support_re.search(r"\b(role|roles|access|verified|linked|channels|nothing happened)\b", normalized):
        return ("If Bloxlink says you are verified but the channels are still locked, check that the Roblox account you linked is the correct one. "
                "Refresh Discord, then try the verification command in #verify once more. If your role still does not update, tell support which step succeeded; staff can check the role assignment." + (" [NEEDS_STAFF]" if ticket and len(users) >= 3 else ""))
    if topic == "technical" and _support_re.search(r"\b(mobile|phone|tablet|pc|desktop|computer|error code|loading)\b", normalized):
        return ("Thanks for the extra detail. Check whether the problem happens in other Roblox experiences or only at our airport. "
                "If only our airport is affected, record the exact error or where loading stops and the approximate time. "
                "Try one clean rejoin; avoid repeatedly reinstalling or sharing any private account details. Which of those cases applies?" + (" [NEEDS_STAFF]" if ticket and len(users) >= 4 else ""))
    if _support_re.search(r"\b(website|operations hub|staff hub)\b", normalized):
        return ("Our [Operations Hub](https://ryanair-virtual-ops-hub.umberbow16.chatgpt.site) contains staff flight operations. "
                "For new staff access, open a Staff Hub ticket and request a review by Executive Access. Existing staff can privately check their recorded username with /websiteaccess. Never send your password in Discord.")
    if topic == "flights" and previous_topic == "flights" and _support_re.search(r"\b(join|where|link|airport|time|late)\b", normalized):
        return "Open #departures or Discord Events, select the specific flight and use its published joining instructions. If the departure has already boarded or closed, wait for the next published event; the assistant cannot reopen boarding."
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
            await _ping_available_support(app, channel)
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
                    app.welcome_config[str(guild.id)] = {"channel_id": chat.id, "banner_url": BANNER_PRESETS["ryanair"]}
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
        banner = (BANNER_PRESETS["ryanair"] if channel.name == "chat"
                  else config.get("banner_url") or BANNER_PRESETS["ryanair"])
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

# Ticket acknowledgements, progressive troubleshooting, and Operations Hub.
import time as _support_time

OPS_HUB = "https://ryanair-virtual-ops-hub.umberbow16.chatgpt.site"
_RETIRED_FLIGHT_COMMANDS = {"assign", "reassign", "assigned", "report", "shortcut"}

def _explicit_handoff(text):
    q = " ".join(_support_words(text))
    return bool(_support_re.search(
        r"\b(human|real person|human agent|escalate|(?:speak|talk|connect|transfer) (?:me )?(?:to|with) (?:a |the |your )?(?:staff|agent|person|manager)|(?:need|want|request) (?:a |an )?(?:staff member|support agent|manager)|staff assistance|human assistance)\b", q))

def _urgent_review(text):
    q = " ".join(_support_words(text))
    return bool(_support_re.search(r"\b(appeal|banned|harassment|bullying|threatened|account hacked|account compromised|stolen account|scammed|blackmail)\b", q))

def _negative_status(text):
    q = " ".join(_support_words(text))
    return _explicit_handoff(text) or _urgent_review(text) or bool(_support_re.search(
        r"\b(not working|still broken|failed|didn t work|doesn t work|not fixed|not resolved|unable to|error|crash(?:ed|es|ing)?|denied|declined|no luck)\b", q))

_FOLLOWUP_GUIDE = {
    "verification": (
        "Let's narrow it down. Open #verify and check whether Bloxlink confirms that your Roblox account is linked. If you already linked it, run the server's verification command again. What response does the verification bot show?",
        "If the link succeeds but Discord channels stay hidden, close and reopen Discord, then check whether the verified/member role appeared. If it hasn't, support needs to inspect your role assignment.",
        "If verification still fails, please tell the agent which step failed and the exact non-sensitive error message. Never send a password or private code."
    ),
    "technical": (
        "Let's try a different diagnostic. Check whether this happens in every Roblox experience or only this airport. If only this airport is affected, rejoin using the current departure post. Does the problem happen before or after the game loads?",
        "If the game loads but freezes or disconnects, close other applications, check the connection, and try once more. If you get an error code, share the code and your device type, not your account information.",
        "If the same error keeps happening, the development/support team should check the airport or session rather than having you retry repeatedly."
    ),
    "flights": (
        "Check the latest #departures post against Discord's Events tab. Make sure the date and UK departure time match the flight you want. Are you missing the announcement, the game link, or the boarding instructions?",
        "If the announcement exists but the join link fails, confirm the event is still active and the airport has opened. If the event has not started yet, wait for the published boarding update rather than guessing.",
        "If the link or gate is still unavailable for an active flight, the flight operations or support team needs to confirm the correct details."
    ),
    "boarding": (
        "If you're in the airport already, check the current departure announcement for the gate and check-in instructions. Are you stuck at check-in, security, or the gate?",
        "Follow the virtual airport team's directions. If the gate is missing or check-in doesn't work, note your flight number and what the virtual airport screen says.",
        "A staff member at the virtual airport will need to verify the live boarding situation."
    ),
    "recruitment": (
        "Check #careers for the current advertised role and application instructions. If you applied already, have you received an acknowledgement or are you unable to open the form?",
        "If your application was submitted successfully, avoid submitting duplicates. If the form could not submit, note which part failed and give recruitment the role name.",
        "Recruitment staff must check individual application status and eligibility; the assistant cannot make hiring decisions."
    ),
    "roles": (
        "Let's check whether the channel is intentionally rank-locked or whether a role is missing. Tell me the channel name and the role you expect to have.",
        "If you received a role recently, refresh Discord and check your server profile. If your rank is correct but access remains missing, the relevant department needs to inspect its channel permissions.",
        "Only authorised staff can correct role assignments or channel permissions. I'll request a review rather than suggesting a bypass."
    ),
    "support": (
        "You've already reached support. Please tell me the main issue in one sentence and what you have tried so far; you don't need to repeat any private account details.",
        "Is there an error, a missing role, a flight issue, an application question, or something else? I can work through the relevant steps with you.",
        "If these questions haven't identified the issue, a support agent can read the ticket and work through it with you."
    ),
    "points": (
        "Which virtual event or activity is missing from your points record? Include the event name and approximate date, but avoid posting private information.",
        "Check whether the event was one that awards points and whether the points update has been announced. If the record still looks wrong, staff can inspect it.",
        "The relevant staff team needs to review the points record; I can't award or change points myself."
    ),
    "rules": (
        "Which specific situation do you want to check? The server's rules in #rules are the source of truth; I won't invent a rule.",
        "If the written rules don't address your specific situation, describe it without sharing private details. I can help identify which team should review it.",
        "A moderator should clarify the exact policy rather than relying on a guessed answer."
    ),
}

def _guided_answer(app, messages, system):
    ticket = system == app.TICKET_AI_SYSTEM
    users = [str(m.get("content", ""))[:3000].strip() for m in messages[-40:] if m.get("role") == "user"]
    users = [x for x in users if not x.startswith(("A customer named ", "Please introduce ", "Please re-introduce"))]
    if not users:
        return None
    q = users[-1]
    norm = " ".join(_support_words(q))
    if norm.startswith(("briefly summarise", "a customer has been waiting")):
        return None
    if _explicit_handoff(q) or _urgent_review(q):
        if ticket:
            return "I understand. This needs a human support agent. I'll leave the ticket open and alert available authorised support staff so they can review the conversation. [NEEDS_STAFF]"
        return "This needs a human support agent. Use the support panel to open a ticket and provide the relevant non-sensitive details."
    if _support_re.search(r"\b(password|token|api key|secret|credit card|verification code|refund|passport|compensation)\b", norm):
        return None
    if _support_re.search(r"\b(flight assignment|assign (?:a |the )?(?:flight|staff|crew)|reassign|assigned flight|staff roster|crew roster|flight roster|assignments|ops hub|operations hub)\b", norm):
        return f"Staff flight assignments and rosters are now managed in the Ryanair Virtual Operations Hub:\n{OPS_HUB}\n\nFor published passenger flights, continue using #departures and Discord Events."
    if norm in {"thanks", "thank you", "thankyou", "cheers", "okay thanks", "ok thanks", "it worked", "fixed", "sorted", "yes it worked", "all good", "resolved"}:
        return "Great, I'm glad that's sorted. If anything else comes up, let me know. Your ticket stays open until support closes it."
    if _support_re.search(r"\b(next flight|flight schedule|upcoming flights|next departure)\b", norm):
        return None
    if len(users) < 2:
        return None
    topic = _support_topic(q)
    prior_topics = [_support_topic(p) for p in users[:-1]]
    previous = next((t for t in reversed(prior_topics) if t in _FOLLOWUP_GUIDE), None)
    continuation = _negative_status(q) or bool(_support_re.search(
        r"\b(still|already|i tried|tried|did that|same|yes|no|where|how|what about|that|it|doesn t|didn t|isn t)\b", norm))
    if previous and continuation and (topic in {None, previous, "technical", "support", "roles"}):
        topic = previous
    if not topic and previous and len(norm.split()) <= 8:
        topic = previous
    if not topic or topic not in _FOLLOWUP_GUIDE:
        # Don't hand off purely because an unrelated third message arrived.
        unknown = sum(1 for x in users[-3:] if _support_topic(x) is None)
        if ticket and unknown >= 3:
            return "I want to get this right. I still can't identify the issue from the information available, so I'll request a human review. Your ticket stays open. [NEEDS_STAFF]"
        return None
    if topic != previous:
        return None
    # Count only contiguous same-topic/ambiguous turns, not the whole ticket.
    attempts = 0
    for value in reversed(users[:-1]):
        old = _support_topic(value)
        if old not in {None, topic, "support", "technical", "roles"}:
            break
        if value.strip():
            attempts += 1
    endings = _FOLLOWUP_GUIDE[topic]
    if attempts >= 3 and ticket:
        return endings[-1] + " I'll keep the ticket open and request human assistance. [NEEDS_STAFF]"
    return endings[min(max(attempts - 1, 0), 1)]

async def _ping_available_support(app, channel):
    # One notification per escalation window, even if multiple messages arrive.
    if not app.is_ticket_channel(channel.id) or app.connected_staff.get(channel.id):
        return
    now = _support_time.monotonic()
    times = getattr(app, "_support_alert_times", {})
    app._support_alert_times = times
    if channel.id in times and now - times[channel.id] < 600:
        return
    # Prune expired entries so the map doesn't grow over the bot's lifetime.
    for cid, stamp in list(times.items()):
        if now - stamp >= 600:
            times.pop(cid, None)
    times[channel.id] = now
    guild = channel.guild
    busy = set(app.connected_staff.values())
    eligible = []
    for member in guild.members:
        if member.bot or member.id in busy or member.status not in (discord.Status.online, discord.Status.idle):
            continue
        if member.id == app.get_user_id_from_channel(channel.id):
            continue
        if not app.is_support_staff(member):
            continue
        perms = channel.permissions_for(member)
        if perms.view_channel and perms.send_messages:
            eligible.append(member)
    tick = app.server_emoji_text(guild, "document")
    if not eligible:
        try:
            await channel.send(f"{tick} Human review requested. No eligible online or idle support agents are currently available; this ticket remains in the queue.", allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            pass
        return
    for i in range(0, len(eligible), 45):
        if app.connected_staff.get(channel.id) or not app.is_ticket_channel(channel.id):
            break
        batch = eligible[i:i+45]
        mentions = " ".join(member.mention for member in batch)
        try:
            await channel.send(
                f"{tick} **Human assistance requested**\n{mentions}\nAn available support agent can claim this ticket with /connect.",
                allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=batch, replied_user=False))
        except (discord.Forbidden, discord.HTTPException):
            print("TICKET SUPPORT ALERT WARNING: unable to notify eligible staff.", flush=True)
            break

def setup_advanced_ticket_ops(app):
    if getattr(app, "_advanced_ticket_ops_loaded", False):
        return
    app._advanced_ticket_ops_loaded = True
    old_answer = app.call_groq
    async def advanced_answer(messages, system=app.AI_SYSTEM_STAFF, max_tokens=1024):
        if "preliminary quality score" not in system:
            result = _guided_answer(app, messages, system)
            if result is not None:
                return result[:1800]
        return await old_answer(messages, system=system, max_tokens=max_tokens)
    app.call_groq = advanced_answer

    # Preserve reactions elsewhere, but avoid duplicate/conflicting ticket ticks.
    listeners = list(getattr(app.bot, "extra_events", {}).get("on_message", ()))
    for listener in listeners:
        if getattr(listener, "__name__", "") == "support_reactions":
            app.bot.remove_listener(listener, "on_message")
            async def non_ticket_reactions(message, original=listener):
                if message.guild and app.is_ticket_channel(message.channel.id):
                    return
                await original(message)
            app.bot.add_listener(non_ticket_reactions, "on_message")

    async def react_ticket_message(message):
        guild = app.bot.get_guild(app.GUILD_ID)
        if not guild:
            return
        channel = None
        content = message.content or ""
        customer = False
        if message.guild and message.guild.id == app.GUILD_ID and app.is_ticket_channel(message.channel.id):
            channel = message.channel
            if message.author.bot:
                # A customer DM is mirrored in the staff ticket: acknowledge
                # the mirror too, but never react to arbitrary bot messages.
                if message.author.id != app.bot.user.id or not message.embeds:
                    return
                emb = message.embeds[0]
                if emb.footer.text != "Ticket Opener Message":
                    return
                content = emb.description or ""
                customer = True
            else:
                customer = message.author.id == app.get_user_id_from_channel(channel.id)
        elif not message.guild and not message.author.bot and isinstance(message.channel, discord.DMChannel):
            channel = guild.get_channel(app.tickets.get(message.author.id, 0))
            customer = bool(channel)
        if not channel:
            return
        # Green = received; red = unresolved/needs attention, not a warning or ban.
        key = "cross" if _negative_status(content) else "tick"
        try:
            await message.add_reaction(app.server_emoji(guild, key))
        except (discord.Forbidden, discord.HTTPException, TypeError):
            try:
                await message.add_reaction("❌" if key == "cross" else "✅")
            except (discord.Forbidden, discord.HTTPException, TypeError):
                pass
        if customer and not app.connected_staff.get(channel.id) and (_explicit_handoff(content) or _urgent_review(content)):
            # A manual human request works even if automated support is off.
            if not app.ticket_ai_active.get(channel.id, False) or not app.ai_ticket_enabled:
                await _ping_available_support(app, channel)
    app.bot.add_listener(react_ticket_message, "on_message")

    guild_obj = discord.Object(id=app.GUILD_ID)
    for name in _RETIRED_FLIGHT_COMMANDS:
        app.tree.remove_command(name, guild=guild_obj)
        app.tree.remove_command(name)
    # Historical assignment data stays intact. Prevent old invitation buttons
    # from creating new assignments, and route staff to the website.
    async def retired_assignment(*args, **kwargs):
        return None, f"Flight assignments have moved to the Operations Hub: {OPS_HUB}"
    app.make_assignment = retired_assignment
    async def retired_reminder(*args, **kwargs):
        return
    app.assignment_reminder_monitor = retired_reminder
    async def create_flight_with_hub(*args, **kwargs):
        return await _create_flight_with_hub(app, *args, **kwargs)
    app.create_flight_impl = create_flight_with_hub

    import bot_quality
    original_command_line = bot_quality._command_line
    def updated_command_line(*names):
        is_flight = any(name in _RETIRED_FLIGHT_COMMANDS or name == "shortcut assign" for name in names)
        filtered = [name for name in names if name not in _RETIRED_FLIGHT_COMMANDS and name != "shortcut assign"]
        line = original_command_line(*filtered)
        return line + (f"\nStaff flight assignments: [Operations Hub]({OPS_HUB})" if is_flight else "")
    bot_quality._command_line = updated_command_line

    old_sync = app.sync_ryanair_slash_commands
    async def sync_without_assignments():
        for name in _RETIRED_FLIGHT_COMMANDS:
            app.tree.remove_command(name, guild=guild_obj)
            app.tree.remove_command(name)
        # Remove any previously registered global copies as well.
        for cmd in await app.tree.fetch_commands():
            if cmd.name in _RETIRED_FLIGHT_COMMANDS:
                try:
                    await cmd.delete()
                except discord.NotFound:
                    pass
        synced = await old_sync()
        remote = await app.tree.fetch_commands(guild=guild_obj)
        remain = _RETIRED_FLIGHT_COMMANDS & {command.name for command in remote}
        print("OPS HUB COMMAND CHECK: " + ("remaining " + ", ".join(sorted(remain)) if remain else "all five legacy assignment commands removed; passenger flight commands retained."), flush=True)
        return synced
    app.sync_ryanair_slash_commands = sync_without_assignments
    print("ADVANCED TICKET READY: custom status reactions, progressive troubleshooting, authorised staff alerts, website flight assignments.", flush=True)

# Staff onboarding. Store only the non-secret account username, never a password.
import os as _ops_os

def setup_website_onboarding(app):
    if getattr(app, "_website_onboarding_loaded", False):
        return
    app._website_onboarding_loaded = True
    guild_obj = discord.Object(id=app.GUILD_ID)
    path = "website-access.json"
    guard = asyncio.Lock()

    def load_records():
        try:
            with open(path, "r", encoding="utf-8") as file:
                data = json.load(file)
            return data if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}

    def save_records(data):
        tmp = path + ".tmp"
        fd = _ops_os.open(tmp, _ops_os.O_WRONLY | _ops_os.O_CREAT | _ops_os.O_TRUNC, 0o600)
        with _ops_os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False)
        _ops_os.replace(tmp, path)

    async def notify_new_staff(before, after):
        if after.bot or after.guild.id != app.GUILD_ID:
            return
        if app.is_staff(before) or not app.is_staff(after):
            return
        embed = discord.Embed(
            title=f"{app.server_emoji_text(after.guild, 'ryanair_yellow')} Welcome to the Ryanair staff team",
            description=("Your staff role is now active.\n\n"
                         "**Website access:** Open a **Staff Hub** support ticket and explain that you need access to the Operations Hub. Executive Access can review your request and record your website username.\n\n"
                         f"[Open the Operations Hub]({OPS_HUB})\n"
                         "Set or reset your own password through the website's secure account process. Never send a password in a ticket or Discord DM."),
            color=app.RYANAIR_BLUE)
        embed.set_footer(text="Ryanair Virtual • Staff onboarding")
        try:
            await after.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            print("WEBSITE ONBOARDING: new staff member could not receive DM.", flush=True)
    app.bot.add_listener(notify_new_staff, "on_member_update")

    original_open_ticket = app.open_ticket
    async def open_ticket_with_access(user, category_name, opened_by_staff=None, reason=None):
        had_ticket = user.id in app.tickets
        result = await original_open_ticket(user, category_name, opened_by_staff, reason)
        if had_ticket or category_name != "Staff Hub" or user.id not in app.tickets:
            return result
        if not _support_re.search(r"\b(website|login|log in|ops hub|operations hub|account access)\b", str(reason or ""), _support_re.I):
            return result
        guild = app.bot.get_guild(app.GUILD_ID)
        channel = guild.get_channel(app.tickets[user.id]) if guild else None
        if not channel:
            return result
        executive = discord.utils.get(guild.roles, name="Executive Access")
        if executive and channel.permissions_for(executive).view_channel:
            try:
                await channel.send(
                    f"{executive.mention} **Operations Hub access request.** An executive can verify the staff member's website account and record its username with /websitelogin. Never request passwords in Discord.",
                    allowed_mentions=discord.AllowedMentions(roles=[executive], users=False, everyone=False, replied_user=False))
            except (discord.Forbidden, discord.HTTPException):
                pass
        return result
    app.open_ticket = open_ticket_with_access

    @app_commands.command(name="websitelogin", description="Record a staff member's Operations Hub username (Executive Access; ticket only)")
    @app_commands.describe(username="Website username only, NEVER a password or recovery code")
    async def website_login(interaction: discord.Interaction, username: str):
        guild = interaction.guild
        channel = interaction.channel
        if not guild or guild.id != app.GUILD_ID or not channel:
            await interaction.response.send_message("Use this in a private staff support ticket.", ephemeral=True)
            return
        if interaction.user.id != guild.owner_id and not any(role.name == "Executive Access" for role in interaction.user.roles):
            await interaction.response.send_message("Executive Access role required.", ephemeral=True)
            return
        if not app.is_ticket_channel(channel.id) or not (getattr(channel, "topic", "") or "").endswith("| Staff Hub"):
            await interaction.response.send_message("Use this inside the staff member's Staff Hub ticket.", ephemeral=True)
            return
        uid = app.get_user_id_from_channel(channel.id)
        member = guild.get_member(uid) if uid else None
        if not member or not app.is_staff(member):
            await interaction.response.send_message("This ticket must belong to a current staff member.", ephemeral=True)
            return
        username = username.strip()
        if not _support_re.fullmatch(r"[A-Za-z0-9_.-]{2,40}", username):
            await interaction.response.send_message("Enter only the website username (2–40 letters, numbers, dots, underscores or hyphens). Never enter a password.", ephemeral=True)
            return
        try:
            async with guard:
                records = load_records()
                records[str(member.id)] = {"username": username, "recorded_at": app.now().isoformat()}
                save_records(records)
        except (OSError, ValueError, TypeError):
            await interaction.response.send_message("I could not save the website username. No password or credential was stored.", ephemeral=True)
            return
        await interaction.response.send_message(f"Website username recorded for this ticket opener. They can view it privately with /websiteaccess. This does not create or verify an account on the website.", ephemeral=True)
        try:
            await member.send(
                f"**Operations Hub username recorded**\nYour username is `{username}`.\n{OPS_HUB}\nSet or recover your password privately on the website. You can check your recorded username again with /websiteaccess.",
                allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            pass
    app.tree.add_command(website_login, guild=guild_obj, override=True)

    async def access_response(interaction):
        if not interaction.guild or interaction.guild.id != app.GUILD_ID or not app.is_staff(interaction.user):
            await interaction.response.send_message("This is for current Ryanair staff members.", ephemeral=True)
            return
        try:
            record = load_records().get(str(interaction.user.id))
        except (OSError, ValueError, TypeError):
            record = None
        if not isinstance(record, dict):
            record = None
        if record:
            name = record.get("username", "")
            if not isinstance(name, str) or not _support_re.fullmatch(r"[A-Za-z0-9_.-]{2,40}", name):
                record = None
        if record:
            description = f"**Your recorded username:** `{name}`\n\n[Open Operations Hub]({OPS_HUB})\nSet or recover your password privately through the website. The bot does not store passwords or verify your actual website login."
        else:
            description = f"No website username is recorded for you yet. Open a Staff Hub ticket and request Operations Hub access from Executive Access.\n\n[Open Operations Hub]({OPS_HUB})"
        await interaction.response.send_message(embed=discord.Embed(title="Your private website access", description=description, color=app.RYANAIR_BLUE), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="websiteaccess", description="Privately view your recorded Operations Hub username")
    async def website_access(interaction: discord.Interaction):
        await access_response(interaction)
    @app_commands.command(name="websiteacess", description="View your Operations Hub username (alias)")
    async def website_access_alias(interaction: discord.Interaction):
        await access_response(interaction)
    app.tree.add_command(website_access, guild=guild_obj, override=True)
    app.tree.add_command(website_access_alias, guild=guild_obj, override=True)
    print("WEBSITE STAFF ONBOARDING READY: private username records, executive ticket access, no password storage.", flush=True)


# Preserve the shared flight creation behaviour, updating only the assignment destination.
async def _create_flight_with_hub(app,

    interaction: discord.Interaction,
    audience: str,
    flight_num: str,
    origin: str,
    destination: str,
    airline: str,
    departure_time: str,
    report_time: str,
    sign_out_time: str,
    gate: str,
    airport_link: str,
    image_url: str,
    attendance_emoji: str = "✈️",
):
    await interaction.response.defer(ephemeral=True)
    if not app.is_senior(interaction.user):
        await interaction.followup.send("Director+ only.", ephemeral=True)
        return
    if audience not in {"pax", "staff"}:
        await interaction.followup.send("Please choose either PAX or STAFF.", ephemeral=True)
        return
    if not image_url.startswith(("http://", "https://")):
        await interaction.followup.send("A valid `http://` or `https://` banner image URL is required.", ephemeral=True)
        return
    if not airport_link.startswith(("http://", "https://")):
        await interaction.followup.send("A valid Roblox airport/server link is required.", ephemeral=True)
        return

    departure_dt = app.parse_future_uk_time(departure_time)
    report_dt = app.parse_future_uk_time(report_time)
    if not departure_dt:
        await interaction.followup.send("I could not understand the departure time. Try `7:30 PM` or `19:30`.", ephemeral=True)
        return

    flight_id = str(app.uuid.uuid4())[:8].upper()
    route = f"{origin} → {destination}"
    flight = {
        "flight_num": flight_num,
        "origin": origin,
        "destination_name": destination,
        "destination": route,
        "airline": airline,
        "audience": audience,
        "departure_time": departure_time,
        "departure_time_utc": departure_dt.isoformat(),
        "report_time": report_time,
        "report_time_utc": report_dt.isoformat() if report_dt else None,
        "sign_out_time": sign_out_time,
        "gate": gate,
        "airport_link": airport_link,
        "image_url": image_url,
        "attendance_emoji": attendance_emoji.strip() or "✈️",
        "status": "scheduled",
        "by": interaction.user.display_name,
        "time": app.now().isoformat(),
        "date": departure_dt.astimezone(app.UK_TZ).strftime("%Y-%m-%d"),
    }

    guild = interaction.guild
    warnings_list = []
    departures = None

    # PAX flights are public: create a Discord event and departures announcement.
    if audience == "pax":
        image_bytes = await app.download_image_bytes(image_url)
        try:
            event = await guild.create_scheduled_event(
                name=f"{flight_num} | {route}"[:100],
                description=(
                    f"Ryanair passenger flight {flight_num}\n"
                    f"Route: {route}\n"
                    f"Gate: {gate}\n"
                    f"Open the airport: {airport_link}"
                )[:1000],
                start_time=departure_dt,
                end_time=departure_dt + app.datetime.timedelta(minutes=app.FLIGHT_EVENT_DURATION_MINUTES),
                entity_type=discord.EntityType.external,
                privacy_level=discord.PrivacyLevel.guild_only,
                location=f"Ryanair | {route}"[:100],
                image=image_bytes,
                reason=f"PAX flight created by {interaction.user}",
            )
            flight["scheduled_event_id"] = str(event.id)
            flight["scheduled_event_url"] = event.url
        except (discord.Forbidden, discord.HTTPException, TypeError, ValueError) as ex:
            warnings_list.append(f"Discord event could not be created: {ex}")

    app.active_flights[flight_id] = flight
    app.flight_responses[flight_id] = {}
    app.save_data()

    if audience == "pax":
        departures = app.get_departures_channel(guild)
        if departures:
            try:
                message = await departures.send(
                    embed=app.build_departures_embed(flight_id, flight),
                    view=app.FlightLinkView(airport_link, flight.get("scheduled_event_url")),
                )
                try:
                    await message.add_reaction(flight["attendance_emoji"])
                except (discord.HTTPException, discord.NotFound):
                    flight["attendance_emoji"] = "✈️"
                    try:
                        await message.add_reaction("✈️")
                    except discord.HTTPException:
                        pass
                    warnings_list.append("The supplied reaction emoji was invalid, so ✈️ was used.")
                flight["departures_channel_id"] = str(departures.id)
                flight["departures_message_id"] = str(message.id)
                app.active_flights[flight_id] = flight
                app.save_data()
            except (discord.Forbidden, discord.HTTPException) as ex:
                warnings_list.append(f"Departures announcement failed: {ex}")
        else:
            warnings_list.append("The departures channel could not be found. Set DEPARTURES_CHANNEL_ID in Railway.")

    # Send the owner a management copy containing the Flight ID.
    if guild.owner:
        try:
            audience_label = "PAX — Passenger Flight" if audience == "pax" else "STAFF — Staff-Only Flight"
            reaction_line = (
                f"**Reaction:** {flight['attendance_emoji']}"
                if audience == "pax"
                else "**Public event:** No"
            )
            owner_embed = discord.Embed(
                title=f"Flight Created — {flight_num}",
                description=(
                    f"**Flight ID:** `{flight_id}`\n"
                    f"**Audience:** {audience_label}\n"
                    f"**Route:** {route}\n"
                    f"**Departure:** {departure_time} UK\n"
                    f"**Gate:** {gate}\n"
                    f"{reaction_line}\n\n"
                    f"Staff assignments: {OPS_HUB}\n"
                    "Use `/flightupdate` for check-in, server, boarding, delay, cancellation and landing updates."
                ),
                color=RYANAIR_BLUE,
                timestamp=app.now(),
            )
            owner_embed.set_image(url=image_url)
            await guild.owner.send(embed=owner_embed)
        except (discord.Forbidden, discord.HTTPException):
            pass

    if audience == "pax":
        response = f"PAX flight **{flight_num}** created. Flight ID: `{flight_id}`."
        if departures:
            response += f" Event created and posted in {departures.mention}."
    else:
        response = (
            f"STAFF flight **{flight_num}** created. Flight ID: `{flight_id}`.\n"
            f"No public Discord event or departures post was created. Staff assignments: {OPS_HUB}"
        )

    if warnings_list:
        response += "\n\nWarnings:\n" + "\n".join(f"• {warning}" for warning in warnings_list)
    await interaction.followup.send(response, ephemeral=True)

# Operations Hub panel, reliable DM support intake, and low-activity updates.
from datetime import timedelta as _community_timedelta

def setup_community_panels(app):
    if getattr(app, "_community_panels_loaded", False):
        return
    app._community_panels_loaded = True
    import channel_announcements as announcements_module

    def em(guild, name):
        return app.server_emoji_text(guild, name)

    class WebsitePanel(discord.ui.View):
        def __init__(self):
            super().__init__(timeout=None)
            self.add_item(discord.ui.Button(label="Open Operations Hub", style=discord.ButtonStyle.link, url=OPS_HUB))

    panel_guard = asyncio.Lock()

    async def publish_website(guild, channels=None):
        channel = channels.get("website") if channels is not None else discord.utils.get(guild.text_channels, name="website")
        if not isinstance(channel, discord.TextChannel):
            return False, "#website was not found"
        perms = channel.permissions_for(guild.me)
        if not perms.send_messages or not perms.embed_links:
            return False, "Cannot send embeds in #website"
        async with panel_guard:
            state = app.branding_config.setdefault(str(guild.id), {})
            entry = state.get("_website_panel_v2", {})
            message = None
            if isinstance(entry, dict) and entry.get("channel_id") == channel.id:
                try:
                    message = await channel.fetch_message(int(entry["message_id"]))
                    if message.author.id != app.bot.user.id:
                        message = None
                except (discord.NotFound, discord.Forbidden, discord.HTTPException, KeyError, ValueError, TypeError):
                    message = None
            if message is None and perms.read_message_history:
                # Adopt only the old bot-authored website placeholder/known
                # panel. Never delete or edit other members' messages.
                try:
                    async for candidate in channel.history(limit=30):
                        if candidate.author.id == app.bot.user.id and any(e.title in {
                            "Ryanair Virtual website", "Ryanair Virtual • Operations Hub"
                        } for e in candidate.embeds):
                            message = candidate
                            break
                except (discord.Forbidden, discord.HTTPException):
                    pass
            embed = discord.Embed(
                title="Ryanair Virtual • Operations Hub",
                description=(f"Welcome to our virtual airline's online operations hub.\n\n"
                             f"{em(guild, 'ryanair_yellow')} **[Visit the website]({OPS_HUB})**\n\n"
                             f"{em(guild, 'document')} **Staff access**\n"
                             "Flight assignments and staff rosters are managed through the Operations Hub. "
                             "Existing staff can use /websiteaccess to privately check their recorded username.\n\n"
                             f"{em(guild, 'tick')} **Getting started**\n"
                             "New staff should open a Staff Hub ticket and request website access from Executive Access. "
                             "Set or recover your password privately through the website; never post it in Discord.\n\n"
                             f"{em(guild, 'passenger')} **Need help?**\n"
                             "Send a direct message to the Digital Assistant and choose **Yes** to start a support request."),
                color=app.RYANAIR_BLUE)
            embed.set_image(url=BANNER_PRESETS["general"])
            embed.set_footer(text="Ryanair Virtual • Digital Operations")
            try:
                if message is not None:
                    await message.edit(embed=embed, view=WebsitePanel(), allowed_mentions=discord.AllowedMentions.none())
                else:
                    message = await channel.send(embed=embed, view=WebsitePanel(), allowed_mentions=discord.AllowedMentions.none())
            except (discord.Forbidden, discord.HTTPException) as exc:
                return False, f"#website update failed: {type(exc).__name__}"
            state["_website_panel_v2"] = {"channel_id": channel.id, "message_id": message.id}
            app.save_data()
            return True, f"#website Operations Hub panel updated (message {message.id})"

    previous_publish = announcements_module.publish_all
    publish_lock = asyncio.Lock()

    async def remove_duplicate_information(guild, channels=None):
        """Remove older identical bot-authored panel copies, not conversation."""
        state = app.branding_config.get(str(guild.id), {})
        tracked = state.get(announcements_module.STATE_KEY, {})
        removed = 0
        for name in ("rules", "verify-help", "travel-assistant", "ryanair-help", "website"):
            channel = (channels.get(name) if channels is not None else discord.utils.get(guild.text_channels, name=name))
            if not isinstance(channel, discord.TextChannel):
                continue
            ids = tracked.get(name, [])
            if name == "website":
                entry = state.get("_website_panel_v2", {})
                ids = [entry.get("message_id")] if entry.get("channel_id") == channel.id else []
            keep = {int(i) for i in ids if i and str(i).isdigit()}
            if not keep or not channel.permissions_for(guild.me).read_message_history:
                continue
            def signatures(msg):
                return {(e.title, " ".join((e.description or "").split()), tuple((f.name, f.value) for f in e.fields))
                        for e in msg.embeds if e.title and (e.description or e.fields)}
            try:
                live = set()
                for mid in keep:
                    message = await channel.fetch_message(mid)
                    if message.author.id == app.bot.user.id:
                        live.update(signatures(message))
                if not live:
                    continue
                async for message in channel.history(limit=200):
                    if message.id in keep or message.author.id != app.bot.user.id:
                        continue
                    sig = signatures(message)
                    # Only identical substantive messages belonging to this bot.
                    # No standalone banners, user posts, or ordinary announcements.
                    if sig and sig <= live:
                        try:
                            await message.delete()
                            removed += 1
                        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                            continue
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                continue
        print(f"INFORMATION PANEL DEDUP: {removed} identical bot copies removed", flush=True)

    async def publish_with_website(current_app, guild, *, channels=None):
        async with publish_lock:
            results = await previous_publish(current_app, guild, channels=channels)
            results.append(await publish_website(guild, channels))
            await remove_duplicate_information(guild, channels)
            return results
    announcements_module.publish_all = publish_with_website

    group = app.tree.get_command("channel", guild=discord.Object(id=app.GUILD_ID))
    if isinstance(group, app_commands.Group):
        @group.command(name="website", description="Refresh the Operations Hub panel in #website (owner only)")
        async def refresh_website(interaction: discord.Interaction):
            if not interaction.guild or interaction.guild.id != app.GUILD_ID or not app.is_server_owner(interaction.user):
                await interaction.response.send_message("Only the server owner can refresh the website panel.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True)
            ok, detail = await publish_website(interaction.guild)
            await interaction.followup.send(f"{em(interaction.guild, 'tick' if ok else 'cross')} {detail}", ephemeral=True)

    # Support prompts are bound to the person who started the conversation.
    # Pending requests expire so a forgotten prompt never blocks future DMs.
    pending_deadlines = {}
    def clear_pending(user, token):
        if app.pending_confirm.get(user.id) is token:
            app.pending_confirm.pop(user.id, None)
        if user.id not in app.pending_confirm:
            pending_deadlines.pop(user.id, None)

    def access_for(user):
        guild = app.bot.get_guild(app.GUILD_ID)
        member = guild.get_member(user.id) if guild else None
        return guild, bool(member and app.is_priority_member(member)), bool(member and app.is_staff(member))

    async def create_from_intake(interaction, user, category, token, reason=None):
        if user.id in app.tickets:
            clear_pending(user, token)
            await interaction.followup.send("You already have an open ticket. Continue chatting here.", ephemeral=True)
            return
        try:
            await app.open_ticket(user, category, reason=reason)
        except (discord.Forbidden, discord.HTTPException):
            clear_pending(user, token)
            await interaction.followup.send("I couldn't open a ticket right now. Please try again or contact the support team.", ephemeral=True)
            return
        clear_pending(user, token)
        if user.id not in app.tickets:
            await interaction.followup.send("The ticket could not be opened. Please check your server access or contact support.", ephemeral=True)

    class IntakeReason(discord.ui.Modal, title="Tell us how we can help"):
        reason = discord.ui.TextInput(label="What do you need help with?", style=discord.TextStyle.paragraph,
                                      placeholder="Describe your issue. Do not include passwords or codes.", max_length=500, min_length=5)
        def __init__(self, user, category, token):
            super().__init__(timeout=300)
            self.user, self.category, self.token = user, category, token
        async def on_timeout(self):
            clear_pending(self.user, self.token)
        async def on_submit(self, interaction):
            if interaction.user.id != self.user.id or app.pending_confirm.get(self.user.id) is not self.token:
                await interaction.response.send_message("This request has expired. Send a new DM to start again.", ephemeral=True)
                return
            value = str(self.reason).strip()
            await interaction.response.defer()
            await create_from_intake(interaction, self.user, self.category, self.token, value)

    class IntakeCategory(discord.ui.Select):
        def __init__(self, user, guild, priority, staff, token):
            categories = app.STANDARD_CATEGORIES + (app.PRIORITY_CATEGORIES if priority else []) + (app.STAFF_CATEGORIES if staff else [])
            marks = {"Server Help":"document", "General Assistance":"ryanair_yellow", "Bans & Blacklists":"cross",
                     "Career Enquiries":"document", "Flight Assistance":"737_800", "Priority Support":"tick",
                     "Partnership Enquiry":"passenger", "Staff Hub":"ryanair_white"}
            options = [discord.SelectOption(label=label, description=detail, emoji=app.server_emoji(guild, marks.get(label, "document"))) for label, detail in categories]
            super().__init__(placeholder="Choose a support department", options=options)
            self.user, self.token = user, token
        async def callback(self, interaction):
            if interaction.user.id != self.user.id or app.pending_confirm.get(self.user.id) is not self.token:
                await interaction.response.send_message("This support menu is not yours or has expired.", ephemeral=True)
                return
            if self.user.id in app.tickets:
                clear_pending(self.user, self.token)
                await interaction.response.send_message("You already have an open ticket.", ephemeral=True)
                return
            category = self.values[0]
            if category in app.REASON_REQUIRED:
                pending_deadlines[self.user.id] = _support_time.monotonic() + 300
                await interaction.response.send_modal(IntakeReason(self.user, category, self.token))
                return
            self.disabled = True
            await interaction.response.edit_message(view=self.view)
            self.view.stop()
            await create_from_intake(interaction, self.user, category, self.token)

    class IntakeCategoryView(discord.ui.View):
        def __init__(self, user, guild, priority, staff, token):
            super().__init__(timeout=300)
            self.user, self.token = user, token
            self.add_item(IntakeCategory(user, guild, priority, staff, token))
        async def on_timeout(self):
            clear_pending(self.user, self.token)

    class SupportConfirmView(discord.ui.View):
        def __init__(self, user):
            super().__init__(timeout=300)
            self.user, self.token = user, object()
            app.pending_confirm[user.id] = self.token
            pending_deadlines[user.id] = _support_time.monotonic() + 300
            guild = app.bot.get_guild(app.GUILD_ID)
            self.yes_btn.emoji = app.server_emoji(guild, "tick")
            self.no_btn.emoji = app.server_emoji(guild, "cross")
        async def on_timeout(self):
            clear_pending(self.user, self.token)
        @discord.ui.button(label="Yes, I need help", style=discord.ButtonStyle.success)
        async def yes_btn(self, interaction, button):
            if interaction.user.id != self.user.id or app.pending_confirm.get(self.user.id) is not self.token:
                await interaction.response.send_message("That request has expired. Send a new DM to start again.", ephemeral=True)
                return
            if self.user.id in app.tickets:
                clear_pending(self.user, self.token)
                await interaction.response.send_message("You already have a ticket open. Keep chatting here.", ephemeral=True)
                return
            guild, priority, staff = access_for(self.user)
            if not guild or not guild.get_member(self.user.id):
                clear_pending(self.user, self.token)
                await interaction.response.send_message("Join the Ryanair Virtual Discord server before requesting community support.", ephemeral=True)
                return
            for child in self.children:
                child.disabled = True
            await interaction.response.edit_message(view=self)
            self.stop()
            pending_deadlines[self.user.id] = _support_time.monotonic() + 300
            embed = discord.Embed(title=f"{em(guild, 'document')} Choose your support department",
                description="Select the category that best matches your question. A member of the relevant team will be able to assist.\n\nFor website access, staff should choose **Staff Hub** and request Operations Hub access.",
                color=app.RYANAIR_BLUE)
            embed.set_footer(text="Ryanair Virtual • Customer Support")
            try:
                await self.user.send(embed=embed, view=IntakeCategoryView(self.user, guild, priority, staff, self.token),
                                     allowed_mentions=discord.AllowedMentions.none())
            except (discord.Forbidden, discord.HTTPException):
                clear_pending(self.user, self.token)
        @discord.ui.button(label="No, thank you", style=discord.ButtonStyle.danger)
        async def no_btn(self, interaction, button):
            if interaction.user.id != self.user.id or app.pending_confirm.get(self.user.id) is not self.token:
                await interaction.response.send_message("This support request has expired.", ephemeral=True)
                return
            clear_pending(self.user, self.token)
            for child in self.children:
                child.disabled = True
            await interaction.response.edit_message(view=self)
            self.stop()
            await interaction.followup.send("No problem. If you need help another time, send a new DM.", ephemeral=True)

    app.ConfirmView = SupportConfirmView
    old_message = app.bot.on_message
    async def on_message(message):
        if message.author.bot or not isinstance(message.channel, discord.DMChannel):
            await old_message(message)
            return
        uid = message.author.id
        if uid in app.tickets or uid in app.ai_sessions:
            await old_message(message)
            return
        if (message.content or "").startswith("!"):
            await app.bot.process_commands(message)
            return
        if uid in app.pending_confirm:
            if pending_deadlines.get(uid, 0) > _support_time.monotonic():
                return
            app.pending_confirm.pop(uid, None)
            pending_deadlines.pop(uid, None)
        guild = app.bot.get_guild(app.GUILD_ID)
        if not guild or not guild.get_member(uid):
            return
        embed = discord.Embed(title=f"{em(guild, 'ryanair_yellow')} Ryanair Digital Assistant",
            description="Hello! Welcome to Ryanair Virtual Customer Support.\n\n**Are you looking for assistance?**\nChoose yes to start a support request, or no if you don't need help right now.",
            color=app.RYANAIR_BLUE)
        embed.set_image(url=BANNER_PRESETS["help"])
        embed.set_footer(text="Ryanair Virtual • Customer Support")
        view = SupportConfirmView(message.author)
        try:
            await message.channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            clear_pending(message.author, view.token)
    app.bot.event(on_message)

    # Public engagement only: never read ticket logs, staff chats or DMs.
    FOUR_DAYS = 4 * 86400
    SEVEN_DAYS = 7 * 86400
    quotes = (
        "Every great journey begins with the courage to take the first step.",
        "A strong team makes even the longest route feel achievable.",
        "Progress is built one small, reliable improvement at a time.",
        "Good preparation makes the journey smoother for everyone.",
        "Great communities grow when people make room for one another.",
        "An unexpected delay is a chance to learn and prepare for the next departure.",
        "The little things we do well become the big things people remember.",
        "A welcoming team turns a flight into a shared experience.",
        "Stay curious, stay kind, and keep improving.",
        "Success starts with showing up and supporting the people around you.",
        "Good communication is the first step toward a smooth operation.",
        "Enjoy the journey, not just the destination.",
    )

    async def community_updates():
        await app.bot.wait_until_ready()
        while not app.bot.is_closed():
            try:
                guild = app.bot.get_guild(app.GUILD_ID)
                if guild:
                    state = app.branding_config.setdefault(str(guild.id), {}).setdefault("_community_engagement_v1", {})
                    now = int(_support_time.time())
                    if "next_activity" not in state or "next_quote" not in state:
                        state.setdefault("next_activity", now + FOUR_DAYS)
                        state.setdefault("next_quote", now + FOUR_DAYS)
                        app.save_data()
                    channel = discord.utils.get(guild.text_channels, name="announcements")
                    chat = discord.utils.get(guild.text_channels, name="chat")
                    due_activity = now >= int(state.get("next_activity", now + FOUR_DAYS))
                    due_quote = now >= int(state.get("next_quote", now + FOUR_DAYS))
                    if channel and channel.permissions_for(guild.me).send_messages and channel.permissions_for(guild.me).embed_links:
                        low = False
                        if due_activity:
                            # Persist before sending so a restart cannot duplicate a mass mention.
                            state["next_activity"] = now + FOUR_DAYS
                            app.save_data()
                            if chat and chat.permissions_for(guild.me).read_message_history and chat.permissions_for(guild.me).view_channel:
                                count, authors = 0, set()
                                try:
                                    cutoff = app.now() - _community_timedelta(days=4)
                                    async for message in chat.history(limit=100, after=cutoff):
                                        if not message.author.bot:
                                            count += 1
                                            authors.add(message.author.id)
                                            if count >= 8 or len(authors) >= 3:
                                                break
                                    low = count < 8 and len(authors) < 3
                                except (discord.Forbidden, discord.HTTPException):
                                    low = False
                            else:
                                print("COMMUNITY ACTIVITY: #chat not readable; no ping.", flush=True)
                        if low or due_quote:
                            embed = discord.Embed(title=f"{em(guild, 'ryanair_yellow')} " + ("Community activity check" if low else "Quote of the week"),
                                color=app.RYANAIR_BLUE)
                            if low:
                                embed.description = ("It's been quiet in the community recently! Drop into #chat, share an aviation update, or tell us what Roblox flight or event you'd like to see next. Everyone is welcome to join in whenever they have time.")
                            if due_quote:
                                index = int(state.get("quote_index", 0)) % len(quotes)
                                embed.add_field(name="Quote of the week", value=quotes[index], inline=False)
                                state["quote_index"] = index + 1
                                state["next_quote"] = now + SEVEN_DAYS
                                app.save_data()
                            embed.set_footer(text="Ryanair Virtual • Community")
                            embed.set_image(url=BANNER_PRESETS["announcements"])
                            ping = low and channel.permissions_for(guild.me).mention_everyone
                            if ping:
                                await channel.send(content="@everyone", embed=embed, allowed_mentions=discord.AllowedMentions(everyone=True, users=False, roles=False, replied_user=False))
                            elif due_quote:
                                await _ping_notification_roles(app, channel, ["community"], embed)
                            else:
                                await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                            print(f"COMMUNITY UPDATE: low_activity={low}, everyone_ping={ping}, weekly_quote={due_quote}", flush=True)
            except (discord.Forbidden, discord.HTTPException, ValueError, TypeError, OSError) as exc:
                print(f"COMMUNITY UPDATE WARNING: {type(exc).__name__}", flush=True)
            await asyncio.sleep(3600)

    old_ready = app.bot.on_ready
    async def on_ready():
        await old_ready()
        guild = app.bot.get_guild(app.GUILD_ID)
        if guild:
            branding = app.branding_config.setdefault(str(guild.id), {})
            if not branding.get("_dedup_information_v1"):
                results = await publish_with_website(app, guild)
                if results and all(success for success, _ in results):
                    branding["_dedup_information_v1"] = True
                    app.save_data()
            ok, detail = await publish_website(guild)
            print(f"WEBSITE PANEL {'READY' if ok else 'SKIPPED'}: {detail}", flush=True)
        task = getattr(app, "_community_updates_task", None)
        if task is None or task.done():
            app._community_updates_task = asyncio.create_task(community_updates())
        print("COMMUNITY UPDATES READY: low-activity check every four days, weekly quote, no restart ping.", flush=True)
    app.bot.event(on_ready)

    print("COMMUNITY PANELS READY: Operations Hub, DM support yes/no and retryable category menus.", flush=True)

# Simplified public Roblox flight event workflow and opt-in notification roles.
import uuid as _flight_uuid

_FLIGHT_ALERT_ROLES = {
    "flight": "Flight Notifications",
    "boarding": "Boarding Notifications",
    "disruption": "Flight Disruption Notifications",
    "community": "Community Notifications",
}
_FLIGHT_STATUS_LABELS = {
    "scheduled":"Scheduled", "checkin_open":"Check-in open", "boarding":"Boarding",
    "final_call":"Final call", "boarded":"Flight boarded", "delayed":"Delayed",
    "departed":"Departed", "landed":"Landed", "cancelled":"Cancelled",
}
_FINISHED_EVENTS = {"boarded", "departed", "landed", "cancelled"}
_RETIRED_PUBLIC_FLIGHT_COMMANDS = {"paxflight", "flight", "flightupdate", "flightcancel", "flightended"}

def _flight_notification_keys(status):
    keys = ["flight"]
    if status in {"checkin_open", "boarding", "final_call", "boarded"}:
        keys.append("boarding")
    if status in {"delayed", "cancelled"}:
        keys.append("disruption")
    return keys

def _notification_state(app, guild):
    return app.branding_config.setdefault(str(guild.id), {}).setdefault("_flight_notification_roles_v1", {})

def _safe_notification_role(app, guild, key):
    state = _notification_state(app, guild)
    try:
        role = guild.get_role(int(state.get("roles", {}).get(key, 0)))
    except (TypeError, ValueError):
        return None
    if not role or role.name != _FLIGHT_ALERT_ROLES[key] or role.managed or role.is_default() or role.permissions.value != 0:
        return None
    if not guild.me or role >= guild.me.top_role:
        return None
    # Never make a role self-assignable if it has subsequently been used
    # to grant access or additional permissions in any server channel.
    for channel in guild.channels:
        overwrite = channel.overwrites.get(role)
        if overwrite and overwrite.pair()[0].value:
            return None
    return role

_REACTION_HEADER_NAME = "REACTION ROLES"

def _safe_notification_header(app, guild):
    try:
        role = guild.get_role(int(_notification_state(app, guild).get("header_id", 0)))
    except (ValueError, TypeError):
        return None
    if not role or role.name != _REACTION_HEADER_NAME or role.managed or role.is_default() or role.permissions.value or role.mentionable or role.hoist:
        return None
    if not guild.me or role >= guild.me.top_role:
        return None
    for channel in guild.channels:
        overwrite = channel.overwrites.get(role)
        if overwrite and overwrite.pair()[0].value:
            return None
    return role

async def _ensure_notification_layout(app, guild, channel):
    state = _notification_state(app, guild)
    header = _safe_notification_header(app, guild)
    if not header and not discord.utils.get(guild.roles, name=_REACTION_HEADER_NAME):
        try:
            header = await guild.create_role(name=_REACTION_HEADER_NAME, permissions=discord.Permissions.none(),
                mentionable=False, hoist=False, reason="Owner-requested notification role heading")
            state["header_id"] = str(header.id)
            app.save_data()
        except Exception as exc:
            print(f"NOTIFICATION HEADER ERROR {type(exc).__name__}", flush=True)
    roles = [r for key in _FLIGHT_ALERT_ROLES if (r := _safe_notification_role(app, guild, key))]
    if header and roles:
        try:
            positions = {role: pos for pos, role in enumerate(reversed(roles), 1)}
            positions[header] = len(roles) + 1
            if max(positions.values()) < guild.me.top_role.position and any(r.position != p for r, p in positions.items()):
                await guild.edit_role_positions(positions=positions, reason="Group opt-in roles below staff")
        except Exception as exc:
            print(f"NOTIFICATION ROLE POSITION ERROR {type(exc).__name__}", flush=True)
    try:
        if guild.me.guild_permissions.manage_channels and (channel.category_id is not None or channel.position != 0):
            # Keep the existing verification/read-only permission overwrites when moving.
            moved = await channel.edit(category=None, position=0, sync_permissions=False,
                                       reason="Owner-requested top notification channel")
            channel = moved or await guild.fetch_channel(channel.id)
    except Exception as exc:
        print(f"NOTIFICATION CHANNEL MOVE ERROR {type(exc).__name__}", flush=True)
    print(f"NOTIFICATION ROLE LAYOUT READY top={channel.category_id is None and channel.position == 0} header={bool(header)} roles={len(roles)}", flush=True)
    return channel

async def _ping_notification_roles(app, channel, keys, embed):
    roles = []
    perms = channel.permissions_for(channel.guild.me)
    for key in keys:
        role = _safe_notification_role(app, channel.guild, key)
        if role and channel.permissions_for(role).view_channel and (role.mentionable or perms.mention_everyone):
            roles.append(role)
    await channel.send(content=" ".join(role.mention for role in roles) if roles else None,
                       embed=embed,
                       allowed_mentions=discord.AllowedMentions(everyone=False, users=False, roles=roles, replied_user=False))
    return len(roles)

def _simple_flight_embed(app, flight_id, flight, *, update=False):
    status = flight.get("status", "scheduled")
    status_label = _FLIGHT_STATUS_LABELS.get(status, status.replace("_"," ").title())
    route = flight.get("destination", "Route not set")
    description = f"**Departing from:** {flight.get('origin', 'TBA')}\n**Destination:** {flight.get('destination_name', 'TBA')}\n**Status:** {status_label}\n"
    try:
        dt = _support_datetime.fromisoformat(str(flight.get("departure_time_utc", "")).replace("Z","+00:00"))
        description += f"**Departure:** <t:{int(dt.timestamp())}:F> (<t:{int(dt.timestamp())}:R>)\n"
    except (ValueError, TypeError):
        description += f"**Departure (UK):** {flight.get('departure_time', 'TBA')}\n"
    if flight.get("scheduled_event_url"):
        description += f"\n[View Discord event]({flight['scheduled_event_url']})"
    elif status in _FINISHED_EVENTS:
        description += "\nThe Discord departure event has closed."
    if status not in _FINISHED_EVENTS:
        description += "\n\nReact with ✈️ to indicate that you plan to attend."
    if flight.get("note"):
        description += "\n\n" + str(flight["note"])[:250]
    embed = discord.Embed(title=("Flight status update" if update else "Ryanair Virtual departure") + f" • {route}",
                          description=description,
                          color=0xC83349 if status in {"delayed", "cancelled"} else app.RYANAIR_BLUE,
                          timestamp=app.now())
    embed.set_image(url=flight.get("image_url") or BANNER_PRESETS["travel"])
    embed.set_footer(text=f"Ryanair Virtual • Flight {flight_id}")
    return embed

_AUTOMATION_ROLE_NAME = "Ryanair Automation"

def _safe_automation_role(app, guild):
    try:
        role = guild.get_role(int(_notification_state(app, guild).get("automation_role_id", 0)))
    except (TypeError, ValueError):
        return None
    if not role or role.name != _AUTOMATION_ROLE_NAME or role.managed or role.is_default() or role.permissions.value or role.mentionable:
        return None
    if not guild.me or role >= guild.me.top_role:
        return None
    if any(role in channel.overwrites for channel in guild.channels):
        return None
    return role

async def _ensure_automation_role(app, guild):
    if not guild.me or not guild.me.guild_permissions.manage_roles:
        return
    state = _notification_state(app, guild)
    role = _safe_automation_role(app, guild)
    if not role:
        if discord.utils.get(guild.roles, name=_AUTOMATION_ROLE_NAME):
            print("AUTOMATION ROLE SKIPPED: existing untracked or unsafe role", flush=True)
            return
        role = await guild.create_role(name=_AUTOMATION_ROLE_NAME, permissions=discord.Permissions.none(),
            hoist=True, mentionable=False, colour=discord.Colour(0xEAC936),
            reason="Owner-requested display role for bots only")
        state["automation_role_id"] = str(role.id)
        app.save_data()
    if not role.hoist:
        role = await role.edit(hoist=True, reason="Display bots separately")
    target = guild.me.top_role.position - 1
    if target > 0 and role.position != target:
        try:
            role = await role.edit(position=target, reason="Place automation group near top")
        except (discord.Forbidden, discord.HTTPException) as exc:
            print(f"AUTOMATION ROLE POSITION ERROR {type(exc).__name__}", flush=True)
    bots = [member for member in guild.members if member.bot]
    assigned = 0
    for member in bots:
        try:
            if role not in member.roles:
                await member.add_roles(role, reason="Bot-only automation display group")
            assigned += 1
        except (discord.Forbidden, discord.HTTPException) as exc:
            print(f"AUTOMATION MEMBER ERROR type={type(exc).__name__}", flush=True)
    print(f"AUTOMATION ROLE READY assigned={assigned}/{len(bots)} hoisted={role.hoist} position={role.position}", flush=True)

def setup_simple_flights(app):
    if getattr(app, "_simple_flights_loaded", False):
        return
    app._simple_flights_loaded = True
    guild_obj = discord.Object(id=app.GUILD_ID)
    flight_guard = asyncio.Lock()
    panel_guard = asyncio.Lock()

    class NotificationRolePanel(discord.ui.View):
        def __init__(self):
            super().__init__(timeout=None)
            for key, label, style in (
                ("flight", "Flight alerts", discord.ButtonStyle.primary),
                ("boarding", "Boarding & check-in", discord.ButtonStyle.success),
                ("disruption", "Delays & cancellations", discord.ButtonStyle.danger),
                ("community", "Community updates", discord.ButtonStyle.secondary),
            ):
                button = discord.ui.Button(label=label, style=style, custom_id=f"ryanair_notifications_v1:{key}")
                async def callback(interaction, option=key):
                    guild = interaction.guild
                    if not guild or guild.id != app.GUILD_ID or not isinstance(interaction.user, discord.Member) or interaction.user.bot:
                        await interaction.response.send_message("Choose notification roles inside the Ryanair Virtual server.", ephemeral=True)
                        return
                    role = _safe_notification_role(app, guild, option)
                    if not role or not guild.me.guild_permissions.manage_roles:
                        await interaction.response.send_message("That notification role is unavailable. Ask the server owner to refresh the panel.", ephemeral=True)
                        return
                    await interaction.response.defer(ephemeral=True)
                    try:
                        member_roles = {r.id for r in interaction.user.roles}
                        if role.id in member_roles:
                            await interaction.user.remove_roles(role, reason="Member opted out of notifications")
                            member_roles.discard(role.id)
                            result = f"Unsubscribed from **{role.name}**."
                        else:
                            await interaction.user.add_roles(role, reason="Member opted in to notifications")
                            member_roles.add(role.id)
                            result = f"Subscribed to **{role.name}**. Select the same button again to unsubscribe."
                        try:
                            header = _safe_notification_header(app, guild)
                            opted_in = any(r and r.id in member_roles for r in
                                (_safe_notification_role(app, guild, key) for key in _FLIGHT_ALERT_ROLES))
                            if header and opted_in and header.id not in member_roles:
                                await interaction.user.add_roles(header, reason="Notification role heading")
                            elif header and not opted_in and header.id in member_roles:
                                await interaction.user.remove_roles(header, reason="No remaining notification roles")
                        except Exception as exc:
                            print(f"NOTIFICATION HEADER MEMBERSHIP ERROR {type(exc).__name__}", flush=True)
                    except (discord.Forbidden, discord.HTTPException):
                        result = "The bot couldn't update that notification role. Ask an administrator to check its role permissions."
                    await interaction.followup.send(result, ephemeral=True)
                button.callback = callback
                self.add_item(button)

    async def ensure_notification_panel(guild):
        async with panel_guard:
            state = _notification_state(app, guild)
            if not guild.me or not guild.me.guild_permissions.manage_roles:
                return False, "Manage Roles permission missing"
            roles_made = 0
            role_ids = state.setdefault("roles", {})
            for key, name in _FLIGHT_ALERT_ROLES.items():
                if _safe_notification_role(app, guild, key):
                    continue
                existing = [r for r in guild.roles if r.name == name]
                if existing:
                    # Never adopt or overwrite a pre-existing, untracked role;
                    # the owner can deliberately remove the conflicting name.
                    continue
                try:
                    role = await guild.create_role(name=name, permissions=discord.Permissions.none(), mentionable=False,
                                                  reason="Owner-requested opt-in community notifications")
                    role_ids[key] = str(role.id)
                    roles_made += 1
                    app.save_data()
                except (discord.Forbidden, discord.HTTPException):
                    continue
            channel = discord.utils.get(guild.text_channels, name="reaction-roles")
            if channel is None:
                chat = discord.utils.get(guild.text_channels, name="chat")
                if not chat or not guild.me.guild_permissions.manage_channels:
                    return False, "#reaction-roles not found and cannot be safely created"
                # Preserve the same audience as #chat; make the new channel
                # read-only without widening verification or staff access.
                overwrites = {subject: discord.PermissionOverwrite.from_pair(*ow.pair())
                              for subject, ow in chat.overwrites.items()}
                default = overwrites.get(guild.default_role, discord.PermissionOverwrite())
                default.send_messages = False
                default.send_messages_in_threads = False
                default.create_public_threads = False
                default.create_private_threads = False
                default.add_reactions = False
                overwrites[guild.default_role] = default
                for subject, ow in overwrites.items():
                    if subject.id == guild.me.id:
                        continue
                    ow.send_messages = False
                    ow.send_messages_in_threads = False
                    ow.create_public_threads = False
                    ow.create_private_threads = False
                    ow.add_reactions = False
                overwrites[guild.me] = discord.PermissionOverwrite(view_channel=True, read_message_history=True,
                    send_messages=True, embed_links=True, manage_messages=True)
                try:
                    channel = await guild.create_text_channel("reaction-roles", category=chat.category,
                        topic="Choose which Ryanair Virtual updates you receive.", overwrites=overwrites,
                        reason="Owner-requested opt-in notification panel")
                except (discord.Forbidden, discord.HTTPException) as exc:
                    return False, f"Could not create #reaction-roles: {type(exc).__name__}"
            channel = await _ensure_notification_layout(app, guild, channel)
            perms = channel.permissions_for(guild.me)
            if not perms.send_messages or not perms.embed_links:
                return False, "Cannot send embeds in #reaction-roles"
            guild_roles = [key for key in _FLIGHT_ALERT_ROLES if _safe_notification_role(app, guild, key)]
            embed = discord.Embed(title=f"{app.server_emoji_text(guild, 'ryanair_yellow')} Choose your notifications",
                description=("Select only the updates you want to receive. Tap the same button again to remove that role.\n\n"
                             "**Flight alerts** — new flights and flight status changes.\n"
                             "**Boarding & check-in** — check-in, boarding, final call and boarded updates.\n"
                             "**Delays & cancellations** — disruption announcements.\n"
                             "**Community updates** — weekly community announcements.\n\n"
                             "Notification roles do not grant staff permissions."),
                color=app.RYANAIR_BLUE)
            embed.set_image(url=BANNER_PRESETS["general"])
            embed.set_footer(text="Ryanair Virtual • Notification preferences")
            view = NotificationRolePanel()
            message = None
            try:
                if state.get("channel_id") == channel.id and state.get("message_id"):
                    try:
                        message = await channel.fetch_message(int(state["message_id"]))
                        if message.author.id != app.bot.user.id:
                            message = None
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException, ValueError):
                        message = None
                if message:
                    await message.edit(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
                else:
                    message = await channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
                state["channel_id"] = channel.id
                state["message_id"] = message.id
                app.save_data()
                return True, f"#reaction-roles panel published, {roles_made} notification roles created ({len(guild_roles)}/4 verified in cache)"
            except (discord.Forbidden, discord.HTTPException) as exc:
                return False, f"Notification panel failed: {type(exc).__name__}"

    group = app.tree.get_command("channel", guild=guild_obj)
    if isinstance(group, app_commands.Group):
        @group.command(name="reactionroles", description="Refresh the opt-in notification-role panel (owner only)")
        async def refresh_roles(interaction: discord.Interaction):
            if not interaction.guild or interaction.guild.id != app.GUILD_ID or not app.is_server_owner(interaction.user):
                await interaction.response.send_message("Only the server owner can refresh notification roles.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True)
            ok, detail = await ensure_notification_panel(interaction.guild)
            await interaction.followup.send(detail, ephemeral=True)

    for name in _RETIRED_PUBLIC_FLIGHT_COMMANDS | {"createflight", "status"}:
        app.tree.remove_command(name, guild=guild_obj)
        app.tree.remove_command(name)

    create_choices = [app_commands.Choice(name=_FLIGHT_STATUS_LABELS[k], value=k)
                      for k in ("scheduled", "checkin_open", "boarding", "delayed")]
    status_choices = [app_commands.Choice(name=label, value=key) for key, label in _FLIGHT_STATUS_LABELS.items()]

    @app_commands.command(name="createflight", description="Create a Roblox passenger flight, departure post and Discord event (Director+)")
    @app_commands.describe(time="UK departure time, e.g. 19:30 or 7:30 PM", departure="Departure airport", destination="Destination airport", status="Initial flight status")
    @app_commands.choices(status=create_choices)
    async def simple_create(interaction: discord.Interaction, time: str, departure: str, destination: str, status: str):
        if not interaction.guild or interaction.guild.id != app.GUILD_ID or not app.is_senior(interaction.user):
            await interaction.response.send_message("Director+ only.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        departures = discord.utils.get(guild.text_channels, name="departures")
        if not departures:
            await interaction.followup.send("#departures is missing. No event was created.", ephemeral=True)
            return
        dt = app.parse_future_uk_time(time)
        if not dt or dt <= app.now():
            await interaction.followup.send("Enter a valid UK departure time, e.g. 19:30.", ephemeral=True)
            return
        origin = " ".join(departure.split())[:65]
        dest = " ".join(destination.split())[:65]
        if not origin or not dest or origin.casefold() == dest.casefold() or status not in {c.value for c in create_choices}:
            await interaction.followup.send("Provide two different airports and a valid initial status.", ephemeral=True)
            return
        if any(x in origin + dest for x in ("@", "<", ">", "`", "http://", "https://")):
            await interaction.followup.send("Enter airport names only.", ephemeral=True)
            return
        async with flight_guard:
            fid = _flight_uuid.uuid4().hex[:8].upper()
            banner = BANNER_PRESETS["travel"]
            image = None
            route = f"{origin} → {dest}"
            # CDN links can expire. Never let a missing optional cover block a flight.
            for candidate in (BANNER_PRESETS["travel"], BANNER_PRESETS["ryanair"]):
                try:
                    data = await asyncio.wait_for(app.download_image_bytes(candidate), timeout=6)
                    if data and (data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a"))
                                 or (data.startswith(b"RIFF") and data[8:12] == b"WEBP")):
                        banner, image = candidate, data
                        break
                except Exception as exc:
                    print(f"FLIGHT COVER ERROR type={type(exc).__name__}", flush=True)
            event_args = dict(name=f"Ryanair Virtual | {route}"[:100],
                description=f"Roblox virtual airline flight\nRoute: {route}\nStatus: {_FLIGHT_STATUS_LABELS[status]}\nFollow #departures for joining instructions."[:1000],
                start_time=dt, end_time=dt+_community_timedelta(minutes=app.FLIGHT_EVENT_DURATION_MINUTES),
                entity_type=discord.EntityType.external, privacy_level=discord.PrivacyLevel.guild_only,
                location=f"Roblox | {origin}"[:100],
                reason="Director-approved Ryanair Virtual departure")
            try:
                if image:
                    try:
                        event = await guild.create_scheduled_event(**event_args, image=image)
                    except (discord.HTTPException, TypeError, ValueError) as exc:
                        # A rejected cover is safe to retry without; never retry an uncertain server error.
                        if isinstance(exc, discord.HTTPException) and exc.status != 400:
                            raise
                        print(f"FLIGHT COVER REJECTED type={type(exc).__name__}; retrying without cover", flush=True)
                        image = None
                        event = await guild.create_scheduled_event(**event_args)
                else:
                    event = await guild.create_scheduled_event(**event_args)
            except Exception as exc:
                print(f"FLIGHT CREATE ERROR stage=event type={type(exc).__name__} code={getattr(exc, 'code', None)}", flush=True)
                detail = "Check the bot's Create Events permission." if isinstance(exc, discord.Forbidden) else "Check event time and server event limits."
                await interaction.followup.send(f"Could not create the Discord event ({type(exc).__name__}, code {getattr(exc, 'code', 'n/a')}). {detail} No departure was posted.", ephemeral=True)
                return
            try:
                event_url = getattr(event, "url", None) or f"https://discord.com/events/{guild.id}/{event.id}"
                flight = {"simple_flight":True,"flight_num":fid,"origin":origin,"destination_name":dest,"destination":route,
                          "airline":"Ryanair Virtual","audience":"pax","departure_time":time[:40],
                          "departure_time_utc":dt.isoformat(),"date":dt.astimezone(app.UK_TZ).strftime("%Y-%m-%d"),
                          "status":status,"attendance_emoji":"✈️","image_url":banner,
                          "scheduled_event_id":str(event.id),"scheduled_event_url":event_url,
                          "time":app.now().isoformat(),"by":interaction.user.display_name}
                roles = []
                try:
                    for key in _flight_notification_keys(status):
                        role = _safe_notification_role(app, guild, key)
                        if role and (role.mentionable or departures.permissions_for(guild.me).mention_everyone):
                            roles.append(role)
                except Exception as exc:
                    print(f"FLIGHT NOTIFICATION ERROR type={type(exc).__name__}; posting without pings", flush=True)
                    roles = []
                here_enabled = departures.permissions_for(guild.me).mention_everyone
                mentions = (["@here"] if here_enabled else []) + [r.mention for r in roles]
                msg = await departures.send(content=" ".join(mentions) or None,
                    embed=_simple_flight_embed(app, fid, flight),
                    view=app.FlightLinkView(None, event_url),
                    allowed_mentions=discord.AllowedMentions(everyone=here_enabled, users=False, roles=roles, replied_user=False))
                print(f"FLIGHT ANNOUNCEMENT READY here={here_enabled} notification_roles={len(roles)}", flush=True)
            except Exception as exc:
                print(f"FLIGHT CREATE ERROR stage=departure type={type(exc).__name__} code={getattr(exc, 'code', None)}", flush=True)
                try:
                    await event.delete()
                    rollback = "The new event was removed."
                except Exception:
                    rollback = "The event could not be removed; please check Discord Events."
                await interaction.followup.send(f"Couldn't post #departures ({type(exc).__name__}, code {getattr(exc, 'code', 'n/a')}). {rollback}", ephemeral=True)
                return
            flight["departures_channel_id"], flight["departures_message_id"] = str(departures.id), str(msg.id)
            app.active_flights[fid] = flight
            app.flight_responses[fid] = {}
            save_note = ""
            try:
                app.save_data()
            except Exception as exc:
                print(f"FLIGHT CREATE ERROR stage=save type={type(exc).__name__}", flush=True)
                save_note = " Warning: saving failed; the flight may not survive a bot restart."
            try:
                await msg.add_reaction("✈️")
            except Exception as exc:
                print(f"FLIGHT REACTION ERROR type={type(exc).__name__}", flush=True)
            cover_note = "" if image else " The optional event cover was unavailable."
            ping_note = f" Notified {'@here and ' if here_enabled else ''}{len(roles)} opt-in role(s)." if here_enabled or roles else " No notification pings could be sent."
            if not here_enabled:
                ping_note += " The bot lacks Mention Everyone permission in #departures."
            await interaction.followup.send(f"Flight **{fid}** created: {route}. Event and departure posted.{ping_note} Update it with /status.{cover_note}{save_note}", allowed_mentions=discord.AllowedMentions.none(), ephemeral=True)

    @simple_create.error
    async def simple_create_error(interaction, error):
        exc = getattr(error, "original", error)
        print(f"FLIGHT CREATE ERROR stage=command type={type(exc).__name__} code={getattr(exc, 'code', None)}", flush=True)
        message = f"/createflight could not finish ({type(exc).__name__}). Check Discord Events before retrying."
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)

    @app_commands.command(name="status", description="Update a flight status and notify opt-in members (Director+)")
    @app_commands.describe(status="New flight status", flight="Flight ID (optional if only one active flight)", new_time="Optional revised UK departure time for a delay")
    @app_commands.choices(status=status_choices)
    async def simple_status(interaction: discord.Interaction, status: str, flight: str = None, new_time: str = None):
        if not interaction.guild or interaction.guild.id != app.GUILD_ID or not app.is_senior(interaction.user):
            await interaction.response.send_message("Director+ only.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        async with flight_guard:
            candidates = [(fid, f) for fid, f in app.active_flights.items() if f.get("audience") == "pax" and f.get("status") not in {"landed","cancelled","ended"}]
            if flight:
                fid = flight.strip().upper()
                record = app.active_flights.get(fid)
            elif len(candidates) == 1:
                fid, record = candidates[0]
            else:
                await interaction.followup.send("Select a flight ID. " + (", ".join(x[0] for x in candidates[:15]) or "No active passenger flights."), ephemeral=True)
                return
            if not record or record.get("audience") != "pax" or status not in _FLIGHT_STATUS_LABELS:
                await interaction.followup.send("That passenger flight or status was not found.", ephemeral=True)
                return
            if record.get("status") in {"landed","cancelled","ended"} and status != record.get("status"):
                await interaction.followup.send("This flight has already closed. Create a new flight instead.", ephemeral=True)
                return
            if record.get("status") in {"boarded","departed"} and status in {"scheduled","checkin_open","boarding","final_call","delayed"}:
                await interaction.followup.send("Boarded or departed flights cannot be reopened. Create a new flight if needed.", ephemeral=True)
                return
            old_status = record.get("status")
            dt = None
            if new_time:
                if status != "delayed":
                    await interaction.followup.send("A revised departure time is only needed for Delayed.", ephemeral=True)
                    return
                dt = app.parse_future_uk_time(new_time)
                if not dt or dt <= app.now():
                    await interaction.followup.send("Enter a valid future UK time.", ephemeral=True)
                    return
            if old_status == status and not dt and not (status in _FINISHED_EVENTS and record.get("scheduled_event_id")):
                await interaction.followup.send("That flight already has this status; no additional ping sent.", ephemeral=True)
                return
            event_note = ""
            event_id = record.get("scheduled_event_id")
            if event_id:
                try:
                    event = await guild.fetch_scheduled_event(int(event_id))
                except discord.NotFound:
                    event = None
                    record.pop("scheduled_event_id", None)
                    record.pop("scheduled_event_url", None)
                except (discord.Forbidden, discord.HTTPException, ValueError, TypeError):
                    event = None
                    event_note = " Discord event could not be accessed; retry this status if it still exists."
                if event:
                    try:
                        if status in _FINISHED_EVENTS:
                            await event.delete()
                            record.pop("scheduled_event_id", None)
                            record.pop("scheduled_event_url", None)
                            event_note = " Discord event removed."
                        elif dt:
                            await event.edit(start_time=dt, end_time=dt+_community_timedelta(minutes=app.FLIGHT_EVENT_DURATION_MINUTES),
                                             description=f"Roblox virtual airline flight\nStatus: {_FLIGHT_STATUS_LABELS[status]}")
                        else:
                            await event.edit(description=f"Roblox virtual airline flight\nRoute: {record.get('destination','TBA')}\nStatus: {_FLIGHT_STATUS_LABELS[status]}")
                    except (discord.Forbidden, discord.HTTPException, TypeError, ValueError):
                        event_note = " Discord event update failed; retry or ask an administrator."
            record["status"] = status
            if dt:
                record["departure_time"] = new_time[:40]
                record["departure_time_utc"] = dt.isoformat()
                record["date"] = dt.astimezone(app.UK_TZ).strftime("%Y-%m-%d")
            record["status_updated_at"] = app.now().isoformat()
            app.save_data()
            departures = guild.get_channel(int(record.get("departures_channel_id") or 0)) or discord.utils.get(guild.text_channels, name="departures")
            refreshed = False
            if departures and record.get("departures_message_id"):
                try:
                    message = await departures.fetch_message(int(record["departures_message_id"]))
                    event_url = record.get("scheduled_event_url")
                    await message.edit(content=None, embed=_simple_flight_embed(app, fid, record),
                        view=app.FlightLinkView(None, event_url) if event_url else None,
                        allowed_mentions=discord.AllowedMentions.none())
                    refreshed = True
                except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                    pass
            pinged = 0
            posted = False
            if departures and (old_status != status or dt):
                try:
                    pinged = await _ping_notification_roles(app, departures, _flight_notification_keys(status),
                                                            _simple_flight_embed(app, fid, record, update=True))
                    posted = True
                except (discord.Forbidden, discord.HTTPException):
                    pass
            await interaction.followup.send(f"Flight **{fid}**: {_FLIGHT_STATUS_LABELS[status]}.{event_note} "
                + ("Original departure refreshed. " if refreshed else "Original departure could not be refreshed. ")
                + (f"Update posted with {pinged} opt-in role mention(s)." if posted else "No additional update ping was sent."), ephemeral=True)

    @simple_status.autocomplete("flight")
    async def choose_flight(interaction: discord.Interaction, current: str):
        current = current.casefold()
        choices = []
        if not interaction.guild or interaction.guild.id != app.GUILD_ID or not app.is_senior(interaction.user):
            return choices
        for fid, data in reversed(list(app.active_flights.items())):
            if data.get("audience") != "pax" or data.get("status") in {"landed","cancelled","ended"}:
                continue
            label = f"{fid} — {data.get('destination','Flight')} ({data.get('status','scheduled')})"
            if current in label.casefold():
                choices.append(app_commands.Choice(name=label[:100], value=fid))
            if len(choices) >= 25:
                break
        return choices

    app.tree.add_command(simple_create, guild=guild_obj, override=True)
    app.tree.add_command(simple_status, guild=guild_obj, override=True)

    import bot_quality
    previous_line = bot_quality._command_line
    def flight_command_line(*names):
        filtered = [name for name in names if name not in _RETIRED_PUBLIC_FLIGHT_COMMANDS]
        if "createflight" in names and "status" not in filtered:
            filtered.append("status")
        return previous_line(*filtered)
    bot_quality._command_line = flight_command_line

    old_sync = app.sync_ryanair_slash_commands
    async def sync_simple_flights():
        for name in _RETIRED_PUBLIC_FLIGHT_COMMANDS:
            app.tree.remove_command(name, guild=guild_obj)
            app.tree.remove_command(name)
        for command in await app.tree.fetch_commands():
            if command.name in _RETIRED_PUBLIC_FLIGHT_COMMANDS:
                try:
                    await command.delete()
                except discord.NotFound:
                    pass
        synced = await old_sync()
        remote = await app.tree.fetch_commands(guild=guild_obj)
        names = {c.name for c in remote}
        print(f"SIMPLE FLIGHT COMMAND CHECK: /createflight={'YES' if 'createflight' in names else 'NO'}, /status={'YES' if 'status' in names else 'NO'}, retired={len(_RETIRED_PUBLIC_FLIGHT_COMMANDS - names)}/5", flush=True)
        return synced
    app.sync_ryanair_slash_commands = sync_simple_flights

    old_ready = app.bot.on_ready
    async def on_ready():
        await old_ready()
        guild = app.bot.get_guild(app.GUILD_ID)
        if guild:
            if not getattr(app, "_notification_view_registered", False):
                app.bot.add_view(NotificationRolePanel())
                app._notification_view_registered = True
            ok, detail = await ensure_notification_panel(guild)
            print(f"NOTIFICATION ROLE PANEL {'READY' if ok else 'SKIPPED'}: {detail}", flush=True)
            try:
                await _ensure_automation_role(app, guild)
            except Exception as exc:
                print(f"AUTOMATION ROLE ERROR type={type(exc).__name__}", flush=True)
    app.bot.event(on_ready)

    async def assign_new_automation_role(member):
        if member.guild.id != app.GUILD_ID or not member.bot:
            return
        role = _safe_automation_role(app, member.guild)
        if role and role not in member.roles:
            try:
                await member.add_roles(role, reason="New bot joined the automation group")
            except (discord.Forbidden, discord.HTTPException) as exc:
                print(f"AUTOMATION JOIN ERROR type={type(exc).__name__}", flush=True)
    app.bot.add_listener(assign_new_automation_role, "on_member_join")
    print("SIMPLE FLIGHTS READY: createflight, status, opt-in role pings, boarded event cleanup.", flush=True)

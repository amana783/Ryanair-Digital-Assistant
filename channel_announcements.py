"""Owner command for publishing the permanent Information/Verification channel content.

Command spelling intentionally follows the server owner's requested spelling:
    /channel annoucments

It refreshes only messages previously created by this module, so rerunning it does
not stack duplicate rules/help posts.
"""

import asyncio
from contextvars import ContextVar
_CHANNEL_OVERRIDE = ContextVar("channel_override", default=None)

import discord
from discord import app_commands


# Discord refreshes attachment CDN URLs passed in embed image fields.
BANNER_PRESETS = {
    "general": "https://cdn.discordapp.com/attachments/1397863907506389027/1516489187443081327/image.png",
    "announcements": "https://cdn.discordapp.com/attachments/1397863907506389027/1519781369113346160/image.png",
    "travel": "https://cdn.discordapp.com/attachments/1397863907506389027/1519780474518503494/image.png",
    "help": "https://cdn.discordapp.com/attachments/1397863907506389027/1519780474871091210/image.png",
    "rules": "https://cdn.discordapp.com/attachments/1397863907506389027/1519780475269414912/image.png",
    "verify": "https://cdn.discordapp.com/attachments/1397863907506389027/1519780476003422400/image.png",
    "careers": "https://cdn.discordapp.com/attachments/1397863907506389027/1519783112614084741/image.png",
    "ryanair": "https://cdn.discordapp.com/attachments/1397863907506389027/1519783113000226997/image.png",
    "media": "https://cdn.discordapp.com/attachments/1397863907506389027/1519783113385967776/image.png",
    "support": "https://cdn.discordapp.com/attachments/1397863907506389027/1519783121115939027/image.png",
}
RULES_BANNER = BANNER_PRESETS["rules"]
VERIFY_HELP_BANNER = BANNER_PRESETS["verify"]
TRAVEL_ASSISTANT_BANNER = BANNER_PRESETS["travel"]
RYANAIR_HELP_BANNER = BANNER_PRESETS["help"]

ROBLOX_GROUP_URL = ""
BLOXLINK_URL = "https://blox.link/"
STATE_KEY = "_channel_announcements_messages_v1"
_INFORMATION_LOCK = asyncio.Lock()


def _channel(guild, name):
    override = _CHANNEL_OVERRIDE.get()
    if override is not None:
        return override.get(name)
    return discord.utils.get(guild.text_channels, name=name)


def _state(app, guild):
    cfg = app.branding_config.setdefault(str(guild.id), {})
    return cfg.setdefault(STATE_KEY, {})


async def _remove_previous(app, channel):
    state = _state(app, channel.guild)
    previous = list(state.get(channel.name, []))
    for message_id in previous:
        try:
            await channel.get_partial_message(int(message_id)).delete()
        except (discord.NotFound, discord.Forbidden, discord.HTTPException, ValueError, TypeError):
            pass
        await asyncio.sleep(0.08)
    state[channel.name] = []
    app.save_data()


async def _record(app, channel, messages):
    state = _state(app, channel.guild)
    state[channel.name] = [str(message.id) for message in messages]
    app.save_data()


def _brand_footer(embed):
    embed.set_footer(text="Ryanair Virtual • Digital Operations")
    return embed


def _rules_embed(app, guild):
    bot_commands = _channel(guild, "bot-commands")
    photo_gallery = _channel(guild, "photo-gallery")
    bot_commands_text = bot_commands.mention if bot_commands else "#bot-commands"
    photo_gallery_text = photo_gallery.mention if photo_gallery else "#photo-gallery"
    assistant_text = app.bot.user.mention if app.bot.user else "@Ryanair Digital Assistant"

    embed = discord.Embed(
        title="Server Rules",
        description=(
            "All server members are required to adhere to the server rules.\n"
            "Breaking them will result in appropriate action based on the severity of the violation."
        ),
        color=app.RYANAIR_BLUE,
    )
    rules = [
        (
            "Rule 1",
            "Racism, discrimination, pornography, graphic content, swearing or profanity are strictly prohibited. "
            "The Discord Community Guidelines apply at all times.",
        ),
        (
            "Rule 2",
            "Being in possession of stolen assets will result in an immediate ban, which may extend to groups where you hold a senior role.",
        ),
        (
            "Rule 3",
            "Harassment, gossiping, starting drama and toxicity are forbidden. All members should feel welcomed. "
            "Memes or content that target or mock individuals in a toxic manner will not be tolerated.",
        ),
        (
            "Rule 4",
            "Do not spam, raid or mass mention users. Advertising other groups through server links or direct messages to server members is strictly prohibited.",
        ),
        (
            "Rule 5",
            f"Refrain from pinging Senior Management. If you require assistance, message {assistant_text} with your enquiry.",
        ),
        (
            "Rule 6",
            f"Ensure all messages and media are appropriate and non-offensive. Use channels for their intended purpose only "
            f"(e.g. commands in {bot_commands_text} and media in {photo_gallery_text}).",
        ),
        ("Rule 7", "Do not discuss resignations or firings."),
        (
            "Rule 8",
            "Keep all voice interactions respectful. Only play appropriate audio, and avoid playing sounds that are excessively loud, distorted or high-pitched.",
        ),
        (
            "Rule 9",
            "When attending our flights and other events, you must follow the Roblox Community Standards as well as our general rules at all times.",
        ),
        (
            "Rule 10",
            "By utilising the music features, you agree to adhere to Rule 8 regarding audio usage. "
            "Once you have read and agreed to these guidelines, run the command `!acceptmusicrules` to gain access to the music channel.",
        ),
    ]
    for title, text in rules:
        embed.add_field(name=title, value=text, inline=False)
    embed.set_image(url=RULES_BANNER)
    return _brand_footer(embed)


class VerifyHelpView(discord.ui.View):
    def __init__(self, app):
        super().__init__(timeout=None)
        if not app.RYANAIR_ROBLOX_GROUP_URL:
            return
        self.add_item(
            discord.ui.Button(
                label="Roblox Group",
                style=discord.ButtonStyle.link,
                url=app.RYANAIR_ROBLOX_GROUP_URL,
            )
        )


class TravelScheduleView(discord.ui.View):
    def __init__(self, website_channel):
        super().__init__(timeout=None)
        if website_channel:
            self.add_item(
                discord.ui.Button(
                    label="Our Schedule",
                    style=discord.ButtonStyle.link,
                    url=website_channel.jump_url,
                )
            )


class RyanairHelpCentreView(discord.ui.View):
    def __init__(self, website_channel):
        super().__init__(timeout=None)
        if website_channel:
            self.add_item(
                discord.ui.Button(
                    label="Help Centre",
                    style=discord.ButtonStyle.link,
                    url=website_channel.jump_url,
                )
            )


class RyanairHelpRequestView(discord.ui.View):
    def __init__(self, app):
        super().__init__(timeout=None)
        self.app = app

    @discord.ui.button(
        label="Help!",
        style=discord.ButtonStyle.danger,
        custom_id="ryanair_information_help_request_v1",
    )
    async def help_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        try:
            embed = discord.Embed(
                description=(
                    "**Ryanair Digital Assistant**\n\n"
                    "Hello, I'm Ryanair's **Digital Assistant!**\n"
                    "Are you looking for assistance?"
                ),
                color=self.app.RYANAIR_BLUE,
            )
            embed.set_author(
                name="Assistance",
                icon_url=self.app.bot.user.display_avatar.url if self.app.bot.user else None,
            )
            embed.set_footer(text="Ryanair Digital Assistant")
            self.app.apply_configured_banner(embed, interaction.guild, "modmail")
            await interaction.user.send(embed=embed, view=self.app.ConfirmView(interaction.user))
            await interaction.response.send_message(
                "I've sent you a DM. Check your direct messages to continue with support.",
                ephemeral=True,
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                "I couldn't DM you. Please enable direct messages from server members and press **Help!** again.",
                ephemeral=True,
            )
        except discord.HTTPException:
            await interaction.response.send_message(
                "I couldn't start the support DM right now. Please try again in a moment.",
                ephemeral=True,
            )


def _verify_embed(app, guild):
    verify_channel = _channel(guild, "verify")
    verify_text = verify_channel.mention if verify_channel else "#verify"
    assistant_text = app.bot.user.mention if app.bot.user else "@Ryanair Digital Assistant"

    embed = discord.Embed(
        title="Struggling to access our server?",
        description=(
            "**Follow the steps below to complete the verification process:**\n\n"
            f"**1:** Make sure that you have joined our Roblox group, **Ryanair**.\n"
            f"🔗 {app.RYANAIR_ROBLOX_GROUP_URL or 'Group link not configured yet.'}\n\n"
            "**2:** Link your account with **@Bloxlink** by following the instructions outlined on their website.\n"
            f"🔗 {BLOXLINK_URL}\n\n"
            f"**3:** Run the `/verify` command in {verify_text}.\n\n"
            f"**Still having problems?** Contact {assistant_text} to be connected to our Customer Service team "
            "to troubleshoot your issue."
        ),
        color=app.RYANAIR_BLUE,
    )
    return embed


def _travel_embed(app, guild):
    website_channel = _channel(guild, "website")
    website_text = website_channel.mention if website_channel else "#website"
    embed = discord.Embed(
        title="Travel Assistant",
        description=(
            "All travel updates are posted here.\n\n"
            "Make sure to check the Events tab on Discord or Roblox to see when our flights are — "
            f"or visit {website_text} for the full schedule.\n\n"
            "Safe travels!"
        ),
        color=app.RYANAIR_BLUE,
    )
    embed.set_image(url=TRAVEL_ASSISTANT_BANNER)
    return _brand_footer(embed)


def _help_intro_embed(app):
    embed = discord.Embed(
        title="Ryanair Help",
        description=(
            "## Got a question? We've got answers.\n\n"
            "The quickest way to get help is through Ryanair's Digital Assistant, our automated support system, "
            "with our friendly Customer Service team ready to assist you!\n\n"
            "> Press the button below to request assistance."
        ),
        color=app.RYANAIR_BLUE,
    )
    embed.set_image(url=RYANAIR_HELP_BANNER)
    return _brand_footer(embed)


def _help_centre_embed(app, guild):
    website_channel = _channel(guild, "website")
    website_text = website_channel.mention if website_channel else "#website"
    embed = discord.Embed(
        title="Ryanair Help",
        description=(
            f"Self-serve through our Help Centre in {website_text} to search for questions and find answers in our FAQs "
            "and how-to guidance from your computer, laptop, tablet or phone.\n\n"
            "Alternatively, you can speak with our friendly Digital Assistant, where you can connect to the appropriate "
            "support team for assistance."
        ),
        color=app.RYANAIR_BLUE,
    )
    embed.set_image(url=BANNER_PRESETS["support"])
    return _brand_footer(embed)


def _information_embed(app, guild):
    def mention(name):
        ch = _channel(guild, name)
        return ch.mention if ch else f"#{name}"

    embed = discord.Embed(
        title="Server Information & Moderation",
        description=(
            "Welcome to Ryanair Roblox, an unofficial Roblox virtual aviation community. "
            "Use this guide to find the right team, understand your roles and get help."
        ),
        color=app.RYANAIR_BLUE,
    )
    embed.add_field(
        name="Roles & ranks",
        value=(
            f"**Passengers & community members** — join virtual flights and community activities.\n"
            f"**Notification roles** — choose optional alerts in {mention('reaction-roles')}. These do not grant staff access.\n"
            "**Staff & departments** — recruitment, flight operations, customer support and development have separate responsibilities.\n"
            f"**Management, directors & executives** — oversee their respective teams. Apply through {mention('careers')}; "
            "roles are granted by authorised staff, not by requesting a promotion in chat."
        ),
        inline=False,
    )
    embed.add_field(
        name="Channel access",
        value=(
            "Information and bulletin channels are intended for official updates. Read-only channels restrict posting "
            "to the relevant publishing team. Staff and department areas are rank-restricted. "
            "Booster channels require the designated booster role; contact support if access appears incorrect."
        ),
        inline=False,
    )
    embed.add_field(
        name="Moderation, warnings & bans",
        value=(
            f"Read {mention('rules')} and {mention('ryanair-regulations')} before participating. "
            "Moderation action depends on the severity of the rule breach and may include warnings, timeouts, kicks or bans. "
            "The published rules explain which violations may result in immediate removal. "
            "Never evade a moderation action or harass the staff involved."
        ),
        inline=False,
    )
    embed.add_field(
        name="Appeals & support",
        value=(
            f"If you believe a moderation decision was incorrect, contact the support team privately via {mention('ryanair-help')} "
            "or the Digital Assistant if accessible. Include the reason and relevant evidence. Staff will review the matter; "
            "an appeal does not guarantee reversal. Never share passwords, verification codes or private information."
        ),
        inline=False,
    )
    embed.add_field(
        name="Useful channels",
        value=(
            f"{mention('verify-help')} — verification guidance\n"
            f"{mention('departures')} — virtual flight updates\n"
            f"{mention('website')} — Operations Hub\n"
            f"{mention('careers')} — staff opportunities\n"
            f"{mention('development')} — project updates"
        ),
        inline=False,
    )
    embed.set_image(url=BANNER_PRESETS["general"])
    return _brand_footer(embed)


def _banner_first(body, banner_url=None):
    """One visual header and one readable content embed, with controls below."""
    url = banner_url or getattr(body.image, "url", None)
    body.set_image(url=None)
    if not url:
        return [body]
    header = discord.Embed(color=body.color)
    header.set_image(url=url)
    return [header, body]


def _panel_kind(channel_name, message):
    """Identify only the known permanent panel types in their own channels."""
    for embed in message.embeds:
        title = (embed.title or "").strip().casefold()
        body = (embed.description or "").casefold()
        if channel_name == "information" and title == "server information & moderation":
            return "information"
        if channel_name == "rules" and title == "server rules":
            return "rules"
        if channel_name == "verify-help" and title == "struggling to access our server?":
            return "verify"
        if channel_name == "travel-assistant" and title == "travel assistant":
            return "travel"
        if channel_name == "ryanair-help" and title == "ryanair help":
            if "got a question" in body or "request assistance" in body:
                return "help-intro"
            if "help centre" in body or "self-serve" in body:
                return "help-centre"
        if channel_name == "website" and title in {
            "ryanair virtual website", "ryanair virtual • operations hub"
        }:
            return "website"
    return None


async def _owned_panel_history(app, channel, kind):
    candidates = []
    async for message in channel.history(limit=500):
        if message.author.id == app.bot.user.id and _panel_kind(channel.name, message) == kind:
            candidates.append(message)
    return candidates


async def _upsert_owned_panel(app, channel, index, embeds, view=None):
    kind = {"information": "information", "rules": "rules", "verify-help": "verify", "travel-assistant": "travel",
            "ryanair-help": ("help-intro", "help-centre")[index] if channel.name == "ryanair-help" else None}[channel.name]
    previous = list(_state(app, channel.guild).get(channel.name, []))
    candidates = await _owned_panel_history(app, channel, kind)
    tracked = None
    if len(previous) > index:
        try:
            tracked = await channel.fetch_message(int(previous[index]))
        except (discord.NotFound, ValueError, TypeError):
            pass
        if tracked and (tracked.author.id != app.bot.user.id or _panel_kind(channel.name, tracked) != kind):
            tracked = None
    if tracked and all(m.id != tracked.id for m in candidates):
        candidates.append(tracked)
    keep = next((m for m in candidates if m.pinned), None) or tracked or (candidates[0] if candidates else None)
    if keep is not None:
        await keep.edit(embeds=embeds, view=view, allowed_mentions=discord.AllowedMentions.none())
    else:
        keep = await channel.send(embeds=embeds, view=view, allowed_mentions=discord.AllowedMentions.none())
    removed = 0
    for candidate in candidates:
        if candidate.id != keep.id:
            try:
                await candidate.delete()
                removed += 1
            except discord.NotFound:
                pass
    print(f"PERMANENT PANEL {channel.name}/{kind}: kept {keep.id}, removed {removed} duplicate copies", flush=True)
    return keep


async def _dedup_website(app, guild):
    channel = _channel(guild, "website")
    if channel is None:
        return
    entry = app.branding_config.get(str(guild.id), {}).get("_website_panel_v2", {})
    if entry.get("channel_id") != channel.id or not entry.get("message_id"):
        return
    try:
        keep = await channel.fetch_message(int(entry["message_id"]))
        if keep.author.id != app.bot.user.id or _panel_kind("website", keep) != "website":
            return
        candidates = await _owned_panel_history(app, channel, "website")
        removed = 0
        for candidate in candidates:
            if candidate.id != keep.id:
                try:
                    await candidate.delete()
                    removed += 1
                except discord.NotFound:
                    pass
        print(f"PERMANENT PANEL website: kept {keep.id}, removed {removed} duplicate copies", flush=True)
    except (discord.Forbidden, discord.HTTPException):
        print("PERMANENT PANEL website: cleanup unavailable; check permissions", flush=True)


async def _publish_information(app, guild):
    channel = _channel(guild, "information")
    if not channel:
        return False, "#information was not found"
    async with _INFORMATION_LOCK:
        message = await _upsert_owned_panel(
            app, channel, 0, _banner_first(_information_embed(app, guild), BANNER_PRESETS["general"])
        )
        await _record(app, channel, [message])
    return True, channel.mention


async def _publish_rules(app, guild):
    channel = _channel(guild, "rules")
    if not channel:
        return False, "#rules was not found"
    message = await _upsert_owned_panel(app, channel, 0, _banner_first(_rules_embed(app, guild), RULES_BANNER))
    await _record(app, channel, [message])
    return True, channel.mention


async def _publish_verify_help(app, guild):
    channel = _channel(guild, "verify-help")
    if not channel:
        return False, "#verify-help was not found"
    body = _brand_footer(_verify_embed(app, guild))
    message = await _upsert_owned_panel(app, channel, 0, _banner_first(body, VERIFY_HELP_BANNER), VerifyHelpView(app))
    await _record(app, channel, [message])
    return True, channel.mention


async def _publish_travel(app, guild):
    channel = _channel(guild, "travel-assistant")
    if not channel:
        return False, "#travel-assistant was not found"
    website_channel = _channel(guild, "website")
    message = await _upsert_owned_panel(app, channel, 0, _banner_first(_travel_embed(app, guild), TRAVEL_ASSISTANT_BANNER),
        TravelScheduleView(website_channel))
    await _record(app, channel, [message])
    return True, channel.mention


async def _publish_help(app, guild):
    channel = _channel(guild, "ryanair-help")
    if not channel:
        return False, "#ryanair-help was not found"
    website_channel = _channel(guild, "website")
    intro = await _upsert_owned_panel(app, channel, 0, _banner_first(_help_intro_embed(app), RYANAIR_HELP_BANNER),
        RyanairHelpRequestView(app))
    centre = await _upsert_owned_panel(app, channel, 1, _banner_first(_help_centre_embed(app, guild), BANNER_PRESETS["support"]),
        RyanairHelpCentreView(website_channel))
    await _record(app, channel, [intro, centre])
    return True, channel.mention


async def publish_all(app, guild, *, channels=None, include_information=False):
    token = _CHANNEL_OVERRIDE.set(channels)
    try:
        results = []
        publishers = (_publish_rules, _publish_verify_help, _publish_travel, _publish_help)
        if include_information:
            publishers += (_publish_information,)
        for publisher in publishers:
            try:
                ok, detail = await publisher(app, guild)
                results.append((ok, detail))
            except (discord.Forbidden, discord.HTTPException) as exc:
                results.append((False, f"{type(exc).__name__}: {str(exc)[:160]}"))
            await asyncio.sleep(0.25)
        return results
    finally:
        _CHANNEL_OVERRIDE.reset(token)


def setup(app):
    if getattr(app, "_channel_announcements_loaded", False):
        return
    app._channel_announcements_loaded = True

    # Preserve explicitly configured banners; these are only the default values.
    for banner_type, preset in {
        "general": "general",
        "announcements": "announcements",
        "tickets": "support",
        "modmail": "help",
        "applications": "careers",
        "welcome": "ryanair",
        "flights": "travel",
        "careers": "careers",
    }.items():
        if not app.DEFAULT_BANNERS.get(banner_type):
            app.DEFAULT_BANNERS[banner_type] = BANNER_PRESETS[preset]

    # The owner explicitly selected new announcement and welcome defaults.
    for banner_type, preset in (("announcements", "announcements"), ("welcome", "ryanair")):
        app.DEFAULT_BANNERS[banner_type] = BANNER_PRESETS[preset]
    previous_banner_url = app.get_banner_url
    def updated_banner_url(guild_or_id, banner_type="general"):
        url = previous_banner_url(guild_or_id, banner_type)
        if banner_type == "announcements" and (not url or url.split("?")[0] == BANNER_PRESETS["general"]):
            return BANNER_PRESETS["announcements"]
        return url
    app.get_banner_url = updated_banner_url

    guild_obj = discord.Object(id=app.GUILD_ID)
    app.tree.remove_command("channel", guild=guild_obj)

    channel_group = app_commands.Group(
        name="channel",
        description="Publish permanent Ryanair channel information",
    )

    @channel_group.command(
        name="annoucments",
        description="Refresh Rules, Information, Verify Help, Travel Assistant and Ryanair Help",
    )
    async def annoucments(interaction: discord.Interaction):
        if (not interaction.guild or interaction.guild.id != app.GUILD_ID
                or interaction.user.id != interaction.guild.owner_id or not app.is_server_owner(interaction.user)):
            await interaction.response.send_message(
                "Only the server owner can refresh the permanent channel announcements.",
                ephemeral=True,
            )
            return
        guild = interaction.guild or app.bot.get_guild(app.GUILD_ID)
        if not guild:
            await interaction.response.send_message("Run this command inside the server.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        results = await publish_all(app, guild, include_information=True)
        await _dedup_website(app, guild)
        lines = [
            f"{'✅' if ok else '❌'} {detail}"
            for ok, detail in results
        ]
        await interaction.followup.send(
            "**Channel announcements refresh complete.**\n\n" + "\n".join(lines),
            ephemeral=True,
        )


    @channel_group.command(
        name="information",
        description="Publish or refresh the permanent server information panel (Owner only)",
    )
    async def information(interaction: discord.Interaction):
        guild = interaction.guild
        if (not guild or guild.id != app.GUILD_ID or interaction.user.id != guild.owner_id
                or not app.is_server_owner(interaction.user)):
            await interaction.response.send_message("Only the server owner can publish information.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            ok, detail = await _publish_information(app, guild)
        except (discord.Forbidden, discord.HTTPException) as exc:
            ok, detail = False, f"Check the bot's channel permissions ({type(exc).__name__})."
        await interaction.followup.send(
            f"{'✅ Information panel refreshed:' if ok else '❌ Information panel not refreshed:'} {detail}",
            ephemeral=True,
        )

    @channel_group.command(
        name="announce",
        description="Post a branded announcement in a selected channel",
    )
    @app_commands.describe(
        channel="Where to publish the announcement",
        airline="Airline or department name shown in the embed",
        title="Heading of the announcement",
        text="Announcement message",
        banner="Choose a Ryanair banner (optional)",
        image="Upload an alternative image (optional)",
    )
    @app_commands.choices(banner=[
        app_commands.Choice(name="Announcements", value="announcements"),
        app_commands.Choice(name="General Ryanair", value="general"),
        app_commands.Choice(name="Travel Assistant", value="travel"),
        app_commands.Choice(name="Ryanair Help", value="help"),
        app_commands.Choice(name="Server Rules", value="rules"),
        app_commands.Choice(name="Verify Help", value="verify"),
        app_commands.Choice(name="Careers", value="careers"),
        app_commands.Choice(name="#Ryanair", value="ryanair"),
        app_commands.Choice(name="Media", value="media"),
        app_commands.Choice(name="Support", value="support"),
    ])
    async def announce(
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        airline: str,
        title: str,
        text: str,
        banner: app_commands.Choice[str] | None = None,
        image: discord.Attachment | None = None,
    ):
        if not interaction.guild or interaction.guild.id != app.GUILD_ID or not app.is_server_owner(interaction.user):
            await interaction.response.send_message(
                "Only the server owner can publish branded announcements.", ephemeral=True
            )
            return
        if channel.guild.id != interaction.guild.id:
            await interaction.response.send_message("Choose a channel in this server.", ephemeral=True)
            return
        airline, title, text = airline.strip(), title.strip(), text.strip()
        if not (1 <= len(airline) <= 256 and 1 <= len(title) <= 256 and 1 <= len(text) <= 4096):
            await interaction.response.send_message(
                "Enter an airline and title up to 256 characters, and a message up to 4096 characters.",
                ephemeral=True,
            )
            return
        permissions = channel.permissions_for(interaction.guild.me)
        if not permissions.send_messages or not permissions.embed_links:
            await interaction.response.send_message("I lack permission to send embeds in that channel.", ephemeral=True)
            return
        if banner and image:
            await interaction.response.send_message("Choose either a preset banner or a custom image, not both.", ephemeral=True)
            return
        embed = discord.Embed(title=title, description=text, color=app.RYANAIR_BLUE)
        embed.set_author(name=airline)
        _brand_footer(embed)
        if image:
            if image.content_type not in {"image/png", "image/jpeg", "image/gif", "image/webp"}:
                await interaction.response.send_message("Please upload a PNG, JPG, GIF or WebP image.", ephemeral=True)
                return
            if not permissions.attach_files or image.size > min(interaction.guild.filesize_limit, 8 * 1024 * 1024):
                await interaction.response.send_message("The image must be at most 8 MB and I need Attach Files permission.", ephemeral=True)
                return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            kwargs = {"embeds": _banner_first(embed, None if image else BANNER_PRESETS[banner.value] if banner else app.get_banner_url(interaction.guild, "announcements")),
                      "allowed_mentions": discord.AllowedMentions.none()}
            if image:
                suffix = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}[image.content_type]
                filename = f"announcement.{suffix}"
                kwargs["file"] = await image.to_file(filename=filename)
                embed.set_image(url=f"attachment://{filename}")
            message = await channel.send(**kwargs)
            await interaction.followup.send(
                f"Announcement published in {channel.mention}: {message.jump_url}", ephemeral=True
            )
        except (discord.Forbidden, discord.HTTPException):
            await interaction.followup.send("I couldn't publish the announcement. Check the channel permissions and try again.", ephemeral=True)

    app.tree.add_command(channel_group, guild=guild_obj, override=True)

    # Apply the owner-requested visual refresh exactly once per successfully updated guild.
    refresh_lock = asyncio.Lock()
    async def refresh_branded_panels():
        async with refresh_lock:
            guild = app.bot.get_guild(app.GUILD_ID)
            if not guild:
                return
            state = _state(app, guild)
            if state.get("_panel_dedup_v3"):
                return
            try:
                # Existing startup refresh retains its original scope. New information
                # content is published by an explicit owner refresh or owner setup.
                results = await publish_all(app, guild, include_information=False)
                await _dedup_website(app, guild)
                ok = sum(1 for success, _ in results if success)
                print(f"BRANDED PANEL REFRESH {ok}/{len(results)} updated", flush=True)
                if results and ok == len(results):
                    state["_panel_dedup_v3"] = True
                    app.save_data()
            except Exception as exc:
                print(f"BRANDED PANEL REFRESH ERROR type={type(exc).__name__}", flush=True)
    app.bot.add_listener(refresh_branded_panels, "on_ready")

    # Persistent support button for the Ryanair Help message.
    app.bot.add_view(RyanairHelpRequestView(app))

    print(
        "Channel announcements loaded: /channel annoucments publishes rules + information + verify help + travel assistant + Ryanair help.",
        flush=True,
    )

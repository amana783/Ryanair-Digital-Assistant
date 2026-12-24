"""Website-first applications, with a human-reviewed fallback inside careers tickets."""

import asyncio
import discord
from discord import app_commands

from application_forms import FORMS, REVIEW_ROLES

OPS_HUB = "https://ryanair-virtual-ops-hub.umberbow16.chatgpt.site"


def setup(app):
    if getattr(app, "_website_application_redirect_loaded", False):
        return
    app._website_application_redirect_loaded = True

    guild_obj = discord.Object(id=app.GUILD_ID)
    app.tree.remove_command("apply", guild=guild_obj)
    app.tree.remove_command("application", guild=guild_obj)
    submission_lock = asyncio.Lock()

    def website_message(guild):
        channel = discord.utils.get(guild.text_channels, name="website") if guild else None
        channel_text = channel.mention if channel else "#website"
        return (
            f"Please apply through [the Operations Hub]({OPS_HUB}) in {channel_text}. "
            "If the website is unavailable, open a Career Enquiries support ticket and ask staff for an alternative form."
        )

    def current_ticket(guild, channel_id, applicant_id):
        if not guild or guild.id != app.GUILD_ID:
            return None
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return None
        if not app.is_ticket_channel(channel.id) or app.get_user_id_from_channel(channel.id) != applicant_id:
            return None
        if not (channel.topic or "").endswith("| Career Enquiries"):
            return None
        return channel

    def can_issue(interaction):
        guild = interaction.guild
        channel = interaction.channel
        if not guild or guild.id != app.GUILD_ID or not isinstance(channel, discord.TextChannel):
            return False
        member = interaction.user
        if not isinstance(member, discord.Member):
            return False
        staff = (app.is_support_staff(member) or member.id == guild.owner_id
                 or any(role.name in REVIEW_ROLES for role in member.roles))
        perms = channel.permissions_for(member)
        return staff and perms.view_channel and perms.send_messages

    def submitted(guild, channel_id):
        return app.branding_config.setdefault(str(guild.id), {}).setdefault("_ticket_applications_v1", {}).get(str(channel_id))

    class TicketApplicationModal(discord.ui.Modal):
        def __init__(self, guild_id, channel_id, applicant_id, role_key):
            form = FORMS[role_key]
            super().__init__(title=f"Roblox application: {form['label']}"[:45], timeout=900)
            self.guild_id = guild_id
            self.channel_id = channel_id
            self.applicant_id = applicant_id
            self.role_key = role_key
            self.questions = []
            for label, question in form["questions"]:
                field = discord.ui.TextInput(label=label[:45], placeholder=question[:100],
                    style=discord.TextStyle.paragraph, min_length=5, max_length=500, required=True)
                self.questions.append(field)
                self.add_item(field)

        async def on_submit(self, interaction):
            if interaction.user.id != self.applicant_id:
                await interaction.response.send_message("This form belongs to another applicant.", ephemeral=True)
                return
            guild = app.bot.get_guild(self.guild_id)
            await interaction.response.defer(ephemeral=True)
            async with submission_lock:
                channel = current_ticket(guild, self.channel_id, self.applicant_id)
                if not channel:
                    await interaction.followup.send("This careers ticket is no longer open. Contact support.", ephemeral=True)
                    return
                if submitted(guild, channel.id):
                    await interaction.followup.send("An application has already been submitted in this ticket.", ephemeral=True)
                    return
                form = FORMS[self.role_key]
                embed = discord.Embed(title="Ticket application • " + form["label"],
                    description=f"Applicant: <@{self.applicant_id}>\nWebsite unavailable — alternative Roblox community application.\nHuman review required.",
                    color=app.RYANAIR_BLUE, timestamp=app.now())
                for (label, _), field in zip(form["questions"], self.questions):
                    embed.add_field(name=label, value=field.value.strip() or "No answer", inline=False)
                embed.set_footer(text="Ryanair Virtual • Careers")
                app.apply_configured_banner(embed, guild, "applications")
                try:
                    message = await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                except (discord.Forbidden, discord.HTTPException):
                    await interaction.followup.send("I couldn't submit the application. Please tell your support agent.", ephemeral=True)
                    return
                app.branding_config[str(guild.id)]["_ticket_applications_v1"][str(channel.id)] = {
                    "message_id": message.id, "applicant_id": self.applicant_id, "role": self.role_key}
                app.save_data()
                await interaction.followup.send("Application submitted in your careers ticket. Recruitment staff will review it manually.", ephemeral=True)

    class TicketApplicationView(discord.ui.View):
        def __init__(self, guild_id, channel_id, applicant_id, role_key):
            super().__init__(timeout=900)
            self.guild_id = guild_id
            self.channel_id = channel_id
            self.applicant_id = applicant_id
            self.role_key = role_key

        @discord.ui.button(label="Open application", style=discord.ButtonStyle.primary, emoji="📝")
        async def open_form(self, interaction, button):
            guild = app.bot.get_guild(self.guild_id)
            if interaction.user.id != self.applicant_id or not current_ticket(guild, self.channel_id, self.applicant_id):
                await interaction.response.send_message("This form is no longer available for this ticket.", ephemeral=True)
                return
            if submitted(guild, self.channel_id):
                await interaction.response.send_message("An application has already been submitted.", ephemeral=True)
                return
            await interaction.response.send_modal(TicketApplicationModal(self.guild_id, self.channel_id, self.applicant_id, self.role_key))

    @app_commands.command(name="apply", description="Open the website, or issue a fallback form in a careers ticket")
    @app_commands.describe(role="Roblox community department for the ticket form", website_unavailable="Confirm the applicant cannot use the website")
    @app_commands.choices(role=[app_commands.Choice(name=form["label"], value=key) for key, form in FORMS.items()])
    async def apply_cmd(interaction: discord.Interaction, role: app_commands.Choice[str] | None = None, website_unavailable: bool = False):
        guild = interaction.guild
        channel = interaction.channel
        if not role or not website_unavailable or not can_issue(interaction):
            await interaction.response.send_message(website_message(guild), ephemeral=True)
            return
        applicant_id = app.get_user_id_from_channel(channel.id)
        if not applicant_id or not current_ticket(guild, channel.id, applicant_id):
            await interaction.response.send_message("Fallback applications are only available inside Career Enquiries tickets.", ephemeral=True)
            return
        if submitted(guild, channel.id):
            await interaction.response.send_message("This ticket already has a submitted application.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        applicant = guild.get_member(applicant_id)
        if not applicant:
            await interaction.followup.send("The applicant is no longer in the server.", ephemeral=True)
            return
        try:
            await applicant.send(
                "Your support agent has enabled a ticket-only Roblox community application because you cannot access the website. "
                "Complete the form within 15 minutes. Do not include real names, contact details, passwords, or other private information. "
                "Your answers will be sent to your existing careers support ticket for human review.",
                view=TicketApplicationView(guild.id, channel.id, applicant_id, role.value),
                allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            await interaction.followup.send("I couldn't DM the applicant. Ask them to enable messages from the server, then retry.", ephemeral=True)
            return
        await interaction.followup.send("Fallback form sent privately to the applicant. No automatic grades or roles will be assigned.", ephemeral=True)

    @app_commands.command(name="application", description="Find the Ryanair community application website")
    async def application_cmd(interaction: discord.Interaction):
        await interaction.response.send_message(website_message(interaction.guild), ephemeral=True)

    app.tree.add_command(apply_cmd, guild=guild_obj, override=True)
    app.tree.add_command(application_cmd, guild=guild_obj, override=True)
    print("APPLICATIONS READY: website-first, staff-issued careers ticket fallback, manual review.", flush=True)

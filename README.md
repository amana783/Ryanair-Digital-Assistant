# Ryanair Digital Assistant 2026

Discord operations for the Ryanair Virtual Roblox community. This is an independent virtual airline bot, not an official airline service.

## Server setup

Use `/setup server` as the actual owner of the configured Discord server to preview the new layout. No edits happen during preview.

**Warning:** `/setup server confirm:REBUILD` permanently replaces the server's old channels, including their messages and threads. The bot first DMs a structure-only JSON backup and stages the new layout. The backup cannot recover message history, original channel IDs, or member-specific permission overrides. Old channels are not deleted if staging fails. Check the summary for partial failures.

`/setup export` produces a structure-only backup without making changes.

The layout uses the accessible Ryanair reference channels (Verification, Information, Notices, Public and Community) plus a proposed Staff Hub, Management, Flight Operations, Recruitment & Training, Customer Support, Support Tickets, Development Team, Logs, and Support category. The private reference role list was not accessible: these ranks come from this repository's existing role model with verification and operational additions, not an exact copy. Existing roles and emojis are retained; expected roles are configured in navy and yellow. Generic original emoji art is created where missing, while supplied custom logo emojis are preserved or use Unicode fallbacks.

The bot publishes the rules, verification, travel and support embeds and links the new channel IDs to the existing ticket/flight/log systems. Community servers use announcement channels where supported.

## Deployment

- Python 3.10+ and discord.py 2.4+; install with `pip install -r requirements.txt`.
- Railway process: `python launcher.py`.
- Set `DISCORD_TOKEN` and `GUILD_ID` to the new bot and its **target** server. See `.env.example`.
- Add optional `AUTOMATION_TOKEN`, `RYANAIR_FLIGHT_TOKEN` and `GROQ_API_KEY` if those systems are desired. Existing flight token environment names remain supported for migration.
- Update any former Jet2 environment variables to the RYANAIR names. Configure banner and website/Roblox group links if wanted; they are not copied from the reference guild.
- The bot needs Manage Channels, Manage Roles, View Audit Log, and relevant messaging/moderation permissions. Community setup additionally needs Manage Server; uploading emoji needs Create/Manage Expressions. Put its role above the managed ranks. Do not give ordinary users Administrator or blanket bot credentials.
- Keep secrets in Railway Variables, never in Git. Persistent data is stored in data.json; mount durable storage for production, and keep backups.

Use a disposable test guild first. This branch was checked with Python syntax compilation and offline tests; no live Discord login or channel deletion was performed.

## Commands

`/setup server` — owner-only preview/rebuild.  
`/setup export` — owner-only structure backup.  
`/channel annoucments` — refresh permanent channel embeds (legacy spelling retained).  
`/commands` — command help.  
`/ping` — connectivity check.

## Windows local hosting

Download/extract this branch's ZIP, install Python 3.10+ if needed, then double-click `Start-Ryanair.cmd`. The launcher creates a virtual environment and installs dependencies automatically. Enter your server ID and paste the Discord bot token into its **hidden local prompt**, not a chat or GitHub file. Saving the token is optional; if you choose yes, Windows DPAPI encrypts it for your current user. The launcher keeps local bot data and the optional encrypted configuration under `%LOCALAPPDATA%\RyanairVirtualBot`, separate from the repository. Keep the console open to keep the bot online. To forget saved configuration, run `py -3 start_windows.py --reset` from the extracted folder. The Windows-specific startup and encryption flow requires a real Windows test.

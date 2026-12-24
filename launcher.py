import asyncio
import importlib
import math
import os
import traceback

import discord

print("RYANAIR LAUNCHER v9 — guarded state, isolated modules and primary supervision", flush=True)


def _normalise_numeric_env(name: str, default: str | None = None) -> None:
    """Prevent placeholder text in Railway numeric variables from crashing import."""
    value = os.getenv(name)

    if value is None or not value.strip():
        if default is not None:
            os.environ[name] = default
            print(f"CONFIG WARNING — {name} was missing; using {default}.", flush=True)
        return

    try:
        int(value.strip())
    except (TypeError, ValueError):
        replacement = default if default is not None else "0"
        os.environ[name] = replacement
        print(
            f"CONFIG WARNING — {name} was not a numeric Discord ID/value; "
            f"using {replacement} so the bots can start.",
            flush=True,
        )


_numeric_defaults = {
    "GUILD_ID": "0",
    "TICKET_CATEGORY_ID": "0",
    "LOG_CHANNEL_ID": "0",
    "ANNOUNCEMENT_CHANNEL_ID": "0",
    "FLIGHT_EVENT_DURATION_MINUTES": "120",
    "RYAN_USER_ID": "0",
    "RYLAN_USER_ID": "0",
    "ANTI_RAID_TIMEOUT_DAYS": "28",
}

for _name, _default in _numeric_defaults.items():
    _normalise_numeric_env(_name, _default)

if os.getenv("DEPARTURES_CHANNEL_ID"):
    _normalise_numeric_env("DEPARTURES_CHANNEL_ID", "0")

import bot as app

# Restore persisted state before Discord dispatches its concurrent ready listeners.
# Reconnects must not replace current in-memory ticket or panel state.
_original_load_data = app.load_data
_state_loaded = False


def load_data_once():
    global _state_loaded
    if _state_loaded:
        return
    _original_load_data()
    _state_loaded = True
    print("STATE READY — saved state loaded once for this process.", flush=True)


app.load_data = load_data_once

# Discord allows a maximum of 100 guild slash commands. The current bot had
# already filled all 100 slots, which prevented essential commands such as
# /ping from being registered. Retire the old diagnostic /unconnected command
# and reserve its slot for a direct health-check command.
app.tree.remove_command("unconnected", guild=discord.Object(id=app.GUILD_ID))
app.tree.remove_command("unconnected")

@app.tree.command(
    name="ping",
    description="Check that the Ryanair Digital Assistant is responding.",
    guild=discord.Object(id=app.GUILD_ID),
)
async def ping_command(interaction: discord.Interaction):
    latency = app.bot.latency
    latency_text = f"{round(latency * 1000)}ms" if math.isfinite(latency) else "measuring latency"
    await interaction.response.send_message(
        f"🏓 Pong! Ryanair Digital Assistant is online. `{latency_text}`",
        ephemeral=True,
    )

print("COMMAND CAPACITY FIX: /unconnected retired; /ping reserved in the 100-command guild slot.", flush=True)

# Load critical command fixes independently of the larger runtime chain. This
# guarantees the current slash-command tree exists before the bot connects even
# if a later server integration has an error.
for module_name in ("command_slot_swap", "channel_announcements", "bot_quality", "slash_command_repair"):
    try:
        module = importlib.import_module(module_name)
        module.setup(app)
        print(f"STARTUP MODULE READY — {module_name}", flush=True)
    except Exception as exc:
        print(f"STARTUP MODULE ERROR — {module_name}: {type(exc).__name__}", flush=True)
        traceback.print_exc()

# Apply the live Ryanair-only hierarchy and branding before commands are used.
try:
    import ryanair_runtime
    ryanair_runtime.setup(app)
    print("Ryanair role hierarchy and branding ready.", flush=True)
except Exception as exc:
    print(f"RYANAIR RUNTIME ERROR — {type(exc).__name__}: {exc}", flush=True)
    traceback.print_exc()

# Load Ryanair Music, then install the direct message-command bridge. The bridge
# makes !acceptmusicrules / !music / !commands work even with bot.py's custom
# on_message handler.
try:
    import music_system
    music_manager = music_system.setup(app.bot, app.groq_client)

    import music_prefix_bridge
    music_prefix_bridge.setup(app.bot, music_manager)

    print("Ryanair Music ready.", flush=True)
except Exception as exc:
    print(f"RYANAIR MUSIC ERROR — {type(exc).__name__}: {exc}", flush=True)
    traceback.print_exc()


async def start_client(label: str, client: discord.Client, token: str) -> None:
    """Start one Discord client without allowing it to cancel the others."""
    try:
        print(f"Starting {label}...", flush=True)
        await client.start(token, reconnect=True)
    except discord.LoginFailure:
        print(f"STARTUP ERROR — {label}: Discord rejected this bot token.", flush=True)
    except discord.PrivilegedIntentsRequired as error:
        print(f"STARTUP ERROR — {label}: privileged intents are disabled: {error}", flush=True)
    except asyncio.CancelledError:
        raise
    except Exception as error:
        print(f"STARTUP ERROR — {label}: {type(error).__name__}: {error}", flush=True)
        traceback.print_exc()


async def main() -> None:
    if not app.GUILD_ID:
        raise RuntimeError("GUILD_ID must be the target Discord server ID.")
    if not app.TOKEN:
        raise RuntimeError("DISCORD_TOKEN is missing from Railway variables.")

    # Fail closed if persisted state cannot be read; never start with empty state
    # and overwrite existing ticket or configuration records.
    load_data_once()

    configured_clients = [("Ryanair primary bot", app.bot, app.TOKEN)]

    if app.AUTOMATION_TOKEN:
        if app.AUTOMATION_TOKEN == app.TOKEN:
            print("AUTOMATION_TOKEN matches DISCORD_TOKEN; duplicate login skipped.", flush=True)
        else:
            configured_clients.append(("Ryanair automation bot", app.auto_bot, app.AUTOMATION_TOKEN))
    else:
        print("AUTOMATION_TOKEN is missing; Ryanair automation bot skipped.", flush=True)

    if app.RYANAIR_FLIGHT_TOKEN:
        if app.RYANAIR_FLIGHT_TOKEN in {app.TOKEN, app.AUTOMATION_TOKEN}:
            print("RYANAIR_FLIGHT_TOKEN matches another token; duplicate login skipped.", flush=True)
        else:
            configured_clients.append(("Ryanair flight bot", app.ryanair_flight_bot, app.RYANAIR_FLIGHT_TOKEN))
    else:
        print("RYANAIR_FLIGHT_TOKEN is missing; Ryanair flight bot skipped.", flush=True)

    tasks = [
        asyncio.create_task(start_client(label, client, token), name=label)
        for label, client, token in configured_clients
    ]

    # The host must not report a healthy process when only optional clients survive.
    # Discord.py handles ordinary network reconnects; a stopped primary is terminal.
    try:
        await tasks[0]
    finally:
        for task in tasks[1:]:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks[1:], return_exceptions=True)
        for _, client, _ in configured_clients:
            if not client.is_closed():
                try:
                    await client.close()
                except Exception as exc:
                    print(f"CLIENT CLOSE WARNING — {type(exc).__name__}", flush=True)
    raise RuntimeError("Ryanair primary Discord client stopped; host restart required.")


if __name__ == "__main__":
    asyncio.run(main())

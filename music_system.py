import asyncio
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
import os

import discord
from discord.ext import commands
import imageio_ffmpeg


RYANAIR_BLUE = 0x073590
ACCEPTANCE_FILE = Path("music_acceptance.json")
MAX_TRACK_SECONDS = 15 * 60
MAX_QUEUE_SIZE = 25
SEARCH_RESULTS = 5

MUSIC_RULES = (
    "1. Join a voice channel before using the music player.\n"
    "2. Only family-friendly audio reviewed and approved by the server owner is allowed.\n"
    "3. Only files from the authorized local music library may be played.\n"
    "4. Do not spam or disrupt the voice channel."
)
MUSIC_DIR = Path(os.getenv("MUSIC_LIBRARY_DIR", "music_library"))
AUDIO_EXTENSIONS = {".mp3", ".wav", ".ogg", ".flac", ".m4a", ".opus", ".aac"}

def _approved_tracks():
    # Owner-managed local manifest, never a URL or user-supplied file path.
    root = MUSIC_DIR.resolve()
    try:
        entries = json.loads((root / "approved.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    results = []
    if not isinstance(entries, list):
        return results
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("authorized") is not True or entry.get("family_friendly") is not True:
            continue
        name = entry.get("file")
        if not isinstance(name, str) or Path(name).name != name or Path(name).suffix.lower() not in AUDIO_EXTENSIONS:
            continue
        candidate = root / name
        try:
            if candidate.is_symlink() or not candidate.is_file() or candidate.resolve().parent != root:
                continue
            duration = int(entry.get("duration", 0))
        except (OSError, TypeError, ValueError):
            continue
        if not 0 < duration <= MAX_TRACK_SECONDS:
            continue
        results.append({"file": name, "path": str(candidate.resolve()), "title": str(entry.get("title") or candidate.stem)[:100],
            "artist": str(entry.get("artist") or "Approved library")[:80], "duration": duration})
    return results


def _load_acceptance() -> dict[str, str]:
    try:
        raw = json.loads(ACCEPTANCE_FILE.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): str(v) for k, v in raw.items()}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return {}


def _save_acceptance(data: dict[str, str]) -> None:
    try:
        ACCEPTANCE_FILE.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    except OSError as exc:
        print(f"MUSIC WARNING — could not save acceptance data: {exc}", flush=True)


def _format_duration(seconds: Optional[int]) -> str:
    if not seconds:
        return "Unknown length"
    minutes, sec = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{sec:02d}" if hours else f"{minutes}:{sec:02d}"


def _clean_title(value: str) -> str:
    value = re.sub(
        r"\s*[\[(].*?(official|lyrics?|audio|video|visuali[sz]er).*?[\])]+\s*",
        " ", value, flags=re.I,
    )
    return re.sub(r"\s+", " ", value).strip(" -–—|")[:200]


@dataclass
class Track:
    title: str
    webpage_url: str
    duration: Optional[int]
    uploader: str
    requester_id: int
    requester_name: str
    artist: str = ""
    song_title: str = ""


@dataclass
class SearchItem:
    title: str
    webpage_url: str
    duration: Optional[int]
    uploader: str


class MusicManager:
    def __init__(self, bot: commands.Bot, groq_client: Any = None):
        self.bot = bot
        self.groq_client = groq_client
        self.accepted = _load_acceptance()
        self.queues: dict[int, list[Track]] = {}
        self.current: dict[int, Track] = {}
        self.locks: dict[int, asyncio.Lock] = {}
        self.ffmpeg_executable = imageio_ffmpeg.get_ffmpeg_exe()

    def has_accepted(self, user_id: int) -> bool:
        return str(user_id) in self.accepted

    def accept(self, user_id: int) -> None:
        self.accepted[str(user_id)] = datetime.now(timezone.utc).isoformat()
        _save_acceptance(self.accepted)

    def _lock(self, guild_id: int) -> asyncio.Lock:
        if guild_id not in self.locks:
            self.locks[guild_id] = asyncio.Lock()
        return self.locks[guild_id]

    async def ensure_voice(self, guild: discord.Guild, user: discord.Member):
        if not user.voice or not user.voice.channel:
            return None, "Join a voice channel first."
        target = user.voice.channel
        if not isinstance(target, discord.VoiceChannel):
            return None, "Join a regular voice channel, not a stage."
        async with self._lock(guild.id):
            voice = guild.voice_client
            try:
                perms = target.permissions_for(guild.me)
                if not perms.connect or not perms.speak:
                    return None, "I need Connect and Speak permissions in that voice channel."
                if voice and voice.is_connected():
                    if voice.channel.id != target.id:
                        if voice.is_playing() or voice.is_paused():
                            return None, f"Music is already active in {voice.channel.name}."
                        await voice.move_to(target)
                else:
                    if voice:
                        await voice.disconnect(force=True)
                    voice = await target.connect(self_deaf=True, timeout=20, reconnect=True)
                print(f"MUSIC VOICE CONNECTED guild={guild.id}", flush=True)
                return voice, None
            except Exception as exc:
                detail = str(exc).lower()
                reason = "Voice connection failed. Please try again."
                if "davey" in detail or "pynacl" in detail:
                    reason = "The host is missing a Discord voice dependency."
                elif isinstance(exc, discord.Forbidden):
                    reason = "I do not have permission to join this channel."
                elif isinstance(exc, asyncio.TimeoutError):
                    reason = "Discord voice connection timed out."
                print(f"MUSIC VOICE ERROR type={type(exc).__name__} dependency={'davey' if 'davey' in detail else 'pynacl' if 'pynacl' in detail else 'unknown'}", flush=True)
                return None, reason

    async def search(self, query: str) -> list[SearchItem]:
        q = query.strip().casefold()
        if not q or "://" in q:
            return []
        tracks = _approved_tracks()
        return [SearchItem(t["title"], t["file"], t["duration"], t["artist"]) for t in tracks
                if all(word in (t["title"] + " " + t["artist"] + " " + t["file"]).casefold() for word in q.split())][:SEARCH_RESULTS]

    async def prepare_and_enqueue(self, guild, member, item: SearchItem):
        if not self.has_accepted(member.id):
            return False, "Accept the music rules first."
        data = next((t for t in _approved_tracks() if t["file"] == item.webpage_url), None)
        if not data:
            return False, "That track is not in the approved local library."
        voice, error = await self.ensure_voice(guild, member)
        if error or not voice:
            return False, error or "Could not connect."
        track = Track(data["title"], data["file"], data["duration"], data["artist"], member.id, member.display_name)
        async with self._lock(guild.id):
            queue = self.queues.setdefault(guild.id, [])
            if len(queue) >= MAX_QUEUE_SIZE:
                return False, "The music queue is full."
            queue.append(track)
            if not voice.is_playing() and not voice.is_paused() and guild.id not in self.current:
                await self._play_next(guild.id)
                if guild.id not in self.current:
                    return False, "The approved audio could not start. Check the hosting console."
                return True, f"✅ Now playing: **{track.title}**."
            return True, f"✅ Added **{track.title}** to the queue."

    async def _resolve_audio_url(self, filename: str):
        data = next((t for t in _approved_tracks() if t["file"] == filename), None)
        if not data:
            raise ValueError("Track is no longer approved.")
        return data["path"]

    async def _play_next(self, guild_id: int):
        guild = self.bot.get_guild(guild_id)
        if not guild:
            self.current.pop(guild_id, None)
            return
        voice = guild.voice_client
        if not voice or not voice.is_connected():
            self.current.pop(guild_id, None)
            return
        queue = self.queues.setdefault(guild_id, [])
        if not queue:
            self.current.pop(guild_id, None)
            return

        track = queue.pop(0)
        self.current[guild_id] = track
        try:
            audio_url = await self._resolve_audio_url(track.webpage_url)
            source = discord.PCMVolumeTransformer(
                discord.FFmpegPCMAudio(
                    audio_url,
                    executable=self.ffmpeg_executable,
                    before_options="-protocol_whitelist file,pipe",
                    options=f"-vn -t {min(track.duration or MAX_TRACK_SECONDS, MAX_TRACK_SECONDS)}",
                ),
                volume=0.45,
            )
            def _after(error):
                if error:
                    print(f"MUSIC playback error in guild {guild_id}: {error}", flush=True)
                asyncio.run_coroutine_threadsafe(self._track_finished(guild_id), self.bot.loop)
            voice.play(source, after=_after)
        except Exception as exc:
            print(f"MUSIC could not start track {track.title}: {type(exc).__name__}: {exc}", flush=True)
            self.current.pop(guild_id, None)
            await self._play_next(guild_id)

    async def _track_finished(self, guild_id: int):
        self.current.pop(guild_id, None)
        await self._play_next(guild_id)

    async def pause_resume(self, guild, member):
        voice, error = await self.ensure_voice(guild, member)
        if error or not voice:
            return error or "Voice connection unavailable."
        if voice.is_paused():
            voice.resume()
            return "▶️ Music resumed."
        if voice.is_playing():
            voice.pause()
            return "⏸️ Music paused."
        return "Nothing is currently playing."

    async def skip(self, guild, member):
        voice, error = await self.ensure_voice(guild, member)
        if error or not voice:
            return error or "Voice connection unavailable."
        if voice.is_playing() or voice.is_paused():
            voice.stop()
            return "⏭️ Skipped the current song."
        return "Nothing is currently playing."

    async def stop(self, guild, member):
        voice = guild.voice_client
        if not member.voice or not member.voice.channel:
            return "You must be in a voice channel to control the music player."
        if not voice or not voice.is_connected():
            return "I am not connected to a voice channel."
        if voice.channel.id != member.voice.channel.id:
            return f"You must be in **{voice.channel.name}** to control this player."
        self.queues[guild.id] = []
        self.current.pop(guild.id, None)
        if voice.is_playing() or voice.is_paused():
            voice.stop()
        await voice.disconnect(force=True)
        return "⏹️ Queue cleared and I left the voice channel."

    def queue_text(self, guild_id: int):
        lines = []
        current = self.current.get(guild_id)
        if current:
            lines.append(f"**Now playing:** {current.title} — requested by {current.requester_name}")
        queue = self.queues.get(guild_id, [])
        if queue:
            lines.append("\n**Up next:**")
            for index, track in enumerate(queue[:10], 1):
                lines.append(f"`{index}.` {track.title} • {_format_duration(track.duration)} • {track.requester_name}")
            if len(queue) > 10:
                lines.append(f"…and {len(queue) - 10} more.")
        return "\n".join(lines) if lines else "The music queue is empty."


class AcceptMusicRulesView(discord.ui.View):
    def __init__(self, manager, owner_id):
        super().__init__(timeout=300)
        self.manager = manager
        self.owner_id = owner_id

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("This rules panel belongs to another user.")
            return False
        return True

    @discord.ui.button(label="I Accept the Music Rules", style=discord.ButtonStyle.success, emoji="✅")
    async def accept(self, interaction, button):
        self.manager.accept(interaction.user.id)
        button.disabled = True
        button.label = "Rules Accepted"
        await interaction.response.edit_message(view=self)
        await interaction.followup.send(
            "✅ Music access enabled. Join a voice channel and use `!music` in the server to open your private player panel."
        )
        self.stop()


class SongSearchModal(discord.ui.Modal, title="Choose music"):
    query = discord.ui.TextInput(
        label="Search approved music library",
        placeholder="Title or artist",
        min_length=2,
        max_length=180,
    )

    def __init__(self, manager, owner_id, guild_id):
        super().__init__(timeout=180)
        self.manager = manager
        self.owner_id = owner_id
        self.guild_id = guild_id

    async def on_submit(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("This music panel is not yours.")
            return
        guild = self.manager.bot.get_guild(self.guild_id)
        member = guild.get_member(interaction.user.id) if guild else None
        if not guild or not member or not member.voice or not member.voice.channel:
            await interaction.response.send_message("Join a voice channel before choosing music.")
            return

        await interaction.response.send_message("🔎 Searching the approved audio library…")
        try:
            results = await self.manager.search(str(self.query))
        except Exception as exc:
            await interaction.followup.send(f"❌ Search failed: {exc}")
            return
        if not results:
            await interaction.followup.send(
                "No approved local tracks match. The server owner needs to add authorized audio to the library."
            )
            return

        embed = discord.Embed(
            title="🎵 Select a song",
            description="Choose a reviewed track from the owner's approved local library.",
            color=RYANAIR_BLUE,
        )
        for index, result in enumerate(results, 1):
            embed.add_field(
                name=f"{index}. {result.title[:85]}",
                value=f"{result.uploader} • {_format_duration(result.duration)}",
                inline=False,
            )
        await interaction.followup.send(
            embed=embed,
            view=SongResultView(self.manager, self.owner_id, self.guild_id, results),
        )


class SongSelect(discord.ui.Select):
    def __init__(self, manager, owner_id, guild_id, results):
        self.manager = manager
        self.owner_id = owner_id
        self.guild_id = guild_id
        self.results = results
        options = [
            discord.SelectOption(
                label=result.title[:100],
                description=f"{result.uploader[:70]} • {_format_duration(result.duration)}"[:100],
                value=str(index), emoji="🎵",
            )
            for index, result in enumerate(results)
        ]
        super().__init__(placeholder="Select an approved song", min_values=1, max_values=1, options=options)

    async def callback(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("This music selection belongs to another user.")
            return
        guild = self.manager.bot.get_guild(self.guild_id)
        member = guild.get_member(interaction.user.id) if guild else None
        if not guild or not member:
            await interaction.response.send_message("I can no longer find you in that server.")
            return
        if not member.voice or not member.voice.channel:
            await interaction.response.send_message("Join a voice channel before adding music.")
            return

        selected = self.results[int(self.values[0])]
        await interaction.response.send_message(f"Checking library approval for **{selected.title}**…")
        ok, message = await self.manager.prepare_and_enqueue(guild, member, selected)
        await interaction.followup.send(message)
        if ok:
            self.disabled = True
            try:
                await interaction.message.edit(view=self.view)
            except Exception:
                pass


class SongResultView(discord.ui.View):
    def __init__(self, manager, owner_id, guild_id, results):
        super().__init__(timeout=300)
        self.add_item(SongSelect(manager, owner_id, guild_id, results))


class MusicPanelView(discord.ui.View):
    def __init__(self, manager, owner_id, guild_id):
        super().__init__(timeout=1800)
        self.manager = manager
        self.owner_id = owner_id
        self.guild_id = guild_id

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("This private music panel is not yours.")
            return False
        return True

    def _guild_member(self, user_id):
        guild = self.manager.bot.get_guild(self.guild_id)
        return (guild, guild.get_member(user_id)) if guild else (None, None)

    @discord.ui.button(label="Choose Music", style=discord.ButtonStyle.primary, emoji="🎵", row=0)
    async def choose(self, interaction, button):
        guild, member = self._guild_member(interaction.user.id)
        if not guild or not member:
            await interaction.response.send_message("I can no longer find you in that server.")
            return
        if not member.voice or not member.voice.channel:
            await interaction.response.send_message("Join a voice channel before choosing music.")
            return
        await interaction.response.send_modal(SongSearchModal(self.manager, self.owner_id, self.guild_id))

    @discord.ui.button(label="Join Voice", style=discord.ButtonStyle.success, emoji="🔊", row=1)
    async def join_voice(self, interaction, button):
        guild, member = self._guild_member(interaction.user.id)
        if not guild or not member or not self.manager.has_accepted(member.id):
            await interaction.response.send_message("Accept the music rules and join a voice channel first.")
            return
        await interaction.response.defer(thinking=True)
        voice, error = await self.manager.ensure_voice(guild, member)
        await interaction.followup.send(error or "✅ Connected to your voice channel. Choose a track from the approved library.")

    @discord.ui.button(label="Pause / Resume", style=discord.ButtonStyle.secondary, emoji="⏯️", row=0)
    async def pause_resume(self, interaction, button):
        guild, member = self._guild_member(interaction.user.id)
        if not guild or not member:
            await interaction.response.send_message("I can no longer find you in that server.")
            return
        await interaction.response.send_message(await self.manager.pause_resume(guild, member))

    @discord.ui.button(label="Skip", style=discord.ButtonStyle.secondary, emoji="⏭️", row=0)
    async def skip(self, interaction, button):
        guild, member = self._guild_member(interaction.user.id)
        if not guild or not member:
            await interaction.response.send_message("I can no longer find you in that server.")
            return
        await interaction.response.send_message(await self.manager.skip(guild, member))

    @discord.ui.button(label="Queue", style=discord.ButtonStyle.secondary, emoji="📜", row=1)
    async def queue(self, interaction, button):
        await interaction.response.send_message(self.manager.queue_text(self.guild_id))

    @discord.ui.button(label="Stop & Leave", style=discord.ButtonStyle.danger, emoji="⏹️", row=1)
    async def stop(self, interaction, button):
        guild, member = self._guild_member(interaction.user.id)
        if not guild or not member:
            await interaction.response.send_message("I can no longer find you in that server.")
            return
        await interaction.response.send_message(await self.manager.stop(guild, member))


async def _delete_command_message(ctx):
    try:
        await ctx.message.delete()
    except (discord.Forbidden, discord.NotFound, discord.HTTPException):
        pass


def setup(bot: commands.Bot, groq_client: Any = None):
    existing = getattr(bot, "_ryanair_music_manager", None)
    if existing:
        return existing

    manager = MusicManager(bot, groq_client)
    bot._ryanair_music_manager = manager

    @bot.command(name="acceptmusicrules")
    @commands.guild_only()
    async def accept_music_rules(ctx):
        await _delete_command_message(ctx)
        if manager.has_accepted(ctx.author.id):
            try:
                await ctx.author.send(
                    "✅ You have already accepted the music rules. Join a voice channel and use `!music` in the server."
                )
            except discord.Forbidden:
                await ctx.send("You already have music access, but I could not DM you.", delete_after=8)
            return

        embed = discord.Embed(
            title="🎵 Music Player Rules",
            description=f"{MUSIC_RULES}\n\nPress **I Accept the Music Rules** below to unlock the player.",
            color=RYANAIR_BLUE,
        )
        embed.set_footer(text="Music access is optional and unverified tracks are blocked.")
        try:
            await ctx.author.send(embed=embed, view=AcceptMusicRulesView(manager, ctx.author.id))
        except discord.Forbidden:
            await ctx.send(
                f"{ctx.author.mention}, enable DMs from this server, then run `!acceptmusicrules` again.",
                delete_after=10,
            )

    @bot.command(name="music")
    @commands.guild_only()
    async def music_panel(ctx):
        await _delete_command_message(ctx)
        if not manager.has_accepted(ctx.author.id):
            try:
                await ctx.author.send("❌ You do not have music access yet. Run `!acceptmusicrules` in the server first.")
            except discord.Forbidden:
                await ctx.send(f"{ctx.author.mention}, run `!acceptmusicrules` first and enable DMs.", delete_after=10)
            return
        if not isinstance(ctx.author, discord.Member) or not ctx.author.voice or not ctx.author.voice.channel:
            try:
                await ctx.author.send("❌ Join a voice channel first, then run `!music` again.")
            except discord.Forbidden:
                await ctx.send(f"{ctx.author.mention}, join a voice channel first.", delete_after=8)
            return

        embed = discord.Embed(
            title="🎵 Private Music Player",
            description=(
                f"Server: **{ctx.guild.name}**\nVoice channel: **{ctx.author.voice.channel.name}**\n\n"
                "Use the controls below to choose and control music. Every selected song is checked before playback."
            ),
            color=RYANAIR_BLUE,
        )
        embed.add_field(
            name="🛡️ Safety",
            value="Only locally stored, owner-approved family-friendly tracks are available.",
            inline=False,
        )
        try:
            await ctx.author.send(embed=embed, view=MusicPanelView(manager, ctx.author.id, ctx.guild.id))
        except discord.Forbidden:
            await ctx.send(
                f"{ctx.author.mention}, I need permission to DM you for the private music panel.",
                delete_after=10,
            )

    @bot.command(name="commands")
    async def prefix_commands(ctx):
        embed = discord.Embed(
            title="⌨️ Text Commands",
            description="These commands do not use Discord slash-command slots.",
            color=RYANAIR_BLUE,
        )
        embed.add_field(
            name="🎵 Music",
            value=(
                "`!acceptmusicrules` — read and accept the music rules\n"
                "`!music` — open your private music control panel (you must be in VC)\n"
                "`!commands` — show this command list"
            ), inline=False,
        )
        embed.add_field(
            name="🛡️ Music safety",
            value="Songs are verified before playback. Tracks that cannot be safely verified are rejected.",
            inline=False,
        )
        try:
            await ctx.author.send(embed=embed)
            if ctx.guild:
                await _delete_command_message(ctx)
        except discord.Forbidden:
            await ctx.send(embed=embed, delete_after=20 if ctx.guild else None)

    print("Music system loaded: !acceptmusicrules, !music, !commands", flush=True)
    return manager

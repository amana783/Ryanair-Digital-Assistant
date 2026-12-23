"""Local, Windows-only launcher. No token is written into the Git repository."""
from __future__ import annotations
import base64
import ctypes
from ctypes import wintypes
import getpass
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import venv

PROJECT = Path(__file__).resolve().parent
STATE = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "RyanairVirtualBot"
CONFIG = STATE / "local-config.json"


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def dpapi(data: bytes, *, decrypt=False) -> bytes:
    """Windows per-user encryption; no plaintext token is persisted."""
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = Blob()
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p if decrypt else wintypes.LPCWSTR,
                   ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                   wintypes.DWORD, ctypes.POINTER(Blob)]
    fn.restype = wintypes.BOOL
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        kernel.LocalFree(ctypes.cast(output.data, ctypes.c_void_p))


def load_config():
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def save_config(config):
    temporary = CONFIG.with_suffix(".tmp")
    temporary.write_text(json.dumps(config, indent=2), encoding="utf-8")
    temporary.replace(CONFIG)


def configure(config):
    guild = str(config.get("guild_id", "")).strip()
    while not (guild.isdecimal() and 17 <= len(guild) <= 20):
        guild = input("Discord server ID (right-click your server > Copy Server ID): ").strip()
    config["guild_id"] = guild
    token = ""
    if config.get("encrypted_token"):
        try:
            token = dpapi(base64.b64decode(config["encrypted_token"]), decrypt=True).decode("utf-8")
        except (OSError, ValueError):
            print("Saved credentials could not be unlocked. Please enter the bot token again.")
    if not token:
        while not token:
            token = getpass.getpass("Discord bot token (hidden, never printed): ").strip()
        if input("Save the token encrypted for this Windows user? [y/N]: ").strip().casefold() in {"y", "yes"}:
            config["encrypted_token"] = base64.b64encode(dpapi(token.encode("utf-8"))).decode("ascii")
        else:
            config.pop("encrypted_token", None)
    save_config(config)
    return guild, token


def prepare_environment():
    virtual_env = STATE / "venv"
    python = virtual_env / "Scripts" / "python.exe"
    if not python.exists():
        print("Creating Python environment (first launch only)...")
        venv.EnvBuilder(with_pip=True).create(virtual_env)
    requirements = PROJECT / "requirements.txt"
    fingerprint = hashlib.sha256(requirements.read_bytes()).hexdigest()
    marker = virtual_env / "installed-requirements.sha256"
    if not marker.exists() or marker.read_text().strip() != fingerprint:
        print("Installing bot dependencies...")
        subprocess.run([str(python), "-m", "pip", "install", "-r", str(requirements)],
                       check=True, cwd=STATE)
        marker.write_text(fingerprint)
    return python


def main():
    if os.name != "nt":
        raise SystemExit("Use Start-Ryanair.cmd on Windows.")
    if sys.version_info < (3, 10):
        raise SystemExit("Python 3.10 or newer is required.")
    if not sys.stdin.isatty():
        raise SystemExit("Open Start-Ryanair.cmd in a Windows console for hidden token entry.")
    STATE.mkdir(parents=True, exist_ok=True)
    config = load_config()
    if "--reset" in sys.argv:
        if input("Forget the saved server ID and token? [y/N]: ").strip().casefold() in {"y", "yes"}:
            config = {}
            save_config(config)
        else:
            return
    python = prepare_environment()
    guild, token = configure(config)
    env = os.environ.copy()
    env.update(DISCORD_TOKEN=token, GUILD_ID=guild, TICKET_CATEGORY_ID="0",
               LOG_CHANNEL_ID="0", ANNOUNCEMENT_CHANNEL_ID="0", DEPARTURES_CHANNEL_ID="0")
    print("Starting Ryanair Digital Assistant. Keep this window open. Use Ctrl+C to stop.")
    try:
        code = subprocess.call([str(python), str(PROJECT / "launcher.py")], cwd=STATE, env=env)
        if code:
            print("Bot stopped with exit code", code, ". Review the error above and do not share tokens.")
    finally:
        env.pop("DISCORD_TOKEN", None)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nBot stopped.")
    except (OSError, subprocess.SubprocessError):
        print("Setup or startup failed. Check the console output, Python installation and internet connection.")
        sys.exit(1)

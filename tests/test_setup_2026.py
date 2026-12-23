import ast
import asyncio
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

ROOT = pathlib.Path(__file__).resolve().parents[1]

class Group:
    def __init__(self, **kwargs):
        self.commands = {}
    def command(self, name, **kwargs):
        def register(fn):
            self.commands[name] = fn
            return fn
        return register

class Embed:
    def __init__(self, **kwargs): self.kwargs = kwargs
    def set_footer(self, **kwargs): pass

class Overwrite:
    def __init__(self, **kwargs): self.__dict__.update(kwargs)

def load_setup():
    discord = types.ModuleType("discord")
    discord.app_commands = types.SimpleNamespace(Group=Group, describe=lambda **kwargs: lambda f:f)
    discord.Permissions = types.SimpleNamespace(none=lambda: None)
    discord.Object=lambda id:id
    discord.Embed=Embed
    discord.PermissionOverwrite=Overwrite
    legacy = types.ModuleType("server_layout_v7")
    legacy.access_map = lambda app:{k:set() for k in ("flight-operations","cabin-operations","ground-operations","people-recruitment","development-team")}
    legacy.public_publishers=lambda *args:set()
    role_sync=types.ModuleType("role_sync");role_sync.LEVELS={4:{"Executive Board"}}
    spec=importlib.util.spec_from_file_location("setup_under_test", ROOT/"server_setup_2026.py")
    module=importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules,{"discord":discord,"server_layout_v7":legacy,"role_sync":role_sync,"server_export":types.ModuleType("server_export")}):
        spec.loader.exec_module(module)
    return module

class SetupTests(unittest.TestCase):
    def test_layout_has_unique_channels_and_reference_names(self):
        m=load_setup()
        names=[name for channels in (m.PUBLIC|m.PRIVATE).values() for name,_ in channels]
        self.assertEqual(len(names),len(set(names)))
        self.assertTrue({"verify-help","verify","information","rules","ryanair-help","travel-assistant","announcements","press-releases","development","careers","off-topic-announcements","boosters","bot-commands","staff-chat","ticket-logs","departures"} <= set(names))
        self.assertIn("Support Tickets",m.PRIVATE)

    def test_private_access_does_not_grant_public(self):
        m=load_setup()
        app=types.SimpleNamespace(ROLE_LEVEL_NAMES={5:{"Owner"},4:{"Executive Board"},3:{"Manager"},2:{"Staff"}})
        guild=types.SimpleNamespace(default_role="everyone",me="bot")
        roles={"Staff":"staff-role","Manager":"mgr","Owner":"owner","Executive Board":"exec"}
        private=m.channel_overwrites(app,guild,roles,"staff-chat","staff")
        self.assertFalse(private["everyone"].view_channel)
        self.assertTrue(private["staff-role"].view_channel)
        management=m.channel_overwrites(app,guild,roles,"management","management")
        self.assertNotIn("staff-role", management)
        info=m.channel_overwrites(app,guild,roles,"rules","read")
        self.assertTrue(info["everyone"].view_channel)
        self.assertFalse(info["everyone"].send_messages)

    def test_nonowner_and_preview_are_read_only(self):
        m=load_setup()
        tree=types.SimpleNamespace(remove_command=lambda *a,**k:None,add_command=lambda group,**k:setattr(tree,"group",group))
        bot=types.SimpleNamespace(add_listener=lambda *a:None)
        app=types.SimpleNamespace(GUILD_ID=12,bot=bot,tree=tree,ROLE_BLUEPRINTS=[],BASE_MEMBER_PERMISSIONS=set(),role_spec=lambda *a,**k:{})
        m.setup(app)
        guild=types.SimpleNamespace(id=12,owner_id=1,channels=[],fetch_channels=AsyncMock())
        for uid,confirm in ((2,"REBUILD"),(1,""),(1,"yes")):
            response=types.SimpleNamespace(send_message=AsyncMock())
            it=types.SimpleNamespace(guild=guild,user=types.SimpleNamespace(id=uid),response=response)
            asyncio.run(tree.group.commands["server"](it,confirm))
            response.send_message.assert_awaited_once()
        guild.fetch_channels.assert_not_awaited()

    def test_all_modules_parse(self):
        for path in ROOT.glob("*.py"):
            ast.parse(path.read_text(),filename=str(path))

if __name__=="__main__":
    unittest.main()

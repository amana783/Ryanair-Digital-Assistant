"""Load current Ryanair Discord/Roblox community server integrations."""


def setup(app):
    import role_sync
    role_sync.setup(app)

    import server_setup_2026
    server_setup_2026.setup(app)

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


    print(
        "Ryanair server sync ready: 2026 owner-only setup + ticket grammar + /channel announcements; remote /massrole purge verification loaded.",
        flush=True,
    )

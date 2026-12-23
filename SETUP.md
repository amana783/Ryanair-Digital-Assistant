# Setup and verification

1. Deploy this branch to an isolated test bot and test Discord server first.
2. Set the variables in .env.example privately in Railway. A target guild ID is required. The three channel IDs can be 0 for a new server; setup resolves them by the created names.
3. Run `/setup server` as the Discord server owner. Review categories, permissions and the warning; no channel edits are made at preview.
4. When ready, run `/setup server confirm:REBUILD`. This is destructive; the bot DMs a structural JSON file before changes and stages the new layout first. It will not restore deleted message history.
5. Review the owner DM summary and confirm restricted channels are inaccessible to ordinary passengers. Verify tickets, flight announcements, application website and logs on the test guild.
6. Existing custom emojis stay. Generic custom symbols are added where supported; logo files must be supplied separately if not already present.
7. Run `/setup export` to export the final structure. Move the verified deployment to production only after manual review.

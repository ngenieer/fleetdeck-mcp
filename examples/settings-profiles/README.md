# Example settings profiles

Settings profiles are picked with `open_cli_window(settings_profile="<name>")`. fleetdeck reads them from
`~/.config/fleetdeck/settings-profiles/` (or `FLEETDECK_SETTINGS_PROFILES`); it never reads this folder directly.
Rules: [docs/delegation-and-permissions.md](../../docs/delegation-and-permissions.md#settings-profiles-for-open_cli_window-implemented-merged-in-492d270).

| Profile | What it does |
|---|---|
| `log-tool-calls` | Logs every Bash command a window runs (`log-tool-calls-hook.sh`); makes no permission decision. |
| `grant` | Runs `fleetdeck-grant-hook`, so the window can use one-time grants from `grant_action` ([docs/grant-action.md](../../docs/grant-action.md)). |

## Installing one

```sh
mkdir -p ~/.config/fleetdeck/settings-profiles && chmod 700 ~/.config/fleetdeck/settings-profiles
cp log-tool-calls.json log-tool-calls-hook.sh ~/.config/fleetdeck/settings-profiles/
chmod 600 ~/.config/fleetdeck/settings-profiles/*.json
chmod 700 ~/.config/fleetdeck/settings-profiles/*.sh
```

Then restart the MCP server and check `self_check` → `config.settings_profiles.value.profiles` lists the name.

## `grant.json`: fix the hook path first

`grant.json` assumes this repository is cloned at `~/Projects/fleetdeck-mcp` and installed with `uv sync`, so the hook
command is `$HOME/Projects/fleetdeck-mcp/.venv/bin/fleetdeck-grant-hook`. If your clone is elsewhere, edit
`"command"` in your copy to the real path before using the profile. `self_check` → `grants.hook_program` shows where
`fleetdeck-grant-hook` is installed; use that path. With a wrong path the hook fails, and because the profile sets
`"onFailure": "block"`, every Bash command in that window is blocked (safe, but nothing runs).

Installed from PyPI: `uvx fleetdeck-mcp` runs from a cache folder whose path can change, so for grants install it at a
stable path instead (`uv tool install fleetdeck-mcp` puts `fleetdeck-grant-hook` in `~/.local/bin`, or `pip install
fleetdeck-mcp` in a virtual environment) and point `"command"` there.

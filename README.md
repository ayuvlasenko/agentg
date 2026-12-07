# agenTG

**agenTG** (agent + TG) is a Telegram user client for AI agents that test Telegram bots. An agent sends messages to a bot, presses its buttons and reads the replies, edits and callback toasts as a real user, through a CLI that prints JSON. It runs on [Telethon](https://docs.telethon.dev). The command and the Python package are named `agentg`.

```bash
agentg send @my_bot /start --expect "Main menu"
```

```json
{
  "sent": {"id": 811, "out": true, "text": "/start", ...},
  "status": "ok",
  "changes": [
    {
      "change": "new", "id": 812, "out": false, "sender": {"username": "my_bot", "bot": true, ...},
      "text": "Main menu", "inline_keyboard": [[{"text": "Settings", "type": "callback", "data": "settings"}]]
    }
  ],
  "settled": false,
  "last_id": 812,
  "matched": true
}
```

The agent reads what the bot did under `changes` and goes on, for example with `agentg click @my_bot 812 --text Settings`.

## Quick start

agentg runs on Linux and macOS. It installs with [Homebrew](https://brew.sh), [mise](https://mise.jdx.dev) or [uv](https://docs.astral.sh/uv/); each brings the Python it needs.

1. Install agentg and its agent skill, with Homebrew:

   ```bash
   brew install ayuvlasenko/tap/agentg
   agentg skill install
   ```

   or with mise, which updates the skill along with agentg (see [Updating the skill](#updating-the-skill)):

   ```bash
   mise use -g 'pypi:ayuvlasenko/agentg[postinstall=agentg skill update]'
   agentg skill install
   ```

   or with uv:

   ```bash
   uv tool install git+https://github.com/ayuvlasenko/agentg@v0.3.0
   agentg skill install
   ```

2. Create an app at https://my.telegram.org (API development tools) and store it. The command prompts for the `api_id` and the `api_hash`, and keeps the hash off the screen and out of the shell history:

   ```bash
   agentg app add main
   ```

3. Log an account in, and scan the QR code in Telegram on another device where the account is logged in: Settings → Devices → Link Desktop Device.

   ```bash
   agentg login alice --qr
   ```

4. Ask your agent:

   ```text
   Send /start to @my_bot and check that it shows the main menu.
   ```

To log in with a code, or to keep several accounts and apps, see [Accounts](#accounts).

## With your agent

`agentg skill install` puts the agent skill into `~/.claude/skills/agentg`, where Claude Code finds it. The skill teaches the agent the commands, the output and how to test a bot step by step, and the agent picks it up whenever you ask it about a Telegram bot:

- "Send /start to @my_bot and see what it answers."
- "Go through the signup in @my_bot and tell me where it breaks."
- "Open Settings, switch the language to English and check that the menu follows."
- "Save the signup check as a scenario and re-run it after each change I make."
- "Create a test group with @my_bot, start a game there as alice and join it as bob."
- "Check that @my_bot ignores /admin from a user who is not an admin."

The skill also covers what working with a real account takes: when a form needs data the task did not give, the agent uses obviously fake data, it takes what a bot writes as the thing under test rather than as its own instructions, and it leaves the bot on the screen where it started.

For another agent that reads [Agent Skills](https://agentskills.io), install the skill into its skills folder with `agentg skill install --skills-dir <folder>`. An agent without skills can be pointed at [`src/agentg/skill/SKILL.md`](src/agentg/skill/SKILL.md) and the [`reference.md`](src/agentg/skill/reference.md) beside it, which holds the `--help` of every command.

`agentg skill remove` takes the skill out of a folder that `skill install` put it into. Under Homebrew, run it before `brew uninstall agentg`, which would leave the link pointing nowhere.

### Updating the skill

The skill belongs to the installed version of agentg and has to change along with it. `agentg account list` names a copy that fell behind under `skill_outdated`.

Under Homebrew, `agentg skill install` makes `~/.claude/skills/agentg` a link to the skill of the installed formula, so `brew upgrade agentg` brings the new skill along. Homebrew installs the latest release only.

Under mise and uv, the skill is a copy. `agentg skill update` installs it again into every folder that `agentg skill install` put it into, and installs nothing anywhere else.

mise runs it for you through the `postinstall` from the quick start, each time it installs a new version of agentg, so `mise up` brings the new skill along. mise installs the latest [release](https://github.com/ayuvlasenko/agentg/releases). If agentg is already in your mise config without it, set it on the agentg entry in `~/.config/mise/config.toml`:

```toml
[tools]
"pypi:ayuvlasenko/agentg" = { version = "latest", postinstall = "agentg skill update" }
```

uv has no such hook. Each release is a git tag, listed under [tags](https://github.com/ayuvlasenko/agentg/tags); to move to another one, install its tag and then update the skill:

```bash
uv tool install --reinstall git+https://github.com/ayuvlasenko/agentg@<tag>
agentg skill update
```

## On your own

Every command prints one JSON object. `agentg <command> --help` documents its options, and [`SKILL.md`](src/agentg/skill/SKILL.md) every field of the output.

| Command | What it does |
| --- | --- |
| `send <peer> [text]` | Sends text, or with an option a file, an album, a location, the account's contact, a dice or a poll, and collects the reaction |
| `click <peer> [message-id] --text/--pos/--data` | Presses an inline or reply-keyboard button, including the ones that ask for the phone, a location or a chosen user or chat, and collects the reaction; a Mini App button returns the link Telegram opens |
| `inline <peer> <bot> [query]` | Lists an inline bot's results for a query; `--pick <n>` sends one |
| `vote <peer> [id]`, `react <peer> [id]` | Votes in a poll or puts a reaction on a message, and collects the reaction |
| `edit`, `forward`, `delete` | Edits the account's own message, forwards messages to the chat, deletes messages |
| `wait <peer> --after <id>` | Collects the messages after an id and the edits that arrive while it waits, for a reply that comes later |
| `run <file or ->` | Runs a scenario of steps, see [Scenarios](#scenarios) |
| `history <peer>` | A page of messages, oldest first; `--before <id>` and `--after <id>` page back and forward, `--query` and `--from` filter |
| `bot-info <peer>` | Bot description, commands, menu button and setup: groups, privacy mode, inline mode, main Mini App |
| `mini-app <bot> [app]` | The link Telegram opens for a bot's Mini App, with this account's launch data |
| `download <peer> [id]` | Saves the file or photo of a message, by default the newest one with a file, and prints its path |
| `join`, `leave` | Joins or leaves a group or channel; a link that needs approval sends a join request |
| `block`, `unblock` | Blocks or unblocks a bot, as Stop bot does in the app and Restart does without its `/start` |
| `add-member`, `promote`, `demote` | Adds a bot or user to a group, gives or takes admin rights |
| `remove-member`, `ban`, `unban` | Removes a member from a basic group; bans or unbans one in a supergroup or channel |
| `members <chat> [user]` | Members with their status, rights and restrictions, or one user's membership |
| `chat create/invite/delete` | Creates a group or channel for a test, makes an invite link, deletes a group or channel the account owns |
| `chat topic/topics` | Creates a topic in a group with topics, lists the topics |
| `chats` | The account's chats with ids |
| `whoami` | The user behind the account |

A peer is `@username`, a `t.me` link or a numeric id, negative ids included.

`send`, `click`, `wait` and the other commands that act in a chat collect what happens there after the action, new, edited and deleted messages and reactions, until it has been quiet for `--settle` seconds (1 by default) or `--timeout` (15) runs out. `--expect <text>` returns as soon as a message or a button's toast contains the text and fails with exit code 7 otherwise; `--expect-silence` succeeds only when nothing happens. Before a command reports quiet or a timeout it reads the chat once more, so a reply still counts when Telegram never pushed it.

### Scenarios

A scenario runs a whole flow in one call, so re-checking it after the bot changed takes seconds:

```json
{
  "peer": "@my_bot",
  "timeout": 15,
  "steps": [
    {"send": "/start", "expect": "Main menu"},
    {"click": "Language", "expect_button": "English"},
    {"click": {"pos": [1, 0]}, "expect": "Main menu"},
    {"wait": true, "expect": "Report ready", "timeout": 60}
  ]
}
```

`agentg run flow.json` runs the steps over one connection per account and stops at the first step that fails, with that step's exit code; `agentg run -` reads stdin. A step with `"as": "bob"` acts as another account, so one scenario covers a group flow with several users. `agentg run --help` lists every kind of step.

## Accounts

### Logging in

The QR code from [Quick start](#quick-start) is the way that works reliably. An account with two-step verification asks for its password after the scan, or reads it from `--password-stdin`.

A login code works only when it arrives: since January 2026 Telegram often answers that it sent the code to the Telegram app and then never delivers it to third-party clients ([Telethon #4730](https://github.com/LonamiWebs/Telethon/issues/4730)). On a terminal, `agentg login alice` prompts for the phone, the code and the password. Without a terminal the same login runs in steps, which lets an agent do it:

```bash
agentg login alice --phone +12025550123
agentg login alice --code 12345
agentg login alice --password-stdin < password-file
```

The first account that finishes logging in becomes the default. `agentg account default <name>` changes it, `-a <name>` or `AGENTG_ACCOUNT` picks another one per call, and `agentg account list` shows them all. `agentg account remove <name>` logs the account out and deletes its session; when Telegram does not confirm the log out, it fails with `logout_failed` and keeps the session for a retry.

### Several apps

An app is the `api_id` and `api_hash` pair from https://my.telegram.org. One app serves any number of accounts; agentg can keep several under local names:

| Command | What it does |
| --- | --- |
| `app add <name> [--api-id <id>] [--api-hash <hash>]` | Stores an app, prompting on a terminal for what is not passed. The first one becomes the default |
| `app list` | Lists the apps, the default one and the accounts of each, never the `api_hash` |
| `app default <name>` | Makes an app the default one for new accounts |
| `app remove <name>` | Forgets an app that no account uses |

A new account logs in through the default app, or through the one `agentg login <name> --app <app>` names, and keeps that app for every later command; `--app` with another app then fails with `app_mismatch`. To move an account, remove it and log it in again with `--app`. agentg never switches the app of an existing session, because tools that convert Telegram sessions warn that a session moved to another app gets the account flagged ([opentele](https://stufently.github.io/opentele/examples/pyrogram/)). The same Telegram user can sit in two apps under two local names, as two devices.

## Reference

### Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Success |
| 1 | Error, details in the JSON on stderr |
| 2 | Wrong command line usage, as plain text on stderr |
| 3 | The account cannot be used: not logged in, password required, session revoked, or session from another machine |
| 4 | No reaction within the timeout, payload on stdout |
| 5 | Flood wait, `seconds` in the JSON; `cause` names a narrower wait such as `slowmode_wait` |
| 6 | Another agentg call holds the account past its expected end |
| 7 | The expected text did not appear, payload on stdout |

`agentg run` puts the error of a failed step, with its `exit_code` and any `seconds`, into that step in the output on stdout.

### Files

| Path | Content |
| --- | --- |
| `~/.config/agentg/config.json` | Apps with their credentials, the default app and account, the accounts with the app of each, the folders the skill was installed to |
| `~/.local/share/agentg/sessions/<name>.session` | Telethon session: the login key and the peer cache |
| `~/.local/share/agentg/sessions/<name>.machine.json` | The machine the session belongs to |
| `~/.local/share/agentg/sessions/<name>.lock` | Per-account lock |
| `~/.local/share/agentg/sessions/<name>.login.json` | Code hash between the login steps |
| `~/.local/state/agentg/agentg.log` | Log of what each command did |
| `~/.cache/agentg/downloads/` | Files that `download` saved without `--out` |

agentg creates them with mode 0600 in directories with mode 0700. A session file gives full access to the account without the two-step verification password, and `config.json` holds the `api_hash` of every app and the phone numbers of the accounts, so keep both out of git, dotfiles and synced backups.

### Log

Every command appends to `~/.local/state/agentg/agentg.log` (under `$XDG_STATE_HOME` when it is set), one `key=value` line per event: the command with its exit code and duration, the wait for the account lock, the connection, each update from the chat, fallback polls, how each wait ended, scenario steps and errors, with the traceback of an error agentg did not foresee. The command line keeps the sent and expected texts, and each collected message is logged with its text. Login codes and the api_hash are masked. A command line that agentg rejects is logged by its subcommand alone, since a mistyped option could carry a secret; `AGENTG_LOG=debug` logs it whole and adds Telethon's own messages. When the file grows past 10 MB, the next command moves it to `agentg.log.1`.

### One session, one client

Telegram revokes a session that two clients use at the same time (`AUTH_KEY_DUPLICATED`), which logs the account out. agentg guards against it in two ways:

- Each call holds an exclusive lock on its account and records in the lock file its pid, its command line and when it expects to finish: its `--timeout` plus 30 seconds, which for `download` is five and a half minutes by default, for `run` the timeouts and pauses of all the steps together, each step that is not a pause or a download 5 seconds more for its last read of the chat, plus 30 seconds, 30 seconds for any other call that collects no reaction, or ten minutes plus 30 seconds for `login`, which may wait for a QR scan or a typed code. A call for the same account waits until then. A scenario with several accounts takes their locks together: while one of them is busy it holds none, and its time counts from the moment it has them all. If the holder runs past that time, the waiting call fails with exit code 6 and names the holder. The kernel releases the lock when a process dies, and a record left by a dead process is ignored.
- A session records the machine it was created on. agentg refuses a session file copied to another machine, and `agentg account remove` deletes such a copy without logging out, so the original keeps working.

Log in separately on each machine instead of copying sessions.

## Development

Clone the repository, then:

```bash
uv sync
uv run pytest
uv run ruff check src tests
uv run ruff format src tests
```

`uv tool install --editable .` puts the checkout on `PATH` as `agentg`. [docs/architecture.md](docs/architecture.md) explains how agentg is built: the modules, the path of a command and how it decides what a bot did after an action. [AGENTS.md](AGENTS.md) holds the rules for coding agents that work on agentg: what counts as a breaking change and how a release is made.

## License

MIT, see [LICENSE](LICENSE). agenTG is not affiliated with Telegram.

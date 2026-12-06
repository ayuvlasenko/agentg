# How agentg works

This document is for people who change agentg. It maps the modules, follows one command from the command line to the JSON it prints, and explains how agentg decides what a bot did after an action, which is the part that is hardest to read from the code alone. The README covers installing and using agentg; `src/agentg/skill/SKILL.md` covers what an agent needs to know.

## Layers

agentg is a Click command line on top of Telethon. Each layer below uses only its own modules and the layers under it.

| Layer | Modules | What it does |
| --- | --- | --- |
| Command line | `cli/` | Parses the command line, turns flags into calls, prints the JSON and sets the exit code |
| Scenarios | `scenario_format.py`, `scenario.py` | Checks a scenario file, then runs its steps over one client per account |
| Actions | `messages.py`, `clicks.py`, `inline.py`, `membership.py`, `members.py`, `dialogs.py`, `downloads.py`, `sandbox.py`, `bots.py`, `miniapps.py` | One user action or query each: send, press a button, join a group, list members |
| Reaction | `reaction.py`, `watch.py`, `buttons.py`, `content.py` | Collects what the chat did after an action, finds a button, checks what a message may contain |
| Telegram session | `session.py`, `login.py`, `peers.py` | Opens a client for an account, logs it in, resolves a peer |
| Local state | `accounts.py`, `apps.py`, `config.py`, `locks.py`, `skills.py` | The config file, the account lock, the session files, the installed skill |
| Shared | `errors.py`, `serialize.py`, `log.py`, `paths.py`, `terminal.py` | Error codes and exit codes, Telegram objects as JSON, the log, where the files go, terminal prompts |

`reference.py` regenerates `skill/reference.md` from the `--help` of every command.

## Module map

### Command line: `cli/`

- `__init__.py` defines the root group, registers the commands and holds `main()`, which sets the umask, starts the log and logs how the process ended.
- `options.py` holds `PeerCommand`, which lets a peer such as `-1001234567890` stand where Click would expect an option, the shared options, and `ReactionFlags`. The decorators `wait_options` and `reaction_options` fold `--watch`, `--timeout`, `--settle`, `--expect`, `--expect-button` and `--expect-silence` into one `ReactionFlags` argument. `waiting()`, `waiting_unless(no_wait)` and `waiting_on_request()` turn it into a `Waiting` or refuse a combination.
- `running.py` is how every command runs: `respond()` calls the command's work, prints the payload on stdout or the error on stderr, and exits with the code; `run_with_client()` resolves the account and opens its client for the work; `with_clients()` opens several accounts for a scenario; `checked()` turns a payload whose `status` is not `ok` into a non-zero exit.
- `setup_commands.py`, `action_commands.py`, `membership_commands.py`, `read_commands.py` and `chat_commands.py` hold the commands, grouped as in the README.

A command function only translates: it checks flags that Click cannot check, builds the arguments, resolves peers inside its `work` coroutine and calls one function of the action layer.

### Scenarios

- `scenario_format.py` is the scenario file format, which agents depend on. `load_scenario()` reads the JSON, refuses repeated keys, checks the scenario and each step, and makes the paths of files and `out` absolute against the scenario's folder. It also answers questions about a checked scenario: the `Waiting` of a step, the time the run holds its accounts, the accounts it acts as.
- `scenario.py` runs a checked scenario. `run_scenario()` goes through the steps, stops at the first one whose status is not `ok`, and remembers per account a `Memory`: the cursor of each chat for a later `wait`, the messages reported there, the peers resolved so far. `Sender` turns `{"step": N}` into a message id and refuses a reference that would name another message. Each step kind has a runner in `STEP_RUNNERS`, which takes a `StepRun` and returns the payload and the id of the chat the step acted in.

### Actions

Each action function takes a Telethon client, the resolved peers and a `Waiting` or `None`. With `None` it acts and returns at once. With a `Waiting` it collects the reaction through `reaction.py`.

- `messages.py`: send, edit, forward, delete, vote, react, history. `target()` finds the message a command acts on, by id or as the newest of the last ten that a `Wanted` accepts.
- `clicks.py`: pressing a button. `press_button()` locates the button, checks that the `RequestedData` (phone consent, location, chosen peers, Mini App data) fits the button type, answers at once for a button that sends nothing to the bot, and otherwise presses it while it collects.
- `inline.py`: an inline bot's results, and sending one of them.
- `membership.py`: join, leave, block, unblock, add a member, remove one, ban, unban, promote, demote. `members.py`: the member list and one user's membership.
- `dialogs.py`: the page of the account's chats. `downloads.py`: saving a message's file. `sandbox.py`: creating and deleting test groups, invite links, topics. `bots.py` and `miniapps.py`: what a bot is set up for and the links of its Mini Apps.

### Reaction

- `reaction.py` runs an action and collects what follows. `observe()` listens to the chat, takes a snapshot, runs the action and asks Telegram for the chat's position at the same time, then hands everything to `collect()`, which runs the watch and turns its result into a `status`. `wait_for()` collects from a cursor instead of an action.
- `watch.py` is the watch itself, described below.
- `buttons.py` finds a button by text, position or callback data (`ButtonSelector`), skipping reply keyboards that a newer one replaced or that the bot removed.
- `content.py` checks what a `send` may contain and posts it.

### Telegram session

- `session.py` opens a client for an account: `open_client()` for every command, `open_login()` for a login, `remove_account()` for `account remove`. It also binds a session to the machine it was created on.
- `login.py` holds the login flows: QR code, interactive prompts, and the code and password steps without a terminal. `log_in()` picks the flow.
- `peers.py` resolves `@username`, `t.me` links and numeric ids.

### Local state

- `config.py` reads and edits `config.json` under its own file lock, so two calls that record something at once both keep their entry.
- `apps.py` stores the Telegram apps; `accounts.py` the accounts, the app each logs in through and the names of their files in the sessions folder.
- `locks.py` is the per-account lock, described below. `skills.py` installs, updates and removes the agent skill.

### Shared

- `errors.py` holds the exit codes and turns any exception into the error payload: agentg's own `AgentgError`, a Telegram error in lower case, or the kind of an exception nobody foresaw. `OutcomeFailed` carries a payload that goes to stdout with a non-zero exit, such as `expectation_failed`.
- `serialize.py` turns Telethon objects into the JSON of the contract. Empty fields are left out.
- `log.py` writes one `key=value` line per event to the log file and masks login codes and the api_hash.
- `paths.py` names the XDG directories agentg keeps its files in and the files at their top: `config.json`, the log, the sessions folder and the downloads folder.

## One command from start to end

`agentg send @my_bot /start --expect "Main menu"` runs like this:

1. `main()` sets the umask to 077, starts the log with the masked command line and calls the Click group.
2. Click parses the flags. `PeerCommand` refuses an unknown flag instead of sending it as the text. `reaction_options` builds a `ReactionFlags`, and the command turns it into a `Waiting`, refusing `--expect-silence` with `--expect`, for example, with exit code 2.
3. `run_with_client()` resolves the account and calls `open_client()`, which takes the account lock, refuses a session copied from another machine, connects through the account's app and checks that the session is logged in.
4. The command's `work` resolves `@my_bot` and calls `messages.send_message()`, which goes through `reaction.observe()`:
   - it starts listening to the chat's updates,
   - takes a snapshot of the ten newest messages,
   - sends the message and, in the same instant, asks Telegram for the chat's position (`Standing`),
   - and runs the watch until the bot's answer matches, the chat goes quiet or the timeout passes.
5. `collect()` sets `status` from the watch's result, and `checked()` turns `expectation_failed` or `no_reaction` into exit code 7 or 4 with the payload still on stdout.
6. `respond()` prints the payload, or the error on stderr. `main()` logs the exit code and the duration.

A scenario does the same per step, but opens the clients of all its accounts once, under one lock taken for all of them.

## How a reaction is collected

The question the watch answers is "what did the other participants do after my action, and only after it". Telegram gives two sources, and neither is enough alone:

- **Updates**, which Telethon delivers as events while the client listens. They are fast, but Telegram may drop some, and an update can arrive after the action although the change it tells of happened before.
- **History**, which agentg reads with `get_messages`. It is complete, but it is a poll: it shows the current state of each message, not when the state changed.

### Before the action

`observe()` starts `ChatSignals` before anything else, so no update is missed between the snapshot and the action. It then reads the snapshot, the ten newest messages, which tells what was already there. `ChatSignals.act_begins()` sets aside every update heard so far: those messages and deletions are marked as uncertain instead of being reported.

The action and the request for the chat's position run concurrently. The position is Telegram's `pts`, the sequence number of the chat's updates. An update whose `pts` is at or below that position is taken for one that happened before the action, even when it arrives later. If Telegram does not answer within one second, the count is dropped: Telethon repeats a failed request only after a second or more, and a position counted after the bot replied would hide the reply.

Even an answer within the second can take in a fast reply that Telegram handled before it served the count. When the action sends messages, their ids therefore decide: a message with an id between the snapshot's newest and the first message the action sent came before the action, and an update about the sent message or any later one came after it, whatever its `pts`. An action that sends nothing new, such as pressing a callback button or editing a message, has only the count to go by: an edited message keeps its old id, which says nothing about when the edit happened.

### The watch loop

`watch_changes()` keeps a `Collection`: one `Held` record per message with its last content, whether this chat showed it, whether it was there before the action, whether the account sent it, whether an update told of it and whether it is gone. The loop repeats:

1. **Hear.** Take the updates `ChatSignals` gathered: new and edited messages with their `pts`, deletions, reactions, and the bot typing. The collection decides for each one whether it is a change after the action, something from before it, or something to read again.
2. **Read.** A new or edited message comes whole in its update; a reaction update only names a message, which is read again, spaced by 0.3 seconds. Every 2 seconds after the last read, whether updates arrive or not, and at once while the last read stopped at 100 messages, also read on from the newest message read, 100 at a time, and refresh the known messages. This fallback poll catches an update Telegram never delivered.
3. **Match.** With `--expect` or `--expect-button`, compare every version of every change seen so far, and the toasts of pressed buttons, with the expected text. A text that the bot showed and edited away still matches. The first match ends the watch.
4. **Settle.** The chat is quiet when the history is read to its end, nothing changed for `--settle` seconds, the bot is not typing and no callback answer is pending.
5. **Closing look.** When the chat is quiet or the timeout passed, read the chat once more, within 5 seconds, so that a reply Telegram never pushed still counts. If that read finds something new before the timeout, the watch goes on.

The result lists the changes in id order with their final content, whether the chat settled, the newest message id seen, whether the expectation matched, and whether the history was read to its end. `--expect-silence` uses the last one: a silence is only confirmed when the chat was actually read.

What counts as a change:

- `new`: a message from someone else that came after the action.
- `edited`: a change of content made by someone else. Fields a reader cannot see, such as `edit_date` alone or the sender's details, do not count, and neither does a vote in a poll.
- `deleted`: in a supergroup or a channel any deletion in the chat; in a private chat or a basic group only a message this watch saw, because Telegram's deletion updates there do not say which chat they belong to.
- `reaction`: someone else put or took off a reaction on a message the watch saw. The account's own reaction is never a change.

### Buttons

A callback button is pressed while the watch already runs, because the bot may edit the message before it answers the callback, or never answer it. The answer is awaited for 3 seconds, or for the whole timeout with `--expect-silence`. A toast in the answer counts as a reaction and can match `--expect`. A button that sends nothing to the bot, such as a URL or a copy button, returns what it holds without a watch.

## One session, one client

Telegram revokes a session that two clients use at the same time, which logs the account out. Two mechanisms prevent it:

- `locks.locked()` takes an exclusive `flock` on `<account>.lock` and writes in it the pid, the masked command line and when the call expects to finish. A call for a busy account waits until that time and then fails with exit code 6. A scenario takes the locks of all its accounts together and holds none while one of them is busy, so two scenarios cannot each hold one account and wait for the other. The kernel releases the lock when a process dies.
- `session.py` writes `<account>.machine.json` before Telethon creates the session file, and refuses a session file whose machine id differs, so a session copied to another machine is never used.

## Where to change what

- A new command: a function in the fitting `cli/*_commands.py`, registered in `cli/__init__.py`, calling an action function.
- A new scenario step: its keys in `ACTION_KEYS` and a value check in `VALUE_CHECKS` in `scenario_format.py`, and its runner in `STEP_RUNNERS` in `scenario.py`. A test fails while a step kind has no runner.
- A new field in the JSON: `serialize.py`, and `SKILL.md` where it describes the field.
- Any change to the JSON output, the exit codes, the flags or the scenario format is breaking for the agents that use agentg; `AGENTS.md` says what else such a change updates.

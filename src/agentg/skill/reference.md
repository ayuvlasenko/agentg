# agentg command reference

What `agentg <command> --help` prints for every command, taken from the CLI itself. The skill explains how to use them.

## agentg

```
Usage: agentg [OPTIONS] COMMAND [ARGS]...

  Telegram user client for AI agents that test Telegram bots. Prints JSON.

Options:
  --version  Show the version and exit.
  --help     Show this message and exit.

Commands:
  account        Manage logged-in accounts.
  add-member     Add a bot or user to a group; the account must be allowed to add members.
  app            Telegram apps from https://my.telegram.org, stored under local names.
  ban            Ban a bot or user in a supergroup or a channel: they are out of the chat and...
  block          Block a bot or user, as Stop bot in the Telegram app does.
  bot-info       Show a bot's description, commands and menu button, and what it is set up for:...
  chat           Groups and channels: create one for a test, invite to it, delete it, and the...
  chats          List a page of the account's chats with their ids: pinned chats first, then...
  click          Press a button and collect the reaction.
  delete         Delete messages, for everyone where Telegram allows it: the account's own...
  demote         Take the admin rights of a bot or user away.
  download       Download the file, photo or other media of a message and print where it went.
  edit           Replace the text, or the caption, of a message the account sent and collect...
  forward        Forward messages from the chat FROM into PEER and collect the reaction; the...
  history        Show a page of a chat's messages, oldest first.
  inline         Ask an inline bot in a chat, as typing @bot query there does, and list its...
  join           Join a public group or channel by its username, t.me link or id, or a private...
  leave          Leave a group or channel.
  login          Log an account in.
  members        List a page of the members of a group or channel with their status: creator,...
  mini-app       Print the link Telegram opens for a Mini App of a bot, with the signed launch...
  promote        Make a bot or user an admin of a group or channel.
  react          Put a reaction on a message and collect what follows, as a bot that asked for...
  remove-member  Remove a bot or user from a basic group.
  run            Run a JSON scenario of steps over one connection per account and stop at the...
  send           Send a message and collect the reaction until the chat settles.
  skill          The agent skill that teaches AI agents to use agentg.
  unban          Lift the ban of a bot or user in a supergroup or a channel, and any...
  unblock        Unblock a bot or user.
  vote           Vote in a poll and collect the reaction, as a bot that asked for poll answers...
  wait           Collect the messages after a message id, those already in the chat and those...
  whoami         Show the Telegram user of the account.
```

## agentg account

```
Usage: agentg account [OPTIONS] COMMAND [ARGS]...

  Manage logged-in accounts.

Options:
  --help  Show this message and exit.

Commands:
  default  Make an account the default one.
  list     List accounts without contacting Telegram. skill_outdated names the folders where...
  remove   Log the account out on Telegram's side and delete its local files.
```

## agentg account default

```
Usage: agentg account default [OPTIONS] NAME

  Make an account the default one.

Options:
  --help  Show this message and exit.
```

## agentg account list

```
Usage: agentg account list [OPTIONS]

  List accounts without contacting Telegram. skill_outdated names the folders where skill install
  put a copy of the agent skill that is no longer the one this agentg comes with.

Options:
  --help  Show this message and exit.
```

## agentg account remove

```
Usage: agentg account remove [OPTIONS] NAME

  Log the account out on Telegram's side and delete its local files. A session copied from another
  machine, or one Telegram does not recognize, is only deleted locally.

Options:
  --help  Show this message and exit.
```

## agentg add-member

```
Usage: agentg add-member [OPTIONS] CHAT USER

  Add a bot or user to a group; the account must be allowed to add members. --start PARAM then
  starts the bot in the group with that parameter, as a t.me/<bot>?startgroup=PARAM link does. A
  channel takes a bot only as an admin: use promote. The reaction is collected in the group, or in
  --watch. It returns at once unless --watch, --expect, --expect-button or --expect-silence asks it
  to collect the reaction, the same way send does.

Options:
  --start TEXT          Start parameter for the bot, as in a startgroup link: up to 64 letters,
                        digits, _ or -. A member that is not a bot fails with not_a_bot and is not
                        added.
  --watch TEXT          Collect the reaction in this chat instead of the one acted in, e.g. the
                        bot's private chat after an action in a group.
  --timeout FLOAT       Maximum seconds to wait. A last read of the chat follows it and takes up to
                        5 more when Telegram is slow.  [default: 15.0]
  --settle FLOAT        Seconds of silence, with the bot not typing, that end the wait.  [default:
                        1.0]
  --expect TEXT         Return as soon as a new or edited message contains this non-empty text, in
                        its text or in what its media says, such as a poll question or a file name,
                        or the toast of a pressed button or the emoji of a reaction put while it
                        waits does; fail otherwise.
  --expect-button TEXT  Return as soon as a new or edited message has a button whose label contains
                        this non-empty text; fail otherwise.
  --expect-silence      Succeed only if nothing happens within --timeout: no message, edit,
                        deletion, reaction or toast. Fails with history_not_read when the chat could
                        not be read to check it. Does not go with --expect or --expect-button.
  -a, --account TEXT    Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help                Show this message and exit.
```

## agentg app

```
Usage: agentg app [OPTIONS] COMMAND [ARGS]...

  Telegram apps from https://my.telegram.org, stored under local names. Each account connects
  through the app it logged in through.

Options:
  --help  Show this message and exit.

Commands:
  add      Store the api_id and api_hash of a Telegram app under a name.
  default  Make an app the default one for new accounts.
  list     List the apps with their api_id and the accounts that use each, without the api_hash.
  remove   Forget an app.
```

## agentg app add

```
Usage: agentg app add [OPTIONS] NAME

  Store the api_id and api_hash of a Telegram app under a name. The first app becomes the default
  one, which new accounts log in through. On a terminal it prompts for the ones not passed, the
  api_hash without echo, which keeps it out of the shell history. Without a terminal both options
  are required.

Options:
  --api-id INTEGER RANGE  [1<=x<=2147483647]
  --api-hash TEXT
  --help                  Show this message and exit.
```

## agentg app default

```
Usage: agentg app default [OPTIONS] NAME

  Make an app the default one for new accounts. Accounts that logged in before keep their app.

Options:
  --help  Show this message and exit.
```

## agentg app list

```
Usage: agentg app list [OPTIONS]

  List the apps with their api_id and the accounts that use each, without the api_hash.

Options:
  --help  Show this message and exit.
```

## agentg app remove

```
Usage: agentg app remove [OPTIONS] NAME

  Forget an app. Refused while an account uses it.

Options:
  --help  Show this message and exit.
```

## agentg ban

```
Usage: agentg ban [OPTIONS] CHAT USER

  Ban a bot or user in a supergroup or a channel: they are out of the chat and cannot come back on
  their own until unbanned; add-member brings them back too. A basic group has no bans: use remove-
  member. The reaction is collected in the chat, or in --watch. It returns at once unless --watch,
  --expect, --expect-button or --expect-silence asks it to collect the reaction, the same way send
  does.

Options:
  --watch TEXT          Collect the reaction in this chat instead of the one acted in, e.g. the
                        bot's private chat after an action in a group.
  --timeout FLOAT       Maximum seconds to wait. A last read of the chat follows it and takes up to
                        5 more when Telegram is slow.  [default: 15.0]
  --settle FLOAT        Seconds of silence, with the bot not typing, that end the wait.  [default:
                        1.0]
  --expect TEXT         Return as soon as a new or edited message contains this non-empty text, in
                        its text or in what its media says, such as a poll question or a file name,
                        or the toast of a pressed button or the emoji of a reaction put while it
                        waits does; fail otherwise.
  --expect-button TEXT  Return as soon as a new or edited message has a button whose label contains
                        this non-empty text; fail otherwise.
  --expect-silence      Succeed only if nothing happens within --timeout: no message, edit,
                        deletion, reaction or toast. Fails with history_not_read when the chat could
                        not be read to check it. Does not go with --expect or --expect-button.
  -a, --account TEXT    Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help                Show this message and exit.
```

## agentg block

```
Usage: agentg block [OPTIONS] PEER

  Block a bot or user, as Stop bot in the Telegram app does. The bot gets a my_chat_member update
  with the status kicked and can no longer message the account.

Options:
  -a, --account TEXT  Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help              Show this message and exit.
```

## agentg bot-info

```
Usage: agentg bot-info [OPTIONS] PEER

  Show a bot's description, commands and menu button, and what it is set up for: whether it can be
  added to groups, reads every group message, answers inline queries and has a main Mini App.

Options:
  -a, --account TEXT  Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help              Show this message and exit.
```

## agentg chat

```
Usage: agentg chat [OPTIONS] COMMAND [ARGS]...

  Groups and channels: create one for a test, invite to it, delete it, and the topics of a group
  that has them.

Options:
  --help  Show this message and exit.

Commands:
  create  Create a group or channel owned by the account and print it with its id.
  delete  Delete a group or channel for everyone, with all its messages.
  invite  Create an invite link to a group or channel.
  topic   Create a topic in a group with topics and print its id, the one send --topic takes.
  topics  List the topics of a group with topics, up to 100, with their ids.
```

## agentg chat create

```
Usage: agentg chat create [OPTIONS] TITLE

  Create a group or channel owned by the account and print it with its id. A basic group (--type
  group) needs at least one --member. --forum gives a supergroup topics.

Options:
  --type [supergroup|group|channel]
                                  [default: supergroup]
  --member TEXT                   Bot or user to add. Repeat for several.
  --forum                         Turn topics on in the supergroup.
  -a, --account TEXT              Account name. Defaults to $AGENTG_ACCOUNT, then to the default
                                  account.
  --help                          Show this message and exit.
```

## agentg chat delete

```
Usage: agentg chat delete [OPTIONS] CHAT

  Delete a group or channel for everyone, with all its messages. It cannot be undone. Telegram lets
  only the owner of the chat do it.

Options:
  -a, --account TEXT  Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help              Show this message and exit.
```

## agentg chat invite

```
Usage: agentg chat invite [OPTIONS] CHAT

  Create an invite link to a group or channel. With --request the link sends join requests, which an
  admin or a bot must approve.

Options:
  --request           Make the link send join requests.
  -a, --account TEXT  Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help              Show this message and exit.
```

## agentg chat topic

```
Usage: agentg chat topic [OPTIONS] CHAT TITLE

  Create a topic in a group with topics and print its id, the one send --topic takes. The account
  needs the right to manage topics.

Options:
  -a, --account TEXT  Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help              Show this message and exit.
```

## agentg chat topics

```
Usage: agentg chat topics [OPTIONS] CHAT

  List the topics of a group with topics, up to 100, with their ids. The General topic has the id 1
  and is the chat itself: send reaches it without --topic.

Options:
  -a, --account TEXT  Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help              Show this message and exit.
```

## agentg chats

```
Usage: agentg chats [OPTIONS]

  List a page of the account's chats with their ids: pinned chats first, then the rest by their
  latest message, archived chats included. more: true means further chats follow: pass next as
  --after for the next page. --query keeps the chats whose name or username contains the text,
  ignoring case, and pages over them the same way. A command given a numeric id the session has not
  seen looks it up among these chats itself.

Options:
  --limit INTEGER RANGE  Chats per page.  [default: 30; x>=1]
  --after TEXT           The next value of the previous page.
  --query TEXT           Keep the chats whose name or username contains this text.
  -a, --account TEXT     Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help                 Show this message and exit.
```

## agentg click

```
Usage: agentg click [OPTIONS] PEER [MESSAGE_ID]

  Press a button and collect the reaction. Select the button with exactly one of --text, --pos or
  --data. Without MESSAGE_ID it takes the newest of the last 10 messages that has a matching button,
  skipping a reply keyboard that a newer one replaced or its bot removed. For a callback button the
  output's callback.answered tells whether the bot answered the press within 3 seconds, or within
  --timeout when that is shorter or with --expect-silence; false means the button keeps spinning in
  the Telegram app, usually a missing answerCallbackQuery in the bot. A button that sends nothing to
  the bot returns what it holds instead: url, copied, user_id, switch_inline with the query for the
  inline command, or web_view with the link Telegram opens for a mini app. --share-phone,
  --location, --choose and --web-data each go with one type of button and fail with
  option_not_for_button on another.

Options:
  --text TEXT                  Exact button text.
  --pos <INTEGER INTEGER>...   Zero-based row and column, e.g. --pos 0 1.
  --data TEXT                  Callback data of an inline button.
  --share-phone                Allow a button that sends the account's phone number to the bot.
  --location <FLOAT FLOAT>...  Latitude and longitude for a location button.
  --choose TEXT                User, bot, group or channel to give to a button that asks to choose
                               one. Repeat for several.
  --web-data TEXT              For a reply-keyboard button that opens a Mini App: send this text to
                               the bot as the data the app returns when it closes, instead of
                               printing the app's link.
  --no-wait                    Return right after the click. Does not go with --watch or an
                               expectation.
  --watch TEXT                 Collect the reaction in this chat instead of the one acted in, e.g.
                               the bot's private chat after an action in a group.
  --timeout FLOAT              Maximum seconds to wait. A last read of the chat follows it and takes
                               up to 5 more when Telegram is slow.  [default: 15.0]
  --settle FLOAT               Seconds of silence, with the bot not typing, that end the wait.
                               [default: 1.0]
  --expect TEXT                Return as soon as a new or edited message contains this non-empty
                               text, in its text or in what its media says, such as a poll question
                               or a file name, or the toast of a pressed button or the emoji of a
                               reaction put while it waits does; fail otherwise.
  --expect-button TEXT         Return as soon as a new or edited message has a button whose label
                               contains this non-empty text; fail otherwise.
  --expect-silence             Succeed only if nothing happens within --timeout: no message, edit,
                               deletion, reaction or toast. Fails with history_not_read when the
                               chat could not be read to check it. Does not go with --expect or
                               --expect-button.
  -a, --account TEXT           Account name. Defaults to $AGENTG_ACCOUNT, then to the default
                               account.
  --help                       Show this message and exit.
```

## agentg delete

```
Usage: agentg delete [OPTIONS] PEER MESSAGE_ID...

  Delete messages, for everyone where Telegram allows it: the account's own messages, any message of
  a private chat, and other people's messages where the account is an admin with that right. A
  message Telegram left in place is listed under not_deleted. In a basic group a message of someone
  else disappears only for the account and is still listed under deleted. An id that does not exist
  fails the call with message_not_found before anything is deleted. Telegram tells a bot nothing
  about a deletion, so no reaction is collected.

Options:
  -a, --account TEXT  Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help              Show this message and exit.
```

## agentg demote

```
Usage: agentg demote [OPTIONS] CHAT USER

  Take the admin rights of a bot or user away. The reaction is collected in the group, or in
  --watch. It returns at once unless --watch, --expect, --expect-button or --expect-silence asks it
  to collect the reaction, the same way send does.

Options:
  --watch TEXT          Collect the reaction in this chat instead of the one acted in, e.g. the
                        bot's private chat after an action in a group.
  --timeout FLOAT       Maximum seconds to wait. A last read of the chat follows it and takes up to
                        5 more when Telegram is slow.  [default: 15.0]
  --settle FLOAT        Seconds of silence, with the bot not typing, that end the wait.  [default:
                        1.0]
  --expect TEXT         Return as soon as a new or edited message contains this non-empty text, in
                        its text or in what its media says, such as a poll question or a file name,
                        or the toast of a pressed button or the emoji of a reaction put while it
                        waits does; fail otherwise.
  --expect-button TEXT  Return as soon as a new or edited message has a button whose label contains
                        this non-empty text; fail otherwise.
  --expect-silence      Succeed only if nothing happens within --timeout: no message, edit,
                        deletion, reaction or toast. Fails with history_not_read when the chat could
                        not be read to check it. Does not go with --expect or --expect-button.
  -a, --account TEXT    Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help                Show this message and exit.
```

## agentg download

```
Usage: agentg download [OPTIONS] PEER [MESSAGE_ID]

  Download the file, photo or other media of a message and print where it went. Without MESSAGE_ID
  it takes the newest of the last 10 messages that has a file. --out takes an existing directory,
  where the file keeps the name Telegram gives it and a taken name gets a number, or a file path,
  which is overwritten. By default the file goes to ~/.cache/agentg/downloads, under $XDG_CACHE_HOME
  when it is set. A download that takes longer than --timeout fails with download_timeout and leaves
  no partial file.

Options:
  --out PATH          An existing directory, or a file path.
  --timeout FLOAT     Maximum seconds the download may take.  [default: 300.0]
  -a, --account TEXT  Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help              Show this message and exit.
```

## agentg edit

```
Usage: agentg edit [OPTIONS] PEER MESSAGE_ID TEXT

  Replace the text, or the caption, of a message the account sent and collect the reaction: the bot
  gets it as an edited message. The output shows the message under edited. A TEXT that starts with a
  dash goes after --.

Options:
  --no-wait             Return right after editing. Does not go with --watch or an expectation.
  --watch TEXT          Collect the reaction in this chat instead of the one acted in, e.g. the
                        bot's private chat after an action in a group.
  --timeout FLOAT       Maximum seconds to wait. A last read of the chat follows it and takes up to
                        5 more when Telegram is slow.  [default: 15.0]
  --settle FLOAT        Seconds of silence, with the bot not typing, that end the wait.  [default:
                        1.0]
  --expect TEXT         Return as soon as a new or edited message contains this non-empty text, in
                        its text or in what its media says, such as a poll question or a file name,
                        or the toast of a pressed button or the emoji of a reaction put while it
                        waits does; fail otherwise.
  --expect-button TEXT  Return as soon as a new or edited message has a button whose label contains
                        this non-empty text; fail otherwise.
  --expect-silence      Succeed only if nothing happens within --timeout: no message, edit,
                        deletion, reaction or toast. Fails with history_not_read when the chat could
                        not be read to check it. Does not go with --expect or --expect-button.
  -a, --account TEXT    Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help                Show this message and exit.
```

## agentg forward

```
Usage: agentg forward [OPTIONS] PEER FROM MESSAGE_ID...

  Forward messages from the chat FROM into PEER and collect the reaction; the bot sees where they
  come from. Several ids forward together, an album stays an album. The output is that of send:
  sent, and album for several messages. Ids that FROM lacks are listed under not_forwarded; when it
  lacks them all, the command fails with message_not_found.

Options:
  --no-wait             Return right after forwarding. Does not go with --watch or an expectation.
  --watch TEXT          Collect the reaction in this chat instead of the one acted in, e.g. the
                        bot's private chat after an action in a group.
  --timeout FLOAT       Maximum seconds to wait. A last read of the chat follows it and takes up to
                        5 more when Telegram is slow.  [default: 15.0]
  --settle FLOAT        Seconds of silence, with the bot not typing, that end the wait.  [default:
                        1.0]
  --expect TEXT         Return as soon as a new or edited message contains this non-empty text, in
                        its text or in what its media says, such as a poll question or a file name,
                        or the toast of a pressed button or the emoji of a reaction put while it
                        waits does; fail otherwise.
  --expect-button TEXT  Return as soon as a new or edited message has a button whose label contains
                        this non-empty text; fail otherwise.
  --expect-silence      Succeed only if nothing happens within --timeout: no message, edit,
                        deletion, reaction or toast. Fails with history_not_read when the chat could
                        not be read to check it. Does not go with --expect or --expect-button.
  -a, --account TEXT    Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help                Show this message and exit.
```

## agentg history

```
Usage: agentg history [OPTIONS] PEER

  Show a page of a chat's messages, oldest first. Without --after it is the newest messages, or the
  ones before --before, and more: true means older ones precede them: pass the first id as --before
  for the previous page. With --after it is the messages right after that id, up to --before when
  given, and more: true means newer ones follow: pass the last id as --after for the next page.
  --query and --from keep only the messages that contain the text or come from that sender, and page
  the same way.

Options:
  --limit INTEGER RANGE   Messages per page.  [default: 20; x>=1]
  --after INTEGER RANGE   Start right after this message id.  [0<=x<=2147483646]
  --before INTEGER RANGE  End right before this message id.  [1<=x<=2147483647]
  --query TEXT            Keep the messages whose text contains this, as Telegram's search matches
                          it.
  --from TEXT             Keep the messages from this bot or user.
  -a, --account TEXT      Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help                  Show this message and exit.
```

## agentg inline

```
Usage: agentg inline [OPTIONS] PEER BOT [QUERY]

  Ask an inline bot in a chat, as typing @bot query there does, and list its results. more: true
  means further results follow: pass next as --after for the next page. --pick N sends result N of
  the page into the chat and collects the reaction the way send does; the sent message names the bot
  under via_bot_id. A QUERY that starts with a dash goes after --.

Options:
  --pick INTEGER RANGE  Zero-based index of the result to send.  [x>=0]
  --after TEXT          The next value of the previous page.
  --no-wait             Return right after sending the picked result. Does not go with --watch or an
                        expectation.
  --watch TEXT          Collect the reaction in this chat instead of the one acted in, e.g. the
                        bot's private chat after an action in a group.
  --timeout FLOAT       Maximum seconds to wait. A last read of the chat follows it and takes up to
                        5 more when Telegram is slow.  [default: 15.0]
  --settle FLOAT        Seconds of silence, with the bot not typing, that end the wait.  [default:
                        1.0]
  --expect TEXT         Return as soon as a new or edited message contains this non-empty text, in
                        its text or in what its media says, such as a poll question or a file name,
                        or the toast of a pressed button or the emoji of a reaction put while it
                        waits does; fail otherwise.
  --expect-button TEXT  Return as soon as a new or edited message has a button whose label contains
                        this non-empty text; fail otherwise.
  --expect-silence      Succeed only if nothing happens within --timeout: no message, edit,
                        deletion, reaction or toast. Fails with history_not_read when the chat could
                        not be read to check it. Does not go with --expect or --expect-button.
  -a, --account TEXT    Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help                Show this message and exit.
```

## agentg join

```
Usage: agentg join [OPTIONS] CHAT

  Join a public group or channel by its username, t.me link or id, or a private one by its invite
  link (t.me/+...). The output names the chat with its id under "chat". When the chat approves new
  members, Telegram sends a join request instead and "membership" is "requested". The reaction is
  collected in the joined chat, or in --watch, which a join request needs. It returns at once unless
  --watch, --expect, --expect-button or --expect-silence asks it to collect the reaction, the same
  way send does.

Options:
  --watch TEXT          Collect the reaction in this chat instead of the one acted in, e.g. the
                        bot's private chat after an action in a group.
  --timeout FLOAT       Maximum seconds to wait. A last read of the chat follows it and takes up to
                        5 more when Telegram is slow.  [default: 15.0]
  --settle FLOAT        Seconds of silence, with the bot not typing, that end the wait.  [default:
                        1.0]
  --expect TEXT         Return as soon as a new or edited message contains this non-empty text, in
                        its text or in what its media says, such as a poll question or a file name,
                        or the toast of a pressed button or the emoji of a reaction put while it
                        waits does; fail otherwise.
  --expect-button TEXT  Return as soon as a new or edited message has a button whose label contains
                        this non-empty text; fail otherwise.
  --expect-silence      Succeed only if nothing happens within --timeout: no message, edit,
                        deletion, reaction or toast. Fails with history_not_read when the chat could
                        not be read to check it. Does not go with --expect or --expect-button.
  -a, --account TEXT    Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help                Show this message and exit.
```

## agentg leave

```
Usage: agentg leave [OPTIONS] CHAT

  Leave a group or channel. The account may lose sight of the chat, so a reaction is collected only
  in the chat given by --watch, such as the bot's private chat. It returns at once unless --watch,
  --expect, --expect-button or --expect-silence asks it to collect the reaction, the same way send
  does.

Options:
  --watch TEXT          Collect the reaction in this chat instead of the one acted in, e.g. the
                        bot's private chat after an action in a group.
  --timeout FLOAT       Maximum seconds to wait. A last read of the chat follows it and takes up to
                        5 more when Telegram is slow.  [default: 15.0]
  --settle FLOAT        Seconds of silence, with the bot not typing, that end the wait.  [default:
                        1.0]
  --expect TEXT         Return as soon as a new or edited message contains this non-empty text, in
                        its text or in what its media says, such as a poll question or a file name,
                        or the toast of a pressed button or the emoji of a reaction put while it
                        waits does; fail otherwise.
  --expect-button TEXT  Return as soon as a new or edited message has a button whose label contains
                        this non-empty text; fail otherwise.
  --expect-silence      Succeed only if nothing happens within --timeout: no message, edit,
                        deletion, reaction or toast. Fails with history_not_read when the chat could
                        not be read to check it. Does not go with --expect or --expect-button.
  -a, --account TEXT    Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help                Show this message and exit.
```

## agentg login

```
Usage: agentg login [OPTIONS] NAME

  Log an account in. On a terminal it prompts for the phone, the code and the password. Without a
  terminal it runs in steps: --phone sends the code, --code signs in, --password-stdin reads the
  two-step verification password from stdin. --qr logs in by a QR code scanned in Telegram instead
  of a code. A new account logs in through the default app, or the one --app names, and keeps that
  app for every later command.

Options:
  --phone TEXT      Phone number in international format, e.g. +12025550123.
  --code TEXT       Login code that Telegram sent.
  --password-stdin  Read the two-step verification password from stdin. An empty one fails with
                    empty_password.
  --qr              Show a QR code to scan in Telegram instead of using a login code.
  --app TEXT        App for a new account. An account that agentg already knows, as account list
                    shows, keeps its own and refuses another.
  --help            Show this message and exit.
```

## agentg members

```
Usage: agentg members [OPTIONS] CHAT [USER]

  List a page of the members of a group or channel with their status: creator, admin, member,
  restricted or banned, with an admin's rights and a restricted or banned member's restrictions and
  end date. more: true means further members follow: pass next as --after for the next page.
  --filter picks admins, bots, restricted or banned members; --query keeps those whose name or
  username contains the text, but in a supergroup or channel, unless --filter is admins or bots,
  Telegram searches and matches only the start of a word. With USER it shows that one user's
  membership instead, left and not_member included, under member. Telegram may refuse the list to an
  account that is not an admin.

Options:
  --filter [all|admins|bots|restricted|banned]
                                  Which members to list.  [default: all]
  --query TEXT                    Keep the members whose name or username matches this text.
  --limit INTEGER RANGE           Members per page.  [default: 30; 1<=x<=200]
  --after INTEGER RANGE           The next value of the previous page.  [0<=x<=2147483647]
  -a, --account TEXT              Account name. Defaults to $AGENTG_ACCOUNT, then to the default
                                  account.
  --help                          Show this message and exit.
```

## agentg mini-app

```
Usage: agentg mini-app [OPTIONS] BOT [APP]

  Print the link Telegram opens for a Mini App of a bot, with the signed launch data of this account
  in it, under web_view. Without APP it is the bot's main Mini App, the one its profile opens;
  --menu takes the one behind the menu button; APP is the short name of a named app, as in
  t.me/<bot>/<APP>. --start passes the start parameter of a ?startapp= link. Nothing is sent to the
  chat. agentg does not run the app: open the link in a browser.

Options:
  --menu              Open the Mini App of the bot's menu button.
  --start TEXT        Start parameter, as in a t.me/<bot>?startapp=PARAM link.
  -a, --account TEXT  Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help              Show this message and exit.
```

## agentg promote

```
Usage: agentg promote [OPTIONS] CHAT USER

  Make a bot or user an admin of a group or channel. Rights carry the Bot API names without can_.
  Without --right it grants change_info, delete_messages, restrict_members, invite_users,
  pin_messages, manage_video_chats and manage_chat in a group; in a channel post_messages and
  edit_messages replace restrict_members and pin_messages. A basic group has no separate rights. The
  reaction is collected in the group, or in --watch. It returns at once unless --watch, --expect,
  --expect-button or --expect-silence asks it to collect the reaction, the same way send does.

Options:
  --right [change_info|post_messages|edit_messages|delete_messages|restrict_members|invite_users|pin_messages|manage_topics|promote_members|manage_video_chats|anonymous|manage_chat|post_stories|edit_stories|delete_stories]
                                  Grant only the given rights. Repeat for several.
  --rank TEXT                     Custom admin title shown in the group.
  --watch TEXT                    Collect the reaction in this chat instead of the one acted in,
                                  e.g. the bot's private chat after an action in a group.
  --timeout FLOAT                 Maximum seconds to wait. A last read of the chat follows it and
                                  takes up to 5 more when Telegram is slow.  [default: 15.0]
  --settle FLOAT                  Seconds of silence, with the bot not typing, that end the wait.
                                  [default: 1.0]
  --expect TEXT                   Return as soon as a new or edited message contains this non-empty
                                  text, in its text or in what its media says, such as a poll
                                  question or a file name, or the toast of a pressed button or the
                                  emoji of a reaction put while it waits does; fail otherwise.
  --expect-button TEXT            Return as soon as a new or edited message has a button whose label
                                  contains this non-empty text; fail otherwise.
  --expect-silence                Succeed only if nothing happens within --timeout: no message,
                                  edit, deletion, reaction or toast. Fails with history_not_read
                                  when the chat could not be read to check it. Does not go with
                                  --expect or --expect-button.
  -a, --account TEXT              Account name. Defaults to $AGENTG_ACCOUNT, then to the default
                                  account.
  --help                          Show this message and exit.
```

## agentg react

```
Usage: agentg react [OPTIONS] PEER [MESSAGE_ID]

  Put a reaction on a message and collect what follows, as a bot that asked for reaction updates
  gets one. Without MESSAGE_ID it takes the newest of the last 10 messages that someone else sent.
  --remove takes the account's reaction off. The output lists the message's reactions.

Options:
  --emoji TEXT          The reaction, e.g. 👍.
  --remove              Take the account's reaction off.
  --no-wait             Return right after reacting. Does not go with --watch or an expectation.
  --watch TEXT          Collect the reaction in this chat instead of the one acted in, e.g. the
                        bot's private chat after an action in a group.
  --timeout FLOAT       Maximum seconds to wait. A last read of the chat follows it and takes up to
                        5 more when Telegram is slow.  [default: 15.0]
  --settle FLOAT        Seconds of silence, with the bot not typing, that end the wait.  [default:
                        1.0]
  --expect TEXT         Return as soon as a new or edited message contains this non-empty text, in
                        its text or in what its media says, such as a poll question or a file name,
                        or the toast of a pressed button or the emoji of a reaction put while it
                        waits does; fail otherwise.
  --expect-button TEXT  Return as soon as a new or edited message has a button whose label contains
                        this non-empty text; fail otherwise.
  --expect-silence      Succeed only if nothing happens within --timeout: no message, edit,
                        deletion, reaction or toast. Fails with history_not_read when the chat could
                        not be read to check it. Does not go with --expect or --expect-button.
  -a, --account TEXT    Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help                Show this message and exit.
```

## agentg remove-member

```
Usage: agentg remove-member [OPTIONS] CHAT USER

  Remove a bot or user from a basic group. Telegram has this only there: in a supergroup or a
  channel use ban. The reaction is collected in the group, or in --watch. It returns at once unless
  --watch, --expect, --expect-button or --expect-silence asks it to collect the reaction, the same
  way send does.

Options:
  --watch TEXT          Collect the reaction in this chat instead of the one acted in, e.g. the
                        bot's private chat after an action in a group.
  --timeout FLOAT       Maximum seconds to wait. A last read of the chat follows it and takes up to
                        5 more when Telegram is slow.  [default: 15.0]
  --settle FLOAT        Seconds of silence, with the bot not typing, that end the wait.  [default:
                        1.0]
  --expect TEXT         Return as soon as a new or edited message contains this non-empty text, in
                        its text or in what its media says, such as a poll question or a file name,
                        or the toast of a pressed button or the emoji of a reaction put while it
                        waits does; fail otherwise.
  --expect-button TEXT  Return as soon as a new or edited message has a button whose label contains
                        this non-empty text; fail otherwise.
  --expect-silence      Succeed only if nothing happens within --timeout: no message, edit,
                        deletion, reaction or toast. Fails with history_not_read when the chat could
                        not be read to check it. Does not go with --expect or --expect-button.
  -a, --account TEXT    Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help                Show this message and exit.
```

## agentg run

```
Usage: agentg run [OPTIONS] SOURCE

  Run a JSON scenario of steps over one connection per account and stop at the first step that
  fails. Reads the scenario from SOURCE, or from stdin when SOURCE is -.

  Example:
    {
      "peer": "@my_bot",
      "timeout": 15,
      "settle": 1,
      "steps": [
        {"send": "/start", "expect": "Main menu"},
        {"click": "Language", "expect_button": "English"},
        {"click": {"pos": [1, 0]}, "expect": "Main menu"},
        {"join": "https://t.me/+AbCdEf", "watch": "@my_bot", "expect": "Welcome"},
        {"wait": true, "expect": "Report ready", "timeout": 60}
      ]
    }

  A step is exactly one of:
    send           the text to send, or an object with "text" or one of
                   "file" (a path, or a list of 2 to 10 paths for an album,
                   with "kind" and "text" as caption), "location"
                   ([latitude, longitude]), "contact" (true), "dice" or
                   "poll" ({"question", "options", "quiz"}); the step takes
                   "reply_to" (a message) or "topic" (a topic id)
    click          a button label, or an object with one of "text", "pos"
                   ([row, column], zero-based) or "data", plus an optional
                   "message", "share_phone" (true), "location", "choose" (a
                   list of peers for a button that asks for one) and
                   "web_data" (the data a keyboard Mini App returns)
    vote           the zero-based index of a poll option, a list of them,
                   or an object with "options" and "message"
    react          an emoji, or an object with "emoji" and "message"
    edit           an object with "message" and the new "text"
    forward        an object with "from" (the chat the messages are in) and
                   "message" (a message, or a list of them)
    delete         a message, or a list of them
    inline         an object with "bot", "pick" (the zero-based index of the
                   result to send into the step's chat) and an optional
                   "query"
    wait           true; collects messages after the last one an earlier
                   step saw in that chat, or after what was in it before
                   the first step that acted there, and the edits and
                   deletions of the messages earlier steps reported there
    join           a chat to join: username, link, invite link or id
    leave          a chat to leave
    block          a bot or user to block
    unblock        a bot or user to unblock
    add_member     a bot or user to add to the step's chat; takes "start"
    remove_member  a bot or user to remove from the step's chat, a basic
                   group
    ban            a bot or user to ban in the step's chat, a supergroup or
                   a channel
    unban          a bot or user whose ban in the step's chat to lift
    promote        a bot or user to make an admin of the step's chat; takes
                   "rights" (a list) and "rank"
    demote         a bot or user whose admin rights to take away
    member         a bot or user whose membership in the step's chat to
                   show; "expect_status" fails the step unless the status
                   is that one: creator, admin, member, restricted, banned,
                   left or not_member
    download       true for the newest message with a file in the step's
                   chat, or a message; takes "out" (a directory or a
                   file path, relative to the scenario file) and "timeout"
                   (300 by default)
    pause          the seconds to wait before the next step; it acts as no
                   account and collects nothing: a step that acts after it
                   takes what reached the chat meanwhile for what was there
                   before, and a wait after it still collects that
  A message is its id, or {"step": N} for the message that step N sent or
  edited, counting the steps from 1. A step of another account can be named
  this way only in a supergroup or a channel, where every account sees the
  same ids. A step can name only a message sent to the chat it acts in;
  "forward" looks for it in its "from" chat.
  Each step may add "expect" (a substring of a new or edited message's text,
  of what its media says or of a pressed button's toast), "expect_button" (a
  substring of a button label) or "expect_silence" (true: nothing may happen
  within the timeout),
  and "timeout" and "settle". "peer" sets the chat a step acts in, "watch"
  the chat where its reaction is collected, and "as" the account that acts,
  by default the one of -a. join, leave, unblock, add_member,
  remove_member, ban, unban, promote and demote collect a reaction only with
  an expectation or "watch", and leave only with "watch"; block takes only
  "as"; member, download and delete collect none; pause takes no other key.
  The top-level "peer", "timeout" and "settle" apply to every step, but the
  timeout of a download is its own.

  The output lists every step with its status. A failing step ends the run and sets the exit code: 4
  no reaction, 7 expectation failed, 5 flood wait, or the error's own code (1 for most) for a step
  that could not run.

Options:
  -a, --account TEXT  Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help              Show this message and exit.
```

## agentg send

```
Usage: agentg send [OPTIONS] PEER [TEXT]

  Send a message and collect the reaction until the chat settles. TEXT is the message, or the
  caption of --file. Instead of a text, send a file, an album of files, a location, the account's
  own contact, a dice or a poll. A TEXT that starts with a dash goes after --, as in send @my_bot --
  '-1 point'.

Options:
  --file FILE                     File to send. An image goes as a photo, a video as a video, audio
                                  as audio and anything else as a document, unless --kind says
                                  otherwise. Repeat it for an album of 2 to 10 files, with the
                                  caption on the first.
  --kind [document|voice|video_note|sticker]
                                  Send --file as a document, a voice message, a round video note or
                                  a sticker. An album takes only document.
  --location <FLOAT FLOAT>...     Send a location: latitude and longitude.
  --contact                       Send the account's own contact, with its phone number.
  --dice TEXT                     Send an animated dice: 🎲, 🎯, 🏀, ⚽, 🎳 or 🎰.
  --poll TEXT                     Send a poll with this question.
  --option TEXT                   Poll option. Repeat for each.
  --quiz INTEGER                  Make the poll a quiz whose correct option has this zero-based
                                  index.
  --reply-to INTEGER RANGE        Message id to reply to.  [1<=x<=2147483647]
  --topic INTEGER RANGE           Send into this topic of a group with topics, by its id. Does not
                                  go with --reply-to.  [2<=x<=2147483647]
  --no-wait                       Return right after sending. Does not go with --watch or an
                                  expectation.
  --watch TEXT                    Collect the reaction in this chat instead of the one acted in,
                                  e.g. the bot's private chat after an action in a group.
  --timeout FLOAT                 Maximum seconds to wait. A last read of the chat follows it and
                                  takes up to 5 more when Telegram is slow.  [default: 15.0]
  --settle FLOAT                  Seconds of silence, with the bot not typing, that end the wait.
                                  [default: 1.0]
  --expect TEXT                   Return as soon as a new or edited message contains this non-empty
                                  text, in its text or in what its media says, such as a poll
                                  question or a file name, or the toast of a pressed button or the
                                  emoji of a reaction put while it waits does; fail otherwise.
  --expect-button TEXT            Return as soon as a new or edited message has a button whose label
                                  contains this non-empty text; fail otherwise.
  --expect-silence                Succeed only if nothing happens within --timeout: no message,
                                  edit, deletion, reaction or toast. Fails with history_not_read
                                  when the chat could not be read to check it. Does not go with
                                  --expect or --expect-button.
  -a, --account TEXT              Account name. Defaults to $AGENTG_ACCOUNT, then to the default
                                  account.
  --help                          Show this message and exit.
```

## agentg skill

```
Usage: agentg skill [OPTIONS] COMMAND [ARGS]...

  The agent skill that teaches AI agents to use agentg.

Options:
  --help  Show this message and exit.

Commands:
  install  Put the skill bundled with this agentg version into <skills-dir>/agentg.
  remove   Remove the skill that skill install put into <skills-dir>/agentg, the copy or the...
  update   Install the skill again, as skill install does, into every folder skill install put...
```

## agentg skill install

```
Usage: agentg skill install [OPTIONS]

  Put the skill bundled with this agentg version into <skills-dir>/agentg. An agentg installed with
  Homebrew makes it a link to the skill of the installed formula, so brew upgrade updates the skill
  too, and the output names the link target under linked_to. Any other agentg copies the skill: run
  skill update after updating agentg, account list names a copy that fell behind.

Options:
  --skills-dir DIRECTORY  [default: (~/.claude/skills)]
  --help                  Show this message and exit.
```

## agentg skill remove

```
Usage: agentg skill remove [OPTIONS]

  Remove the skill that skill install put into <skills-dir>/agentg, the copy or the link, and forget
  the folder. A folder that skill install did not write to stays as it is. With Homebrew, run it
  before brew uninstall agentg, which leaves the link pointing nowhere.

Options:
  --skills-dir DIRECTORY  [default: (~/.claude/skills)]
  --help                  Show this message and exit.
```

## agentg skill update

```
Usage: agentg skill update [OPTIONS]

  Install the skill again, as skill install does, into every folder skill install put it into, and
  list those folders under updated. It installs nothing when skill install was never run, and skips
  a folder whose skill was deleted by hand. Run it after updating agentg, for example as the
  postinstall of agentg in mise.

Options:
  --help  Show this message and exit.
```

## agentg unban

```
Usage: agentg unban [OPTIONS] CHAT USER

  Lift the ban of a bot or user in a supergroup or a channel, and any restrictions they had. They do
  not come back by this: they can join again or be added. The reaction is collected in the chat, or
  in --watch. It returns at once unless --watch, --expect, --expect-button or --expect-silence asks
  it to collect the reaction, the same way send does.

Options:
  --watch TEXT          Collect the reaction in this chat instead of the one acted in, e.g. the
                        bot's private chat after an action in a group.
  --timeout FLOAT       Maximum seconds to wait. A last read of the chat follows it and takes up to
                        5 more when Telegram is slow.  [default: 15.0]
  --settle FLOAT        Seconds of silence, with the bot not typing, that end the wait.  [default:
                        1.0]
  --expect TEXT         Return as soon as a new or edited message contains this non-empty text, in
                        its text or in what its media says, such as a poll question or a file name,
                        or the toast of a pressed button or the emoji of a reaction put while it
                        waits does; fail otherwise.
  --expect-button TEXT  Return as soon as a new or edited message has a button whose label contains
                        this non-empty text; fail otherwise.
  --expect-silence      Succeed only if nothing happens within --timeout: no message, edit,
                        deletion, reaction or toast. Fails with history_not_read when the chat could
                        not be read to check it. Does not go with --expect or --expect-button.
  -a, --account TEXT    Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help                Show this message and exit.
```

## agentg unblock

```
Usage: agentg unblock [OPTIONS] PEER

  Unblock a bot or user. The bot gets a my_chat_member update with the status member. The Telegram
  app's Restart button sends /start after that; do it with send. The reaction is collected in the
  private chat with the bot, or in --watch. It returns at once unless --watch, --expect, --expect-
  button or --expect-silence asks it to collect the reaction, the same way send does.

Options:
  --watch TEXT          Collect the reaction in this chat instead of the one acted in, e.g. the
                        bot's private chat after an action in a group.
  --timeout FLOAT       Maximum seconds to wait. A last read of the chat follows it and takes up to
                        5 more when Telegram is slow.  [default: 15.0]
  --settle FLOAT        Seconds of silence, with the bot not typing, that end the wait.  [default:
                        1.0]
  --expect TEXT         Return as soon as a new or edited message contains this non-empty text, in
                        its text or in what its media says, such as a poll question or a file name,
                        or the toast of a pressed button or the emoji of a reaction put while it
                        waits does; fail otherwise.
  --expect-button TEXT  Return as soon as a new or edited message has a button whose label contains
                        this non-empty text; fail otherwise.
  --expect-silence      Succeed only if nothing happens within --timeout: no message, edit,
                        deletion, reaction or toast. Fails with history_not_read when the chat could
                        not be read to check it. Does not go with --expect or --expect-button.
  -a, --account TEXT    Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help                Show this message and exit.
```

## agentg vote

```
Usage: agentg vote [OPTIONS] PEER [MESSAGE_ID]

  Vote in a poll and collect the reaction, as a bot that asked for poll answers gets one. Without
  MESSAGE_ID it takes the newest of the last 10 messages that has a poll. --option is the zero-based
  index of an option, repeated for a poll with several answers; --retract takes the vote back. The
  output shows the poll after the vote under media: a quiz then tells the correct option and its
  solution.

Options:
  --option INTEGER RANGE  Zero-based index of an option.  [x>=0]
  --retract               Take the vote back.
  --no-wait               Return right after voting. Does not go with --watch or an expectation.
  --watch TEXT            Collect the reaction in this chat instead of the one acted in, e.g. the
                          bot's private chat after an action in a group.
  --timeout FLOAT         Maximum seconds to wait. A last read of the chat follows it and takes up
                          to 5 more when Telegram is slow.  [default: 15.0]
  --settle FLOAT          Seconds of silence, with the bot not typing, that end the wait.  [default:
                          1.0]
  --expect TEXT           Return as soon as a new or edited message contains this non-empty text, in
                          its text or in what its media says, such as a poll question or a file
                          name, or the toast of a pressed button or the emoji of a reaction put
                          while it waits does; fail otherwise.
  --expect-button TEXT    Return as soon as a new or edited message has a button whose label
                          contains this non-empty text; fail otherwise.
  --expect-silence        Succeed only if nothing happens within --timeout: no message, edit,
                          deletion, reaction or toast. Fails with history_not_read when the chat
                          could not be read to check it. Does not go with --expect or --expect-
                          button.
  -a, --account TEXT      Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help                  Show this message and exit.
```

## agentg wait

```
Usage: agentg wait [OPTIONS] PEER

  Collect the messages after a message id, those already in the chat and those that arrive, and
  their edits. An earlier message counts when it is edited or deleted while the command waits; what
  happened to it before the command started does not. In a private chat or a basic group a deletion
  counts only for a message the command read: one of the ten newest at or below --after that was
  still there at its first read, or one that came after. When the timeout cuts a long backlog short,
  last_id stops at the last message read. With --expect-silence, the command fails with
  history_not_read when Telegram did not give in time the messages it starts from or the ones past
  --after.

Options:
  --after INTEGER RANGE  Collect messages with a greater id.  [0<=x<=2147483646; required]
  --timeout FLOAT        Maximum seconds to wait. A last read of the chat follows it and takes up to
                         5 more when Telegram is slow.  [default: 15.0]
  --settle FLOAT         Seconds of silence, with the bot not typing, that end the wait.  [default:
                         1.0]
  --expect TEXT          Return as soon as a new or edited message contains this non-empty text, in
                         its text or in what its media says, such as a poll question or a file name,
                         or the toast of a pressed button or the emoji of a reaction put while it
                         waits does; fail otherwise.
  --expect-button TEXT   Return as soon as a new or edited message has a button whose label contains
                         this non-empty text; fail otherwise.
  --expect-silence       Succeed only if nothing happens within --timeout: no message, edit,
                         deletion, reaction or toast. Fails with history_not_read when the chat
                         could not be read to check it. Does not go with --expect or --expect-
                         button.
  -a, --account TEXT     Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help                 Show this message and exit.
```

## agentg whoami

```
Usage: agentg whoami [OPTIONS]

  Show the Telegram user of the account.

Options:
  -a, --account TEXT  Account name. Defaults to $AGENTG_ACCOUNT, then to the default account.
  --help              Show this message and exit.
```

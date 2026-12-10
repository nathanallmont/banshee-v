# Requirement: name bot

Status: draft for the owner's agreement (2026-12-10).

## Purpose

People on the mesh know each other by node names such as "Banshee⚡". The name bot lets anyone who wants to put their real first name to their companion, and lets others look it up. It only holds names that people chose to give it, and anyone can remove theirs at any time.

The bot is a new banshee-v role, `kind = "bot"`: its own identity, advert and airtime share on the shared radio, like the other roles. People talk to it by direct message.

## Acceptance criteria

| #    | Criterion |
| ---- | --------- |
| AC1  | Admin screen: Add role offers Name bot, with a node name (default "Names") and an airtime share. It adverts like a companion, carrying the banshee-v marker |
| AC2  | `name <first name>` by direct message saves that name against the sender's public key and replies "Saved: <name>. Anyone on the mesh can now look you up. Send 'forget me' to remove it." |
| AC3  | A first name is 1 to 20 letters, with hyphens and apostrophes allowed inside it. Anything else is refused with the rule, and nothing is saved |
| AC4  | `who is <node name>` (or `who <node name>`) replies with the first name of each opted-in node advertising that name ("Banshee⚡ is Nathan"). Matching ignores letter case, emoji, symbols and spaces, so `who is banshee` finds "Banshee⚡". When several nodes share the name, each gets its own line with the first 4 hex digits of its key. A node that hasn't opted in gets "Not listed" and nothing else, so the reply never shows whether the node is known |
| AC5  | `forget me` deletes the sender's entry at once, from the file too, and replies "Removed" |
| AC6  | `help`, or anything it doesn't recognise, replies with the three commands (`name <first name>`, `who is <node name>`, `forget me`) in one message |
| AC7  | Names are kept in `service.name_bot_file` (JSON, mode 600, written atomically) and survive restarts. Nothing else is kept: no message text, no who-asked-whom |
| AC8  | Only direct messages are answered. Channel messages, adverts and other packets are ignored |
| AC9  | Replies go through the airtime budget. When the bot's share is used up, replies wait; at most one reply per sender per 10 seconds, extras dropped |
| AC10 | The role card shows the number of names held and replies sent this hour; the admin screen can remove any single entry |

## Edge cases the tests must cover

| Case | Expected |
| ---- | -------- |
| `name` sent again | The new name replaces the old one |
| Command in any letter case, extra spaces | Understood |
| `who` for a node name the bot has never heard | "Not listed" |
| `who is banshee` when the node is "Banshee⚡" | Found |
| `who is banshee` when "Banshee⚡" and "BANSHEE" are both listed | Both, one line each with key digits |
| `forget me` from a node with no entry | "Removed" (the same reply, so it shows nothing) |
| Damaged names file at start | Logged; the bot starts with no names and keeps the damaged file aside |
| Name with an emoji or a digit | Refused (AC3) |
| A burst of 20 messages from one sender | One reply per 10 s; the rest dropped |

## Engineering review

| Check | Answer |
| ----- | ------ |
| Best approach | A banshee-v role built on openHop's companion (identity, contacts, messages) with a message handler in place of an app; no new radio code |
| Security and privacy | Opt-in only; first names only; removable by the person; no message logs. Anyone can read a listed name, and the opt-in reply says so. The name is tied to the sender's key, so nobody can list or remove a name for another node |
| Cost | None |
| Load | One more role: little CPU and memory; airtime capped by its share |
| Infrastructure | No new service; one optional settings key |
| Reliability | Atomic writes; a damaged file never stops the service |
| Reversibility | Remove the role; delete the names file |
| Risk | Someone could give a false name. The bot doesn't check names, and the help text says so |

Cost line: no cloud cost; small load on the Pi (one role); airtime within its share.

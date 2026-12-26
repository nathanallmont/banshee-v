# The app interface

A program on the same computer as banshee-v can use the radio through it: a bot, a sensor bridge, a mailbox. Each app is its own node on the mesh, with its own key, name, adverts and airtime share. banshee-v stays the only owner of the radio, so an app cannot get round the airtime limits.

This is version 1. Every address starts with `/v1/`.

## Set one up

1. On the admin screen, choose **Add role**, kind **App**, and give it a node name, an airtime share and a port. It adverts across the mesh when added and then every 12 hours; change that on its tile (0 is off). Its tile can also give it a location, as for any other node; it goes out in every advert, for anyone to see.
2. On its tile, under **Token**, give the admin password to show its token. Treat it as a password: whoever has it can send as the app. **New token** stops the old one at once.
3. The app connects to `http://127.0.0.1:<port>/v1/` with the header `Authorization: Bearer <token>`.

Only programs on the same computer can connect; room servers and repeaters cannot. The switch on the tile turns the app off: its connection ends and new ones fail until it is turned on again. Like any role, it starts again when banshee-v does.

## Requests

Bodies and answers are JSON.

| Request | What it does |
| --- | --- |
| `GET /v1/status` | The app's name and key, airtime used and its limit, and each role's state and packet counts |
| `GET /v1/map` | The mesh as banshee-v has heard it (README has the fields); 404 if no map is kept |
| `GET /v1/contacts` | Nodes the app can write to: those whose adverts it has heard |
| `GET /v1/channels` | The MeshCore channels it has joined |
| `POST /v1/channels` | Join one: `{"name": "Club", "key": "<32 hex characters>"}`. A `#hashtag` channel needs no key |
| `DELETE /v1/channels/<name>` | Leave one (write `#` as `%23`) |
| `POST /v1/messages` | Send text: `{"to": "<key or name>", "text": "..."}` or `{"channel": "Club", "text": "..."}` |
| `POST /v1/data` | Send banshee-v data (DATA-FORMAT.md): `{"kind": "test", "data": "<base64>"}`, with `"to": "<key>"` for one node or `"channel": "<name>"` for a private data channel; with neither it goes on the public one, which anyone can read. Readings, positions and statuses go as `compact`, short texts as `note` (both below) |
| `GET /v1/files` | Files offered on its private data channels, and its own (below) |
| `POST /v1/files` | Offer one: `{"channel": "Family", "name": "map.webp", "data": "<base64>"}`. The answer has its `id` |
| `POST /v1/files/<id>/get` | Ask for one that was offered |
| `GET /v1/files/<id>` | A file that is here whole: `name`, and `data` in base64 |
| `DELETE /v1/files/<id>` | Stop fetching or offering it, and forget it |
| `GET /v1/events` | A WebSocket for what comes in |

Names on the mesh are not unique and anyone can use any name, so use keys to tell nodes apart. Text is at most 160 bytes; on a channel the app's own name and two more characters count towards it.

Add `"class": "bulk"` to a message that can wait for a quiet moment; it is `"chat"` otherwise. Data goes at its kind's own class. Urgent is MeshCore's own, and not for apps.

A private data channel is one made under **Data channels** on the admin screen. An app may use only those named on its tile.

## Answers to a send

| Answer | Meaning |
| --- | --- |
| 200 `{"result": "sent"}` | It went out on the radio. That does not say it was received; for a direct message, `delivered` does (Events) |
| 200 `{"result": "held"}` | Bulk, waiting for a quiet channel; dropped if there is none within a minute |
| 429 `{"result": "refused", "reason": ..., "wait_s": 12.5}` | Not sent; try again after `wait_s` seconds. The reasons are `over_budget` (its airtime is used up), `queue_full`, `channel_busy` and `too_many_requests` |
| 413 | `never_fits`: the app's share is too small for this packet, ever |
| 503 | The radio is stopped or failed |
| 400, 404, 409 | The request is wrong; `error` says why |

An answer to a direct message that was sent or held also has an `id`, which its `delivered` event will carry.

An answer to data also has `pieces` (sent or held) and `of`. If a piece is refused, the rest are not sent.

## Events

Open the WebSocket, then say what you want:

```json
{"subscribe": ["messages", "channel:Club", "data:test"]}
```

The answer is `{"type": "subscribed", "topics": [...]}`, or `{"type": "error", "error": "..."}` and nothing changes. `unsubscribe` works the same way.

| Type | Fields |
| --- | --- |
| `message` | `from` (the sender's key), `name`, `text`, `time`, `snr` |
| `channel` | `channel`, `sender` (the name given, which proves nothing), `text`, `time`, `snr` |
| `delivered` | `id`, `to` (the key it went to): that node has your message. It does not say it was read |
| `advert` | `from`, `name`: a node was heard advertising, so it is likely in reach now. Subscribe to `adverts` |
| `file` | The fields under Files: one is new, or its `state` or `note` changed. Subscribe to `files` |
| `data` | `kind`, `via` (`public`, `channel`, `node` or `clear`), `channel`, `from` (a key, only when proven), `data` (base64; `compact` and `note` have their own fields instead) |

- One connection at a time: a new one ends the last.
- The newest 50 direct messages are kept while the app is not connected, and given when it next subscribes to `messages`. Older ones are dropped and counted on the tile. They are in memory only: restarting the app's role or banshee-v loses them. Channel messages and data are not kept.
- A first message to someone may go along a route banshee-v already knows. If it is not confirmed in about 6 to 12 seconds, banshee-v floods the same message itself; its `id` stays the same.
- No `delivered` after a minute or so means it is not known: the message or its confirmation was lost. Sending it again may deliver it twice. The event can come before the answer to the send does. The newest 64 sends are waited for, until the app's role restarts.
- `delivered` and `advert` are not kept while the app is not connected. A banshee-v without them answers `no such topic`.
- An app more than 100 events behind is disconnected.
- An app hears what others on the same computer send, messages and data, but never its own.

## Readings, positions and statuses

Send these as the kind `compact`: names and numbers go in, and banshee-v packs them, which takes roughly a quarter to a half less airtime than the same thing as text. Only programs on banshee-v can read them; to a MeshCore phone they are nothing.

```json
{
  "kind": "compact",
  "channel": "Family",
  "position": {"latitude": 53.0123, "longitude": -1.1987},
  "status": "arrived",
  "readings": {"temperature": 21.5, "humidity": 64},
  "only_if_changed": {"temperature": 0.5, "humidity": 2}
}
```

- Give a position, a status, readings, or any of them together. Send it to a private data `channel` or one node (`to`); the public channel is refused, as it would show anyone where you are.
- The statuses, and the measurements with their units, are listed under Compact in DATA-FORMAT.md. A value is rounded to its measurement's step.
- It goes as Bulk; add `"class": "chat"` if it cannot wait.
- `only_if_changed` is optional. A reading that has moved less than the number given since it last went there is left out, and named in the answer's `unchanged`. If nothing is left, nothing is sent and the answer is `{"result": "unchanged", ...}`. One that stays the same still goes about once an hour, so offer readings at least that often and silence means a fault.
- "need help" is a status, not an alarm: nothing says it arrived.

What an app subscribed to `data:compact` gets, besides the fields above:

| Field | |
| --- | --- |
| `sender`, `name` | The start of the sender's key, and its name if one contact fits |
| `shared` | True if more than one contact fits, so `name` is null |
| `position`, `status` | As sent, or null |
| `readings`, `units` | As sent, with each unit. One newer than this banshee-v has a number for a name, and no unit |

Without `from`, the sender is only what the message claims: anyone with the channel's key can say they are any node.

## Notes

Send a short text as the kind `note`, and banshee-v compresses it: `{"kind": "note", "channel": "Family", "text": "The road is flooded"}`. On made-up test messages in English this took about a quarter less airtime than sending them uncompressed. Only programs on banshee-v can read a note; to write to a phone, use `/v1/messages`.

- Up to 1,000 bytes of text, to a private data `channel` or one node (`to`), never the public channel. A long one goes in several packets.
- One that would not get smaller goes as it is; other languages gain less.
- It goes as Bulk; add `"class": "chat"` if it cannot wait.
- An app subscribed to `data:note` gets `text`, with `sender`, `name` and `shared` as above.

## Files

A file is at most 5,000 bytes, on a private data channel only. One small packet offers it, and its pieces go only when someone asks. They are always Bulk and use at most half the app's airtime share, so a big file on a small share can take hours. It pauses and carries on by itself.

| Field | |
| --- | --- |
| `id`, `channel`, `name`, `size` | The name is another person's word for it: never open a file, or use its name as a path, without checking it |
| `state` | `offered`, `getting`, `ready` (here whole) or `failed` |
| `mine` | True if this app offered it |
| `pieces`, `needed` | How many have come, of how many |
| `to_send`, `paused_min` | Pieces still to send, and minutes until it carries on if paused for airtime |
| `note` | Why it is paused or failed, or empty |
| `at` | When it was offered |

Files are kept in memory for 24 hours, 20 at most, and are gone when the app's role restarts. An app that has fetched one passes it on to others who ask.

## Limits

An app may make 20 requests a second (60 at once), and have 4 sends in hand and 4 packets queued for the radio.

## Versions

A change that would break an app gets a new number. Asking for one that is not served gives 410 and `{"versions": [1]}`.

## Example

[MeshNameBot](https://github.com/nathanallmont/MeshNameBot) is a whole app: a service of its own that reconnects, waits when it is refused, and installs beside banshee-v.

The shortest one answers every direct message with "Heard you". It needs `aiohttp`.

```python
import asyncio

import aiohttp


async def main(url: str, token: str) -> None:
    headers = {"Authorization": f"Bearer {token}"}
    async with aiohttp.ClientSession(url, headers=headers) as banshee:
        async with banshee.ws_connect("/v1/events") as events:
            await events.send_json({"subscribe": ["messages"]})
            async for event in events:
                message = event.json()
                if message["type"] != "message":
                    continue
                reply = {"to": message["from"], "text": "Heard you"}
                async with banshee.post("/v1/messages", json=reply) as answer:
                    print(await answer.json())


if __name__ == "__main__":
    asyncio.run(main("http://127.0.0.1:5010", "the token from the admin screen"))
```

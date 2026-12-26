# The banshee-v data format

How banshee-v nodes send data to each other inside packet types stock MeshCore already has, so other software can read and write it.

**Version 0.** Checked on the air on 2026-12-22: a repeater passed on all three packets, and nothing odd showed in the MeshCore app. banshee-v listens for it, and apps can send it; banshee-v sends none on its own yet. The data type below will change once a number is registered with MeshCore.

## Carriers

| For | MeshCore packet | Encrypted | Route | Envelope room |
| --- | --- | --- | --- | --- |
| Everyone with a channel's key | Group datagram, `GRP_DATA` (0x06) | With the channel's key | Flood or direct | 165 bytes |
| One node | Request, `REQ` (0x00), request code 0x00 | To that node | Flood or direct | 159 bytes |
| One banshee-v node, for data fine in the clear | `RAW_CUSTOM` (0x0F) | No | Direct only | 177 bytes |

What stock firmware does with each, from MeshCore's source (commit 0ec90837, 2026-12-10):

| Packet | Repeater | Companion |
| --- | --- | --- |
| `GRP_DATA` | Relays floods and direct packets, within its own hop, region and loop limits | Hands it to the app as channel data if it has the channel's key, else nothing |
| `REQ`, code 0x00 | The same | Nothing: no reply, and nothing to the app |
| `RAW_CUSTOM` | Relays direct packets; never a flood | Hands it to the app as raw data if it is the last hop |

A repeater does not relay a packet with the same payload as one of the last 160 it saw.

## Frame

In every carrier the envelope sits in one frame. Numbers of more than one byte are little-endian.

| Part | Bytes | Holds |
| --- | --- | --- |
| Data type | 2 | `0xFF42`, in MeshCore's range for development; a registered number will replace it |
| Length | 1 | Bytes that follow; the cipher pads with zeros, so anything after them is ignored |
| Receiver | 4, `RAW_CUSTOM` only | The start of the receiver's public key, counted in the length |
| Envelope | the rest | See below |

In a `REQ` the frame follows MeshCore's 4-byte time and 1-byte request code. A data type other than ours is another app's data: leave it alone.

## Envelope

| Part | Bytes | Holds |
| --- | --- | --- |
| Version and kind | 1 | Version in the top 2 bits (0), kind in the low 6 |
| Flags | 1 | See below |
| Message id | 2 | Set by the sender, a new one for each message |
| Piece number and count | 2, only when split | Number from 1, count from 2 to 255 |
| Data | the rest | The kind's own |

| Flag | Meaning |
| --- | --- |
| 0x01 | One piece of several |
| 0x02 | The last piece; its number equals the count |
| 0x04 | The data is compressed; how is the kind's own rule |
| 0x08 | The sender asks for an answer |
| 0x10 | Signed |
| 0x20 | Not used: 0 |
| 0xC0 | Attempt, 0 to 3: raise it when sending a piece again, or repeaters will drop the repeat |

| Kind | For | State |
| --- | --- | --- |
| 0 | Test: checks on the air | In use |
| 1 | Mailbox | Set aside |
| 2 | Note: a short text (below) | In use |
| 3 | Compact: readings, a position and a status (below) | In use |
| 4 | File: offers, requests and pieces of small files (below) | In use |

Drop a version, kind or flag you do not know, quietly.

## Pieces

- A message's pieces share its kind, id, count and the compressed, answer and signed flags. They may come in any order and more than once.
- Drop a message that is not whole 10 seconds per piece after its first piece came, or 60 seconds if that is longer.
- If two copies of one piece differ, drop the whole message: two senders have used one id, or one copy is forged.
- `GRP_DATA` and `RAW_CUSTOM` do not name the sender.

## Compact

Readings, a position and a status from one node, in as few bytes as they fit. It goes on a private channel or to one node, never on the public channel or in the clear, as it may say where someone is. Every message is whole in itself.

| Part | Bytes | Holds |
| --- | --- | --- |
| Layout and status | 1 | Top 3 bits: 0 for no position, 1 for a position; any other is a layout to drop. Low 5 bits: the status, 0 for none |
| Sender | 2 | The first two bytes of the sender's public key. Its name comes from its advert |
| Position, if the layout says so | 6 | Latitude, then longitude, each 3 bytes, signed: 8,388,607 is 90 degrees of latitude or 180 of longitude |
| Readings, any number | 3 each | The measurement's number (1), then its value (2, signed) in that measurement's steps |

| Status | |
| --- | --- |
| 1 | ok |
| 2 | on my way |
| 3 | arrived |
| 4 | delayed |
| 5 | need help |
| 6 | low battery |
| 7 | fault |
| 8 | all clear |

| Measurement | Name | Unit | One step |
| --- | --- | --- | --- |
| 1 | temperature | °C | 0.1 |
| 2 | humidity | % | 0.1 |
| 3 | pressure | hPa | 0.1 |
| 4 | battery_voltage | V | 0.01 |
| 5 | battery_percent | % | 1 |
| 6 | water_level | m | 0.01 |
| 7 | rain, in the last hour | mm | 0.1 |
| 8 | wind_speed | m/s | 0.1 |
| 9 | wind_direction, where it blows from | ° | 1 |
| 10 | count | | 1 |

- These numbers are fixed: new ones may be added, none is changed or used again. Keep a status or measurement you do not know as its number, and read the rest.
- Drop a message that ends part way through a position or reading, has one measurement twice, says nothing, has a coordinate of -8,388,608, or is marked compressed.
- On a channel the sender is only what the message claims. Two nodes can share their first two bytes.
- The encryption works in 16-byte blocks, and 9 bytes of data fit in a channel packet's first: a position with a status, or two readings. More bytes in the same block cost no more airtime.

For example, `01 8139 01d700` is "ok" and 21.5 °C from the node whose key starts `8139`.

## Note

A short text from one node. It goes on a private channel or to one node, never on the public channel or in the clear.

| Part | Bytes | Holds |
| --- | --- | --- |
| Sender | 2 | As in Compact |
| Model, only if compressed | 1 | The text model's number: 1 |
| Text | the rest | UTF-8, at most 1,000 bytes once unpacked, with no zero byte |

- Compress a note only if that makes it shorter, counting the model's byte; the envelope's flag 0x04 says which it is.
- Drop a note with no text, with text that is not UTF-8, has a zero byte or is too long, or with a model you do not have.

## File

A file of at most 5,000 bytes. It goes on a private channel only. Each message below is an envelope of its own, never split and never compressed: a lost piece does not lose the rest.

| Message | First byte | After the file's id |
| --- | --- | --- |
| Offer | 0 | Size (2, little-endian), then the name in UTF-8, at most 60 bytes |
| Want | 1 | How many pieces are still needed (1), and the first piece number to send (1) |
| Piece | 2 | Piece number (1, from 0 to 254), then the piece |
| Later | 3 | Minutes until the sender has airtime again (1) |

The id is the first 8 bytes of the SHA-256 of the file. It comes after the first byte in all four.

- A file of `size` bytes has `k = ceil(size / 151)` pieces, each `ceil(size / k)` bytes; the last is padded with zeros. These are numbers 0 to `k - 1`.
- Numbers `k` to 254 are spares. In GF(256) with polynomial 0x11D, spare `n` is the sum over each piece `j` below `k` of `piece[j] / (n xor j)`, byte by byte. Any `k` different numbers rebuild the file.
- Check the rebuilt file against its id, and give up on it if they differ. A channel does not prove who sent a piece.
- Send pieces only when asked: as many as needed and a quarter more, counting up from the number asked for (after 254 comes 0), with a gap after each for repeaters to pass it on.
- Whoever offered the file answers first. Anyone else who has it waits 30 to 60 seconds, and stays quiet if they hear a piece of it.
- Asked again while still sending, send what is left and only as many more as are missing.
- Still short after 3 minutes with nothing heard, ask again, 3 times at most. After a Later, wait that long as well; that ask does not count.
- Treat the name as text from a stranger: no folders, no control characters. Never open the file by itself.

## Compressed chat

Not an envelope: an ordinary MeshCore direct message (`TXT_MSG`, 0x02) between two chat nodes, whose text is compressed inside MeshCore's own encryption.

| Part | Bytes | Holds |
| --- | --- | --- |
| Time | 4 | As in any direct message |
| Type and attempt | 1 | The text type, 62, in the top 6 bits; the attempt in the low 2 |
| Text | the rest | Compressed with text model 1; at most 160 bytes once unpacked. The cipher's zeros after it change nothing |

- To read one, unpack it and treat the message as if it had come as plain text: type 0, with the same time and attempt. The confirmation is worked out from that, so it is the same as for plain text.
- Drop one that does not unpack, and do not confirm it. MeshCore nodes that do not know the type do the same.
- Send one only to a chat node whose advert says it is banshee-v, and only when the message then takes fewer of the cipher's 16-byte blocks.
- Not confirmed, send the message once more as plain text, with the same time and attempt. Older banshee-v versions carry the marker but cannot read type 62.

## Text model

The model guesses each byte from the three before it. Its guesses come from a fixed list of made-up messages, `src/banshee_v/notes-1.txt`, one a line. Both ends must hold the same list, byte for byte: it is never changed, and a better one gets a new number.

**Counts.** Put a zero byte before and after each message. For every byte after the first, count it against each run of 0, 1, 2 and 3 bytes just before it, as far as the message's start allows.

**Shares.** To guess the next byte, take the longest run of up to three bytes just before it that has a count; before the first byte the run is the zero byte. All divisions drop the remainder.

1. Start with a weight of 65,536 for each of the 256 bytes.
2. For the run of no bytes, then the last byte, then the last two, up to the longest: with `n` different bytes counted after the run, `t` counts in all and `c` for this byte, its weight becomes `(c * 16777216 + n * weight) / (t + n)`.
3. Each byte's share is its weight plus 1, and the shares lie end to end in byte order.

**Packing.** Start with the range from 0 to 1. For each byte of the text, then a zero byte, keep only the part of the range that is that byte's share of the total. The compressed text is the fewest bytes that, read as a big-endian fraction (`80` is a half), fall in the last range: its start counts as inside, its end does not. Use exact whole-number arithmetic, not floating point.

**Unpacking.** Follow the same shares, each time taking the byte whose part holds the fraction, until it is the zero byte.

For example, `The road is flooded` packs to `b2 e2 e4 76`.

## Signatures

A signed message's data starts with the sender's 32-byte public key and a 64-byte Ed25519 signature, before it is split. The signature covers, in order:

1. the 14 bytes `banshee-v data`
2. the version and kind byte
3. the flags byte, with only 0x04 and 0x08 kept
4. the message id
5. the data after the signature

Drop a message whose signature is wrong, and an unsigned one of a kind that must be signed. A signature does not say who the message was for or when it was sent, and anyone who hears a signed message can send it again. A kind that needs either must put it in its data.

## Channels

| Channel | Key |
| --- | --- |
| Public, the same in every install | `04ebd41879bc01b8858963047427d0b8` (the first 16 bytes of SHA-256 of `banshee-v public data`) |
| Private | 16 random bytes, shared by the operator |

Anyone can read the public channel and write to it, so treat what it carries as public and unproven unless it is signed. As in MeshCore, the channel byte in the packet is the first byte of the key's SHA-256.

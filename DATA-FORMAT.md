# The banshee-v data format

How banshee-v nodes send data to each other inside packet types stock MeshCore already has, so other software can read and write it.

**Version 0.** Checked on the air on 2026-12-22: a repeater passed on all three packets, and nothing odd showed in the MeshCore app. banshee-v listens for it; nothing sends it on its own yet. The data type below will change once a number is registered with MeshCore.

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
| 2 | Compact text | Set aside |
| 3 | Codebook | Set aside |
| 4 | File piece | Set aside |

Drop a version, kind or flag you do not know, quietly.

## Pieces

- A message's pieces share its kind, id, count and the compressed, answer and signed flags. They may come in any order and more than once.
- Drop a message that is not whole 10 seconds per piece after its first piece came, or 60 seconds if that is longer.
- If two copies of one piece differ, drop the whole message: two senders have used one id, or one copy is forged.
- `GRP_DATA` and `RAW_CUSTOM` do not name the sender.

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

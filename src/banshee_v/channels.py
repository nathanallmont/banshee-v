"""The channels a node has joined: joining and leaving, shared by apps and companions, and what a
companion's tile does with them (docs/requirements/companion-channels.md)."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import unicodedata
from collections.abc import Callable
from typing import Any

PUBLIC = "Public"
PUBLIC_SECRET = bytes.fromhex("8b3387e9c5cdea6ac9e5edbaa115cd72")  # MeshCore's own, known to all.
KEY_BYTES = 16
MAX_NAME_BYTES = 32  # The room MeshCore's app protocol has for a name.
_HEX_KEY = re.compile(rf"[0-9a-fA-F]{{{KEY_BYTES * 2}}}")
_REFS = secrets.token_bytes(32)  # New at each start, so a reference says nothing of the key.


class ChannelRefusedError(Exception):
    """Nothing was changed; the message says why."""


class ChannelsFullError(ChannelRefusedError):
    pass


def hashtag_key(name: str) -> str:
    """A MeshCore hashtag channel's key, which is made from its name."""
    return hashlib.sha256(name.encode()).digest()[:KEY_BYTES].hex()


def held(companion: Any) -> list[tuple[int, Any]]:
    """Each slot in use. An app removes a channel by blanking its name and key."""
    slots = range(companion.channels.max_channels)
    found = ((n, companion.channels.get(n)) for n in slots)
    return [(n, ch) for n, ch in found if ch is not None and (ch.name or any(ch.secret))]


def join(companion: Any, name: str, key: bytes, *, first: int = 0) -> int:
    """Put a channel in the first empty slot from this one on; no other channel moves."""
    taken = dict(held(companion))
    if name in (channel.name for channel in taken.values()):
        raise ChannelRefusedError("a channel already has that name")
    places = companion.channels.max_channels
    free = next((n for n in range(first, places) if n not in taken), None)
    if free is None:
        raise ChannelsFullError(f"at most {places} channels")
    companion.set_channel(free, name, key)
    companion.mark_changed()
    return free


def leave(companion: Any, index: int) -> None:
    companion.remove_channel(index)
    companion.mark_changed()


# The tile's part.


def _ref(index: int, channel: Any) -> str:
    what = b"\0".join((str(index).encode(), channel.name.encode(), bytes(channel.secret)))
    return hmac.new(_REFS, what, hashlib.sha256).hexdigest()[:32]


def find(companion: Any, ref: str) -> tuple[int, Any] | None:
    """The slot and channel a reference stands for, if they are still as they were."""
    for index, channel in held(companion):
        if hmac.compare_digest(_ref(index, channel).encode(), ref.encode(errors="replace")):
            return index, channel
    return None


def _padded(secret: bytes) -> bytes:
    return bytes(secret).ljust(32, b"\0")  # openHop holds a 16-byte key with zeros after it.


def _kind(channel: Any) -> str:
    secret = _padded(channel.secret)
    if secret == _padded(PUBLIC_SECRET):
        return "public"
    hashtag = channel.name.startswith("#") and secret == _padded(
        bytes.fromhex(hashtag_key(channel.name))
    )
    return "hashtag" if hashtag else "private"


def options(companion: Any) -> list[dict[str, str]]:
    """What the page is told: never a key. A reference stands for one slot, name and key."""
    channels = held(companion)
    names = [channel.name for _, channel in channels]
    return [
        {
            "ref": _ref(index, channel),
            "name": channel.name + (f" (slot {index})" if names.count(channel.name) > 1 else ""),
            "kind": _kind(channel),
        }
        for index, channel in channels
    ]


def _name(kind: str, name: str) -> str:
    name = name.strip()
    if kind == "hashtag" and not name.startswith("#"):
        name = f"#{name}"
    if name in ("", "#") or not name.strip("# "):
        raise ChannelRefusedError("type a name")
    if any(unicodedata.category(ch) in ("Cc", "Cs", "Zl", "Zp") for ch in name):
        raise ChannelRefusedError("the name has characters that can't be shown")
    if kind == "hashtag":
        if any(ch.isspace() for ch in name):
            raise ChannelRefusedError("a hashtag channel's name has no spaces")
        if "#" in name[1:]:
            raise ChannelRefusedError("a hashtag channel's name has one #, at the start")
    elif name.startswith("#"):
        raise ChannelRefusedError("a name that starts with # is for a hashtag channel")
    elif name.casefold() == PUBLIC.casefold():
        raise ChannelRefusedError("that name is for Public; choose Public instead")
    if (over := len(name.encode()) - MAX_NAME_BYTES) > 0:
        raise ChannelRefusedError(f"the name is {over} {'byte' if over == 1 else 'bytes'} too long")
    return name


def _joining(key: str) -> bytes:
    key = key.strip()
    if not _HEX_KEY.fullmatch(key):
        raise ChannelRefusedError(f"the key must be {KEY_BYTES * 2} hex characters")
    secret = bytes.fromhex(key)
    if not any(secret):
        raise ChannelRefusedError("the key can't be all zeros")
    if secret == PUBLIC_SECRET:
        raise ChannelRefusedError("that is Public's key; choose Public instead")
    return secret


def _saved(companion: Any, undo: Callable[[], Any]) -> None:
    """On the disk now, not at the next minute's save; undone if the disk refuses."""
    try:
        companion.save_now()
    except OSError:
        undo()
        companion.mark_changed()
        raise ChannelRefusedError("the disk refused the write") from None


def add(companion: Any, kind: str, name: str = "", key: str = "") -> str:
    """AC1: Public, a hashtag channel, or a private one joined or created; its name."""
    if kind == "public":
        name, secret = PUBLIC, PUBLIC_SECRET
    elif kind in ("hashtag", "join", "create"):
        name = _name(kind, name)
        if kind == "hashtag":
            secret = bytes.fromhex(hashtag_key(name))
        else:
            secret = _joining(key) if kind == "join" else secrets.token_bytes(KEY_BYTES)
    else:
        raise ChannelRefusedError("choose a kind of channel")
    for _, channel in held(companion):
        if _padded(channel.secret) == _padded(secret):
            raise ChannelRefusedError(f"already joined, as {channel.name or '(no name)'}")
    try:
        # AC7: slot 0 is Public's, where apps look for it.
        index = join(companion, name, secret, first=0 if kind == "public" else 1)
    except ChannelsFullError:
        places = companion.channels.max_channels
        if len(held(companion)) < places:
            raise ChannelRefusedError("the last free place is kept for Public") from None
        raise ChannelRefusedError(f"all {places} places are taken; remove one first") from None
    _saved(companion, lambda: companion.remove_channel(index))
    return name


def _still(companion: Any, ref: str) -> tuple[int, Any]:
    if (found := find(companion, ref)) is None:
        raise ChannelRefusedError("that channel has changed; look at the list again")
    return found


def remove(companion: Any, ref: str) -> str:
    index, channel = _still(companion, ref)
    leave(companion, index)
    _saved(companion, lambda: companion.set_channel(index, channel.name, channel.secret))
    return str(channel.name)


def key_of(companion: Any, ref: str) -> tuple[str, str]:
    """AC3: a private channel's name and key, to share it; the caller checks the password."""
    _, channel = _still(companion, ref)
    if _kind(channel) != "private":
        raise ChannelRefusedError("that channel is not private; it needs no key to join")
    secret = _padded(channel.secret)
    return channel.name, (secret if any(secret[KEY_BYTES:]) else secret[:KEY_BYTES]).hex()

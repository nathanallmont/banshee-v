"""Item 12: the banshee-v advert marker (docs/requirements/advert-marker.md)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]
from openhop_core.protocol.constants import ADVERT_FLAG_IS_CHAT_NODE
from openhop_core.protocol.identity import LocalIdentity
from openhop_core.protocol.packet import Packet
from openhop_core.protocol.packet_builder import PacketBuilder

from banshee_v import guest_config
from banshee_v.advert import send_built_advert
from banshee_v.files import in_background
from banshee_v.marker import MARK, MarkedNodes, read_advert
from banshee_v.send_rules import OwnPackets, repeater_rule
from banshee_v.switch import TxResult
from test_guest_config import VALUES
from test_guest_config import setup as guest_setup
from test_repeater_rule import Clock, relayed

NODE = LocalIdentity(bytes(range(5, 37)))
STRANGER = LocalIdentity(bytes(range(1, 33)))
REPEATER = LocalIdentity(bytes(range(2, 34)))
ANON_REQ = 0x07


def advert(identity: LocalIdentity, feature2: int = 0, lat: float = 0.0, lon: float = 0.0) -> bytes:
    packet = PacketBuilder.create_advert(
        identity, "node", lat, lon, feature2=feature2, flags=ADVERT_FLAG_IS_CHAT_NODE
    )
    return bytes(packet.write_to())


def forged(packet: bytes) -> bytes:
    """The same advert with one signature byte changed."""
    parsed = Packet()
    parsed.read_from(packet)
    payload = bytearray(parsed.get_payload())
    payload[40] ^= 0xFF
    parsed.payload = bytes(payload)
    parsed.payload_len = len(payload)
    return bytes(parsed.write_to())


class Radio:
    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self.last_result: TxResult | None = None

    async def send(self, data: bytes) -> dict[str, float]:
        self.sent.append(data)
        self.last_result = TxResult("sent")
        return {}


def anon_req(identity: LocalIdentity) -> bytes:
    """An anonymous request: destination hash, then the sender's whole public key."""
    header = (ANON_REQ << 2) | 0x02  # Direct route.
    key: bytes = identity.get_public_key()
    body = b"\x77" + key + b"\x00" * 20
    return bytes([header, 0]) + body


def test_the_mark_is_banshee_vs_two_bytes() -> None:
    assert MARK == 0x5642


def test_a_marked_advert_names_its_key() -> None:
    found = read_advert(advert(NODE, MARK))
    assert found is not None
    assert found.key == NODE.get_public_key()
    assert found.marked


def test_an_unmarked_advert_is_not_a_banshee_v_node() -> None:
    found = read_advert(advert(NODE))
    assert found is not None and not found.marked


def test_feature_2_with_another_value_is_not_a_banshee_v_node() -> None:
    found = read_advert(advert(NODE, 0x1234))
    assert found is not None and not found.marked


def test_a_marked_advert_with_a_bad_signature_is_ignored() -> None:
    assert read_advert(forged(advert(NODE, MARK))) is None


def test_location_and_marker_are_both_read() -> None:
    found = read_advert(advert(NODE, MARK, lat=51.5, lon=-0.12))
    assert found is not None and found.marked
    assert found.location == (51.5, -0.12)


def test_other_packets_and_junk_are_not_adverts() -> None:
    assert read_advert(anon_req(NODE)) is None
    assert read_advert(b"\xff") is None


def test_marked_nodes_are_kept_and_an_unmarked_advert_forgets_them() -> None:
    marked = MarkedNodes()
    marked.heard(advert(NODE, MARK), -80, 5.0)
    assert NODE.get_public_key() in marked
    marked.heard(advert(STRANGER), -80, 5.0)
    assert STRANGER.get_public_key() not in marked
    marked.heard(forged(advert(STRANGER, MARK)), -80, 5.0)
    assert STRANGER.get_public_key() not in marked
    marked.heard(advert(NODE), -80, 5.0)  # The marker was taken off.
    assert NODE.get_public_key() not in marked


def test_the_record_of_marked_nodes_stays_bounded() -> None:
    marked = MarkedNodes(limit=3)
    for n in range(5):
        marked.heard(advert(LocalIdentity(bytes([n + 40]) * 32), MARK), None, None)
    assert len(marked) == 3


def test_ac4_the_repeater_relays_a_marked_node_once_and_never_our_own() -> None:
    clock = Clock()
    own = OwnPackets(clock=clock)
    allowed = repeater_rule(own, clock=clock)
    for packet in (advert(NODE, MARK), anon_req(NODE), advert(STRANGER)):
        assert allowed(relayed(packet))
        assert not allowed(relayed(packet))
    ours = advert(REPEATER, MARK)
    own.note(ours)
    assert not allowed(relayed(ours))


def test_ac6_others_are_listed_with_how_they_were_last_heard() -> None:
    clock = Clock()
    marked = MarkedNodes(wall=lambda: 1_800_000_000 + clock.now)
    marked.heard(advert(STRANGER, MARK), -80, 7.0)
    clock.now += 120
    marked.heard(relayed(advert(NODE, MARK)), -80, 3.0)
    marked.heard(advert(REPEATER, MARK), -80, 5.0)
    shown = marked.snapshot(ours=[REPEATER.get_public_key()])
    assert shown["count"] == 2
    first, second = shown["nodes"]
    assert first["key"] == NODE.get_public_key().hex() and first["hops"] == 1
    assert (second["name"], second["kind"], second["hops"], second["snr"]) == (
        "node",
        "companion",
        0,
        7.0,
    )
    assert second["at"] < first["at"]
    json.dumps(shown)


def test_ac6_a_copy_passed_on_does_not_hide_that_it_was_heard_directly() -> None:
    clock = Clock()
    marked = MarkedNodes(wall=lambda: 1_800_000_000 + clock.now)
    heard = advert(NODE, MARK)
    for first, second in ((heard, relayed(heard)), (relayed(heard), heard)):
        clock.now += 1000
        marked.heard(first, -80, 7.0)
        clock.now += 3
        marked.heard(second, -80, 7.0)
        assert marked.snapshot()["nodes"][0]["hops"] == 0
    clock.now += 1000
    marked.heard(relayed(heard), -80, 2.0)  # Later on it is out of direct range.
    assert marked.snapshot()["nodes"][0]["hops"] == 1


def test_ac6_names_are_kept_after_a_restart(tmp_path: Path) -> None:
    file = tmp_path / "marked.json"
    first = MarkedNodes()
    first.keep_in(file)
    first.heard(advert(NODE, MARK), -80, 7.0)
    first.heard(advert(STRANGER, MARK), -80, 7.0)
    first.heard(advert(STRANGER), -80, 7.0)  # No longer marked.
    in_background(lambda: None).result()  # Written by now.
    second = MarkedNodes()
    second.keep_in(file)
    assert second.snapshot() == first.snapshot()
    assert [n["name"] for n in second.snapshot()["nodes"]] == ["node"]
    assert isinstance(json.loads(file.read_text("utf-8")), list)  # As earlier versions read it.


def test_ac6_a_node_kept_before_names_were_or_a_damaged_file_still_lists(tmp_path: Path) -> None:
    file, key = tmp_path / "marked.json", NODE.get_public_key().hex()
    file.write_text(json.dumps([key]), "utf-8")
    for junk in (None, "not json", "[]", "7", '{"zz": {}}', f'{{"{key}": {{"at": "x"}}}}'):
        if junk is not None:
            (tmp_path / "marked-seen.json").write_text(junk, "utf-8")
        marked = MarkedNodes()
        marked.keep_in(file)
        (one,) = marked.snapshot(name_of=lambda k: "From contacts" if k == key else None)["nodes"]
        assert (one["name"], one["at"], one["hops"]) == ("From contacts", None, None)


def test_ac6_the_card_is_written_at_most_hourly_while_only_the_time_moves(tmp_path: Path) -> None:
    clock = Clock()
    marked = MarkedNodes(wall=lambda: 1_800_000_000 + clock.now)
    marked.keep_in(tmp_path / "marked.json")
    seen = tmp_path / "marked-seen.json"

    def written() -> bool:
        in_background(lambda: None).result()
        found = seen.exists()
        seen.unlink(missing_ok=True)
        return found

    marked.heard(advert(NODE, MARK), -80, 7.0)
    assert written()
    clock.now += 600
    marked.heard(advert(NODE, MARK), -80, 7.0)
    assert not written()
    clock.now += 3600
    marked.heard(advert(NODE, MARK), -80, 7.0)
    assert written()


def test_ac6_the_list_shown_is_bounded_and_so_is_what_is_kept() -> None:
    marked = MarkedNodes(limit=60)
    for n in range(70):
        marked.heard(advert(LocalIdentity(bytes([n + 40]) * 32), MARK), None, None)
    shown = marked.snapshot()
    assert (shown["count"], len(shown["nodes"]), len(marked._seen)) == (60, 50, 60)


def test_a_guest_advert_built_by_banshee_v_carries_the_mark() -> None:
    radio = Radio()
    seed = bytes(range(32))
    asyncio.run(send_built_advert(radio, seed, "Repeater", 0x02, flood=True))  # type: ignore[arg-type]
    found = read_advert(radio.sent[0])
    assert found is not None and found.marked
    assert found.key == LocalIdentity(seed).get_public_key()


def test_a_guest_config_carries_the_mark_on_first_start_and_after(tmp_path: Path) -> None:
    for rule in ("repeater", "room_server"):
        folder = tmp_path / rule
        folder.mkdir()
        template, out, secrets = guest_setup(folder, rule)  # The first start.
        assert yaml.safe_load(out.read_text("utf-8"))["mesh"]["advert_feature2"] == MARK
        kept = yaml.safe_load(out.read_text("utf-8"))
        kept["mesh"] = {"advert_feature2": 0, "default_region": "uk"}
        out.write_text(yaml.safe_dump(kept), "utf-8")
        guest_config.prepare(template, out, VALUES, secrets, rule)
        mesh = yaml.safe_load(out.read_text("utf-8"))["mesh"]
        assert mesh == {
            "advert_feature2": MARK,
            "default_region": "uk",
            "software_name": guest_config.software_name(),
        }


def test_a_companion_marks_its_adverts_new_or_from_saved_state(tmp_path: Path) -> None:
    from banshee_v.companion_state import PersistentCompanion
    from banshee_v.import_meshcore import import_backup
    from fake_radio import FakeRadio
    from test_companion_state import backup, companion_role, state_path

    async def body(state_file: Path, key: bytes) -> bytes:
        companion = PersistentCompanion(
            FakeRadio(), LocalIdentity(key), node_name="node", state_file=state_file
        )
        assert companion.prefs.advert_feature2 == MARK
        raw = companion.export_contact()
        assert raw is not None
        return bytes(raw)

    fresh = asyncio.run(body(tmp_path / "new.json", bytes(range(32))))
    role = companion_role(tmp_path)
    import_backup(role, backup())
    saved = asyncio.run(body(state_path(tmp_path), role.key_file.read_bytes()))
    for raw in (fresh, saved):
        found = read_advert(raw)
        assert found is not None and found.marked


def test_the_service_feeds_every_packet_heard_to_the_marked_nodes_and_echoes() -> None:
    from banshee_v.marker import MARKED_NODES
    from banshee_v.service import on_heard

    got: list[bytes] = []

    class Echoes:
        def heard(self, packet: bytes, rssi: int | None, snr: float | None) -> None:
            got.append(packet)

    marked = advert(LocalIdentity(bytes(range(9, 41))), MARK)
    on_heard(Echoes())(marked, -90, 1.0)  # type: ignore[arg-type]
    assert got == [marked]
    assert LocalIdentity(bytes(range(9, 41))).get_public_key() in MARKED_NODES
    on_heard(None)(b"\xff", None, None)  # No echo tracker: still fine.


def test_marked_nodes_are_saved_and_read_back_after_a_restart(tmp_path: Path) -> None:
    file = tmp_path / "marked.json"
    first = MarkedNodes()
    first.keep_in(file)
    first.heard(advert(NODE, MARK), None, None)
    first.heard(advert(STRANGER, MARK), None, None)
    first.heard(advert(STRANGER), None, None)  # Forgotten, and the file says so.
    in_background(lambda: None).result()  # Written by now.
    second = MarkedNodes()
    second.keep_in(file)
    assert NODE.get_public_key() in second
    assert STRANGER.get_public_key() not in second
    assert len(second) == 1


def test_the_file_is_written_only_when_the_record_changes(tmp_path: Path) -> None:
    file = tmp_path / "marked.json"
    marked = MarkedNodes()
    marked.keep_in(file)
    marked.heard(advert(STRANGER), None, None)  # Unmarked and unknown: nothing to keep.
    in_background(lambda: None).result()  # Written by now.
    assert not file.exists()


def test_a_damaged_file_starts_an_empty_record(tmp_path: Path) -> None:
    for junk in ("not json", '{"keys": "x"}', '["zz"]', '["' + "ab" * 31 + '"]'):
        file = tmp_path / "marked.json"
        file.write_text(junk, "utf-8")
        marked = MarkedNodes()
        marked.keep_in(file)
        assert len(marked) == 0
        marked.heard(advert(NODE, MARK), None, None)  # And it is replaced by a good one.
        in_background(lambda: None).result()  # Written by now.
        again = MarkedNodes()
        again.keep_in(file)
        assert NODE.get_public_key() in again


def test_the_saved_record_keeps_its_limit(tmp_path: Path) -> None:
    file = tmp_path / "marked.json"
    marked = MarkedNodes()
    marked.keep_in(file)
    for n in range(5):
        marked.heard(advert(LocalIdentity(bytes([n + 60]) * 32), MARK), None, None)
    in_background(lambda: None).result()  # Written by now.
    small = MarkedNodes(limit=2)
    small.keep_in(file)
    newest = LocalIdentity(bytes([64]) * 32).get_public_key()
    assert len(small) == 2 and newest in small


def test_the_marked_nodes_file_is_set_in_the_service_table(tmp_path: Path) -> None:
    from banshee_v.settings import load_settings
    from test_settings_keys import GOOD, write

    assert load_settings(write(tmp_path, GOOD)).marked_nodes_file is None
    text = GOOD.replace(
        "health_interval_s = 30\n", 'health_interval_s = 30\nmarked_nodes_file = "m.json"\n'
    )
    assert load_settings(write(tmp_path, text)).marked_nodes_file == tmp_path / "m.json"


def test_ac6_the_screen_lists_others_and_leaves_out_our_own(
    monkeypatch: Any, tmp_path: Path
) -> None:
    from banshee_v.settings import load_settings
    from banshee_v.web import console as web_console
    from banshee_v.web.console_page import console_body
    from test_web_console import settings_file

    marked = MarkedNodes()
    monkeypatch.setattr(web_console, "MARKED_NODES", marked)
    console = web_console.Console(
        None, load_settings(settings_file(tmp_path)), airtime_used_s=lambda: 0.0
    )
    marked.heard(advert(NODE, MARK), -80, 7.0)
    marked.heard(advert(REPEATER, MARK), -80, 7.0)
    monkeypatch.setattr(console.data, "own_keys", lambda: [REPEATER.get_public_key()])
    snapshot = console.snapshot()
    assert [n["key"] for n in snapshot["tagged"]["nodes"]] == [NODE.get_public_key().hex()]
    assert 'data-list="tagged"' in console_body(snapshot, "token")

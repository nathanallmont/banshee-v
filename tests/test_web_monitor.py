"""Item 24 on the admin screen: charts, alerts, rules and this computer's card."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from aiohttp.test_utils import TestClient, TestServer

from banshee_v.alerts import AlertRules
from banshee_v.classes import BULK
from banshee_v.settings import load_settings
from banshee_v.web.app import build_app
from banshee_v.web.auth import AdminStore, Lockout, Sessions
from banshee_v.web.console import Console
from test_control import started
from test_monitor import Bench
from test_web_console import PASSWORD, run


def screen(tmp_path: Path, body: Any) -> None:
    async def main() -> None:
        control, manager, budget, _ = await started(tmp_path)
        bench = Bench(tmp_path / "history.db")
        await bench.monitor.begin()
        bench.monitor.attach(manager.health, budget)
        console = Console(manager, control.settings, airtime_used_s=budget.used_s, control=control)
        console.monitor = bench.monitor
        store = AdminStore(tmp_path / "admin.json")
        store.complete_setup(PASSWORD)
        async with TestClient(TestServer(build_app(store, Sessions(), Lockout(), console))) as http:
            for path in ("/alerts", "/history/host", "/history/roles/companion"):
                away = await http.get(path, allow_redirects=False)
                assert away.status == 303  # Sign in first.
            page = await (await http.get("/sign-in")).text()
            form = {"csrf": _found("csrf", page), "password": PASSWORD}
            await http.post("/sign-in", data=form)
            home = await (await http.get("/")).text()
            await body(http, bench, control, home)
        await manager.stop_all()
        await bench.monitor.end()

    asyncio.run(main())


def _found(name: str, page: str) -> str:
    found = re.search(rf'name="{name}" value="([^"]+)"', page)
    assert found
    return found.group(1)


def test_ac3_ac12_the_charts_get_their_figures(tmp_path: Path) -> None:
    async def body(http: Any, bench: Bench, control: Any, home: str) -> None:
        assert 'data-history="/history/roles/companion"' in home
        assert 'data-history="/history/host"' in home
        await bench.on(60)
        await bench.on(60)
        for path, key in (("/history/roles/companion", "heard"), ("/history/host", "cpu")):
            found = await (await http.get(path + "?span=week")).json()
            assert found["step_min"] == 60 and any(n is not None for n in found[key])
            assert (await http.get(path + "?span=year")).status == 404
        assert (await http.get("/history/roles/nobody")).status == 404

    screen(tmp_path, body)


def test_ac10_a_history_that_cannot_be_read_says_so(tmp_path: Path) -> None:
    async def body(http: Any, bench: Bench, control: Any, home: str) -> None:
        await bench.monitor.end()
        answer = await http.get("/history/host")
        assert answer.status == 503
        assert "can't be read" in (await answer.json())["message"]

    screen(tmp_path, body)


def test_ac4_ac7_ac11_what_the_page_is_told(tmp_path: Path) -> None:
    async def body(http: Any, bench: Bench, control: Any, home: str) -> None:
        bench.monitor.refused("companion", "over_role_share", BULK)
        await bench.on(5)
        events = await http.get("/events")
        line = b""
        while not line.startswith(b"data: "):
            line = await asyncio.wait_for(events.content.readline(), 5)
        events.close()
        told = json.loads(line[6:])
        assert [role["refused_hour"] for role in told["roles"]] == [1, 0]
        assert told["host"]["memory"] == 20.0
        (now,) = told["alerts"]["active"]
        assert "used up its airtime share" in now["text"]
        listed = (await (await http.get("/alerts")).json())["alerts"]
        assert listed == [now]

    screen(tmp_path, body)


def test_ac9_the_rules_are_saved_from_the_screen(tmp_path: Path) -> None:
    async def body(http: Any, bench: Bench, control: Any, home: str) -> None:
        form = {
            "csrf": _found("csrf", home),
            "version": control.version(),
            "share_percent": "80",
            "total_percent": "0",
            "quiet_minutes": "60",
            "hot_c": "70",
            "disk_free_percent": "5",
            "radio": "on",
            "crash": "on",
            "restart": "off",
            "power": "on",
        }
        answer = await http.post("/alerts/rules", data=form)
        assert (answer.status, (await answer.json())["message"]) == (200, "Saved.")
        wanted = AlertRules(80, 0, 60, 70, 5, restart=False)
        assert control.settings.alerts == load_settings(control.file.path).alerts == wanted
        assert not control.restart.is_set()
        page = await (await http.get("/")).text()
        assert re.search(r'name="hot_c"[^>]*value="70"', page)
        form |= {"version": control.version(), "hot_c": "20"}
        refused = await http.post("/alerts/rules", data=form)
        assert refused.status == 400
        assert "hot_c must be 40 to 100" in (await refused.json())["message"]
        assert (await http.post("/alerts/rules", data=form | {"csrf": "x"})).status == 403

    screen(tmp_path, body)


def test_a_console_with_no_monitor_shows_none_of_it(tmp_path: Path) -> None:
    async def body(client: Any, csrf: str, home: str) -> None:
        for part in ("data-history", 'data-panel="alerts"', "This computer over time"):
            assert part not in home
        assert (await client.get("/alerts")).status == 404

    run(tmp_path, body)

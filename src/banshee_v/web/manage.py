"""Routes that change the setup (AC15): thin handlers over control and edits, JSON replies."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote

from aiohttp import web

from banshee_v import edits, identity, ports
from banshee_v.control import Control
from banshee_v.files import on_disk
from banshee_v.keys import load_or_create_token
from banshee_v.presets import CUSTOM, PRESETS
from banshee_v.settings_file import SettingsConflictError, SettingsDamagedError
from banshee_v.site_link import SiteLink
from banshee_v.web.auth import AuthError, WrongCodeError
from banshee_v.web.keys import CONSOLE, COOKIE, LOCKOUT, SESSIONS, STORE

log = logging.getLogger(__name__)
Form = dict[str, str]
Action = Callable[[web.Request, Control, Form], Awaitable[str]]


def reply(message: str, status: int = 200, *, reload: bool = False) -> web.Response:
    return web.json_response(
        {"ok": status == 200, "message": message, "reload": reload}, status=status
    )


async def _form(request: web.Request) -> Form:
    posted = await request.post()
    return {key: value for key, value in posted.items() if isinstance(value, str)}


def changing(action: Action, *, reload: bool = True) -> Callable[[web.Request], Awaitable[Any]]:
    """Run one change; every refusal is a plain message and leaves the setup as it was (AC4)."""

    async def handler(request: web.Request) -> web.StreamResponse:
        control = request.app[CONSOLE].control if CONSOLE in request.app else None
        if control is None:
            raise web.HTTPNotFound()
        try:
            message = await action(request, control, await _form(request))
        except KeyError:
            raise web.HTTPNotFound() from None
        except SettingsConflictError as err:
            return reply(f"Not saved: {err}.", 409)
        except SettingsDamagedError as err:
            return reply(f"Not saved: {err}. Fix the file by hand.", 409)
        except (ValueError, AuthError) as err:
            return reply(f"Not saved: {err}.", 400)
        except OSError as err:
            log.error("settings save failed: %s", err)
            return reply(f"Not saved: the disk refused the write ({err.strerror}).", 507)
        log.info("admin %s from %s", request.path, request.remote)
        return reply(message, reload=reload)

    return handler


def _version(form: Form) -> str:
    return form.get("version", "")


async def edit_role(request: web.Request, control: Control, form: Form) -> str:
    name = request.match_info["name"]
    interval, hops = form.get("advert_interval_hours", ""), form.get("max_hops", "")
    typed = form.get("node_name")
    if typed == form.get("node_name_shown"):
        typed = None  # Left as it was, so a name given in the MeshCore app since then stays.
    bots = request.app[CONSOLE].bots
    if typed and bots is not None:
        await asyncio.to_thread(bots.check_rename, name, typed)
    edit = edits.edit_role(
        name,
        node_name=typed,
        share=edits.number(form.get("share", ""), "share") / 100 if form.get("share") else None,
        advert_interval_hours=edits.whole(interval, "advert interval") if interval else None,
        max_hops=edits.whole(hops, "hop limit") if hops else None,
        data_channels=form.get("data_channels"),
    )
    return await control.change(_version(form), edit, renamed="" if typed is None else name)


async def set_location(request: web.Request, control: Control, form: Form) -> str:
    name = request.match_info["name"]
    at = (
        edits.number(form.get("latitude", ""), "latitude"),
        edits.number(form.get("longitude", ""), "longitude"),
    )
    return await control.set_location(name, at, _version(form))


async def room_passwords(request: web.Request, control: Control, form: Form) -> str:
    return await control.set_room_passwords(
        request.match_info["name"],
        form.get("admin_password") or None,
        form.get("guest_password") or None,
    )


async def clear_location(request: web.Request, control: Control, form: Form) -> str:
    return await control.set_location(request.match_info["name"], None, _version(form))


async def phone_access(request: web.Request, control: Control, form: Form) -> str:
    on = form.get("access") == "on"
    edit = edits.phone_access(request.match_info["name"], on, form.get("allow", ""))
    return await control.change(_version(form), edit)


async def allow_address(request: web.Request, control: Control, form: Form) -> str:
    return await control.allow_address(request.match_info["name"], form.get("address", ""))


async def remove_role(request: web.Request, control: Control, form: Form) -> str:
    name = request.match_info["name"]
    await control.change(_version(form), edits.remove_role(name))
    return f"{name} removed; its key and state files are kept."


def _role_name(
    control: Control, form: Form, node_name: str, kind: str, *, unused: bool = False
) -> str:
    """The role name from the form if sent, else made from the node name."""
    given = form.get("name", "").strip()
    return given or edits.role_name_for(control.settings, node_name, kind, unused=unused)


async def add_role(request: web.Request, control: Control, form: Form) -> str:
    await asyncio.to_thread(
        ports.check, control.settings, edits.whole(form.get("port", ""), "port")
    )
    name = _role_name(control, form, form.get("node_name", ""), form.get("kind", ""))
    edit = edits.add_role(
        control.settings,
        form.get("kind", ""),
        name,
        form.get("node_name", ""),
        edits.whole(form.get("port", ""), "port"),
        edits.number(form.get("share", ""), "share") / 100,
    )
    undo = None
    if form.get("kind") in ("room_server", "repeater"):
        undo = await on_disk(
            control.save_new_room_passwords,
            name,
            form.get("admin_password", ""),
            form.get("guest_password", ""),
        )
    try:
        return await control.change(_version(form), edit)
    except BaseException:
        if undo is not None:
            await on_disk(undo)  # Console security AC3: a refused add leaves no passwords behind.
        raise


async def edit_radio(request: web.Request, control: Control, form: Form) -> str:
    amplifier = {"on": True, "off": False}.get(form.get("receive_amplifier", ""))
    preset = form.get("preset", "")
    custom = None
    if preset == CUSTOM:
        custom = edits.Custom(
            frequency_hz=round(
                edits.number(form.get("frequency_mhz", ""), "frequency") * 1_000_000
            ),
            bandwidth_hz=edits.number(form.get("bandwidth_khz", ""), "bandwidth") * 1000,
            spreading_factor=edits.whole(form.get("spreading_factor", ""), "spreading factor"),
            coding_rate=edits.whole(form.get("coding_rate", ""), "coding rate"),
        )
    edit = edits.edit_radio(
        preset=preset,
        custom=custom,
        tx_power_dbm=edits.whole(form.get("tx_power_dbm", ""), "power"),
        receive_amplifier=amplifier,
    )
    size = PRESETS[preset].path_hash_size if preset in PRESETS else None
    return await control.change_radio(_version(form), edit, size)


async def edit_airtime(request: web.Request, control: Control, form: Form) -> str:
    """Item 17 AC6: the limits as percentages; saved, then applied with no radio restart."""
    edit = edits.airtime_limits(
        edits.number(form.get("bulk_ceiling", ""), "bulk ceiling") / 100,
        edits.number(form.get("chat_ceiling", ""), "chat ceiling") / 100,
        edits.number(form.get("node_part", ""), "per-node part") / 100,
    )
    return await control.change(_version(form), edit)


async def restart_radio(request: web.Request, control: Control, form: Form) -> str:
    await control.restart_radio()
    return "The radio is restarting; every role is back on the air in a few seconds."


async def change_password(request: web.Request) -> web.StreamResponse:
    """AC15: needs the current password; wrong ones count toward the sign-in lock."""
    try:
        return reply(await _new_password(request, await _form(request)))
    except AuthError as err:
        return reply(f"Not changed: {err}", 400)


async def _new_password(request: web.Request, form: Form) -> str:
    lockout = request.app[LOCKOUT]
    if lockout.locked_for(request.remote):
        raise AuthError("too many wrong passwords; wait and try again.")
    if form.get("new", "") != form.get("confirm", ""):
        raise AuthError("the two new passwords differ.")
    try:
        store = request.app[STORE]
        await asyncio.to_thread(store.change_password, form.get("current", ""), form["new"])
    except WrongCodeError:
        lockout.failed(request.remote)
        raise
    lockout.succeeded(request.remote)
    ended = request.app[SESSIONS].end_others(request.cookies.get(COOKIE, ""))
    log.info("admin password changed from %s; %d other sessions ended", request.remote, ended)
    return "Password changed. Every other browser is signed out."


def _control(request: web.Request) -> Control:
    control = request.app[CONSOLE].control if CONSOLE in request.app else None
    if control is None:
        raise web.HTTPNotFound()
    return control


def _download(text: str, filename: str, kind: str, ascii_name: str | None = None) -> web.Response:
    """A file for the browser to save; the headers middleware marks it never to be cached."""
    return web.Response(
        text=text,
        content_type=kind,
        headers={"Content-Disposition": disposition(filename, ascii_name or filename)},
    )


# Characters no file name may hold on Windows, macOS or Linux.
UNSAFE_IN_FILE_NAME = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]')


def backup_file_name(node_name: str, role: str) -> tuple[str, str]:
    """A backup's file name from the node's name, and a plain-ASCII one for old browsers.

    The role's name stands in when the node's name leaves nothing usable.
    """

    def tidy(text: str) -> str:
        return re.sub(r"\s+", " ", UNSAFE_IN_FILE_NAME.sub("-", text)).strip(" .")

    full = tidy(node_name) or role
    plain = tidy(full.encode("ascii", "ignore").decode()) or role
    return f"{full}-backup.json", f"{plain}-backup.json"


def disposition(filename: str, ascii_name: str) -> str:
    """Content-Disposition naming the file in UTF-8 (RFC 6266), with a plain fallback."""
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"


async def _password_again(request: web.Request) -> web.Response | None:
    """Console security AC6: the admin password once more before a key leaves; a refusal or None.

    A wrong one counts towards the sign-in lock of the address that sent it (AC5).
    """
    lockout = request.app[LOCKOUT]
    if lockout.locked_for(request.remote):
        return reply("Not exported: too many wrong passwords; wait and try again.", 429)
    password = str((await request.post()).get("password", ""))
    if not await asyncio.to_thread(request.app[STORE].check_password, password):
        lockout.failed(request.remote)
        log.warning("admin export refused from %s: wrong password", request.remote)
        return reply("Not exported: that password is not right.", 400)
    lockout.succeeded(request.remote)
    return None


async def show_key(request: web.Request) -> web.StreamResponse:
    """AC6: the role's private key, shown to the signed-in admin as the MeshCore app shows it."""
    name = request.match_info["name"]
    # An unknown role is a 404 before any password is asked.
    if not any(r.name == name for r in _control(request).settings.roles):
        raise web.HTTPNotFound()
    if (refused := await _password_again(request)) is not None:
        return refused
    try:
        key = identity.export_key(_control(request), name, str(request.remote))
    except KeyError:
        raise web.HTTPNotFound() from None
    except (OSError, ValueError) as err:
        return reply(f"Not exported: {err}.", 400)
    if request.match_info.get("file"):
        return _download(f"{key}\n", f"{name}-private-key.txt", "text/plain")
    return web.json_response({"ok": True, "key": key, "message": ""})


async def show_token(request: web.Request) -> web.StreamResponse:
    """Item 27 AC1: the token an app connects with; needs the password again."""
    name = request.match_info["name"]
    spec = next((r for r in _control(request).settings.roles if r.name == name), None)
    if spec is None or spec.kind != "app" or spec.token_file is None:
        raise web.HTTPNotFound()
    if (refused := await _password_again(request)) is not None:
        return refused
    try:
        token = await asyncio.to_thread(load_or_create_token, spec.token_file)
    except (OSError, ValueError) as err:
        return reply(f"Not shown: {err}.", 400)
    log.info("admin showed the token of app %s to %s", name, request.remote)
    return web.json_response({"ok": True, "key": token, "message": ""})


async def new_token(request: web.Request, control: Control, form: Form) -> str:
    return await control.new_token(request.match_info["name"])


async def download_backup(request: web.Request) -> web.StreamResponse:
    name = request.match_info["name"]
    if not any(r.name == name for r in _control(request).settings.roles):
        raise web.HTTPNotFound()
    if (refused := await _password_again(request)) is not None:
        return refused
    try:
        backup = identity.export_role_backup(_control(request), name, str(request.remote))
    except KeyError:
        raise web.HTTPNotFound() from None
    except (OSError, ValueError) as err:
        return reply(f"Not exported: {err}.", 400)
    filename, ascii_name = backup_file_name(str(backup.get("name", "")), name)
    return _download(json.dumps(backup, indent=1), filename, "application/json", ascii_name)


def _held_channel(request: web.Request, form: Form) -> str:
    name = form.get("channel", "")
    if name not in request.app[CONSOLE].data.channels.names():
        raise KeyError(name)
    return name


async def add_channel(request: web.Request, control: Control, form: Form) -> str:
    """Item 26 AC9: a private data channel, with a new key or one another operator shared."""
    channels = request.app[CONSOLE].data.channels
    await on_disk(channels.add, form.get("name", ""), form.get("key", ""))
    return "Channel added."


async def remove_channel(request: web.Request, control: Control, form: Form) -> str:
    channels = request.app[CONSOLE].data.channels
    await on_disk(channels.remove, _held_channel(request, form))
    return "Channel removed."


async def show_channel_key(request: web.Request) -> web.StreamResponse:
    """The channel's key, to share with another operator; needs the password again."""
    _control(request)
    try:
        name = _held_channel(request, await _form(request))
    except KeyError:
        raise web.HTTPNotFound() from None
    if (refused := await _password_again(request)) is not None:
        return refused
    log.info("admin showed a data channel's key to %s", request.remote)
    key = request.app[CONSOLE].data.channels.key(name).hex()
    return web.json_response({"ok": True, "key": key, "message": ""})


def _site_link(request: web.Request) -> SiteLink:
    link = request.app[CONSOLE].link
    if link is None:
        raise web.HTTPNotFound()
    return link


async def make_link_code(request: web.Request) -> web.StreamResponse:
    """Item 22 AC1: a code for one other site; it opens a port, so it needs the password again."""
    control, link, form = _control(request), _site_link(request), await _form(request)
    if (refused := await _password_again(request)) is not None:
        return refused
    try:
        port = edits.whole(form.get("port", ""), "port")
        if not 1024 <= port <= 65535:
            raise ValueError("the port must be from 1024 to 65535")
        if link.snapshot()["state"] == "off":  # Else it is most likely our own.
            await asyncio.to_thread(ports.check, control.settings, port)
        code = await link.offer(form.get("address", "").strip(), port)
    except (OSError, ValueError) as err:
        return reply(f"No code made: {err}.", 400)
    log.info("admin made a site link code from %s", request.remote)
    message = "Give this to the other site's owner privately. It works once, within 24 hours."
    return web.json_response({"ok": True, "key": code, "message": message})


async def join_link(request: web.Request, control: Control, form: Form) -> str:
    link = _site_link(request)
    link.join(form.get("code", ""))
    await link.kept()
    return "Linking."


async def share_heard(request: web.Request, control: Control, form: Form) -> str:
    """Item 34 AC1: take part in carrying messages between the two sites' radios, or stop."""
    on = form.get("share") == "on"
    link = _site_link(request)
    link.share(on)
    await link.kept()
    return "On at this site." if on else "Off."


async def announce_node(request: web.Request, control: Control, form: Form) -> str:
    """Item 34 AC9: send the advert of a node in the other area in this one."""
    link = _site_link(request)
    link.announce(form.get("key", ""), True)
    await link.kept()
    return "Its advert goes out here soon, and then once a day at most."


async def stop_announcing(request: web.Request, control: Control, form: Form) -> str:
    link = _site_link(request)
    link.announce(form.get("key", ""), False)
    await link.kept()
    return "Stopped."


async def end_link(request: web.Request, control: Control, form: Form) -> str:
    link = _site_link(request)
    link.end()
    await link.kept()
    return "Link ended."


async def import_key(request: web.Request, control: Control, form: Form) -> str:
    return await identity.import_key(control, request.match_info["name"], form.get("key", ""))


async def import_companion(request: web.Request, control: Control, form: Form) -> str:
    """AC7: the upload is read in memory and never written as it came."""
    upload = (await request.post()).get("backup")
    if not isinstance(upload, web.FileField):
        raise ValueError("choose a backup file")
    try:
        backup = json.loads(upload.file.read().decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("the backup is not a JSON file") from None
    await asyncio.to_thread(
        ports.check, control.settings, edits.whole(form.get("port", ""), "port")
    )
    return await identity.import_companion(
        control,
        _version(form),
        _role_name(
            control,
            form,
            str(backup.get("name", "")) if isinstance(backup, dict) else "",
            "companion",
            unused=True,
        ),
        edits.whole(form.get("port", ""), "port"),
        edits.number(form.get("share", ""), "share") / 100,
        backup,
    )


def routes(app: web.Application) -> None:
    """Registered before the catch-all role action route."""
    app.router.add_post("/roles/add", changing(add_role))
    app.router.add_post("/roles/import", changing(import_companion))
    app.router.add_post("/roles/{name}/key", show_key)
    app.router.add_post("/roles/{name}/key/{file:download}", show_key)
    app.router.add_post("/roles/{name}/key/import", changing(import_key))
    app.router.add_post("/roles/{name}/token", show_token)
    app.router.add_post("/roles/{name}/token/new", changing(new_token, reload=False))
    app.router.add_post("/roles/{name}/backup", download_backup)
    app.router.add_post("/roles/{name}/edit", changing(edit_role))
    # Reloads: a room server or repeater saves to the settings file; the page needs its new version.
    app.router.add_post("/roles/{name}/location", changing(set_location))
    # Reloads, so the emptied boxes show the screen's own truth.
    app.router.add_post("/roles/{name}/location/clear", changing(clear_location))
    app.router.add_post("/roles/{name}/remove", changing(remove_role))
    app.router.add_post("/roles/{name}/passwords", changing(room_passwords, reload=False))
    app.router.add_post("/roles/{name}/phone", changing(phone_access))
    app.router.add_post("/roles/{name}/allow", changing(allow_address))
    app.router.add_post("/data/channels/add", changing(add_channel))
    app.router.add_post("/data/channels/remove", changing(remove_channel))
    app.router.add_post("/data/channels/key", show_channel_key)
    app.router.add_post("/link/code", make_link_code)
    app.router.add_post("/link/join", changing(join_link, reload=False))
    app.router.add_post("/link/share", changing(share_heard, reload=False))
    app.router.add_post("/link/announce", changing(announce_node, reload=False))
    app.router.add_post("/link/announce/stop", changing(stop_announcing, reload=False))
    app.router.add_post("/link/end", changing(end_link, reload=False))
    app.router.add_post("/radio", changing(edit_radio))
    app.router.add_post("/radio/restart", changing(restart_radio))
    app.router.add_post("/airtime", changing(edit_airtime))
    app.router.add_post("/admin/password", change_password)

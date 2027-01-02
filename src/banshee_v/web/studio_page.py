"""Item 41: Bot Studio's page. studio.js fills it in; names and texts arrive as text, never HTML."""

from __future__ import annotations

from html import escape


def studio_body(csrf: str) -> str:
    return (
        f'<div class="studio" id="studio" data-csrf="{escape(csrf)}">'
        '<div class="head"><div class="title"><h1>Bot Studio</h1>'
        '<label class="naming"><span>Bot name</span>'
        '<input id="bot-name" maxlength="32" autocomplete="off" placeholder="Name your bot">'
        '</label></div><div class="tools">'
        '<button type="button" class="pill" id="undo" disabled>Undo</button>'
        '<button type="button" class="pill" id="templates" aria-expanded="false">Templates</button>'
        '<button type="button" class="pill" id="to-file">Save to file</button>'
        '<input type="file" id="file" accept=".json,application/json" aria-label="Open a bot file" '
        "hidden>"
        '<button type="button" class="pill" id="back" hidden>Put back last version</button>'
        '<button type="button" class="pill" id="save" hidden>Save</button>'
        '<button type="button" class="pill go" id="go" disabled>Go live</button></div></div>'
        '<p class="todo" id="todo" role="status" aria-live="polite"></p>'
        '<section class="pane launch" id="launch" aria-label="Go live" hidden></section>'
        '<section class="pane starts" id="starts" aria-label="Templates" hidden></section>'
        '<div class="tabs" role="group" aria-label="Show">'
        '<button type="button" id="tab-build" aria-pressed="true">Build</button>'
        '<button type="button" id="tab-try" aria-pressed="false">Try it</button></div>'
        '<div class="grid" data-show="build">'
        '<section class="pane palette" id="palette" aria-label="Blocks"></section>'
        '<section class="pane canvas" id="canvas" aria-label="Your bot"></section>'
        '<section class="pane try" aria-label="Try it"><h2>Try it</h2>'
        '<div class="try-top"><span class="safe">Nothing goes on the air</span>'
        '<span class="clock" id="clock"></span></div>'
        '<div class="chat" id="chat" role="log" aria-live="polite"></div>'
        '<form class="say" id="say">'
        '<div class="say-as"><select id="say-kind" aria-label="What happens"></select>'
        '<input id="say-name" maxlength="32" value="Sam" aria-label="Who it is from" '
        'autocomplete="off"></div>'
        '<input id="say-channel" aria-label="Channel" autocomplete="off" list="known-channels" '
        'placeholder="#channel" maxlength="32" hidden>'
        '<div class="say-line"><input id="say-text" aria-label="Message" autocomplete="off" '
        'maxlength="160" placeholder="Message your bot">'
        '<button type="submit" aria-label="Send">↑</button></div>'
        '<div class="skips"><button type="button" data-skip="hour">Skip an hour</button>'
        '<button type="button" data-skip="day">Skip a day</button>'
        '<button type="button" data-skip="next" id="skip-next">Next set time</button></div>'
        "</form></section></div>"
        '<datalist id="known-channels"></datalist><datalist id="known-lists"></datalist>'
        '<datalist id="known-counters"></datalist>'
        '<p class="sr" id="said" role="status" aria-live="polite"></p></div>'
    )

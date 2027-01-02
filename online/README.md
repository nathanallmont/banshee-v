# Bot Studio on a web page

The same Bot Studio and the same engine as banshee-v, for a page with no banshee-v behind it. Everything runs in the visitor's browser; nothing they make is sent anywhere.

```
python online/studio_build.py <new folder>          # what a website serves, with SHA256SUMS.txt
python online/studio_build.py <new folder> --page   # and a plain page to try it on
```

It needs Python 3.11 or later and Node. It fetches [Pyodide](https://pyodide.org) once, at a pinned version and checksum. Nothing is made unless random bots get the same answers from both Pythons.

| File | What it is |
| --- | --- |
| `studio_host.py` | Answers the studio, in the browser, as banshee-v's admin screen does |
| `studio-worker.js` | Runs it apart from the page, so the page never waits |
| `studio-online.js`, `studio-online.css` | Ties the studio to it, and adds Run it |
| `same.py` | The random bots, and what each one answered |
| `compile.mjs`, `studio_build.py` | Make the files |

A page puts `body.html` inside itself and links the three stylesheets and `studio-online.css`. Its security policy must allow `'wasm-unsafe-eval'`.

To move to a newer Pyodide, change its version and checksum in `studio_build.py` and build again.

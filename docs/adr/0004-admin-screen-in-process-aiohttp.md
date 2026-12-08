# ADR 0004: the admin screen runs inside banshee-v, on aiohttp

Date: 2026-12-08. Status: accepted.

## Options

| Option | For | Against |
| --- | --- | --- |
| Inside the banshee-v service, aiohttp | Owns the roles already; asyncio like the rest; server-sent events built in; one dependency | A web bug shares the process (contained: handlers catch errors, the radio loop is separate) |
| A separate service with a control socket | Isolation | A second API to secure and keep in step; more moving parts on small hosts |
| Python's own http.server | No dependency | Not asyncio; no sessions or streaming; security left to us |

## Choice

Inside the service, with aiohttp pinned by hash in the lockfile. It is off unless `[admin]` is in the settings.

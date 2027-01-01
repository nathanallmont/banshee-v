# banshee-v

A hypervisor for MeshCore: run several MeshCore nodes (companions, room servers, repeaters and bots) as software on one LoRa radio, each with its own identity and keys, managed like virtual machines on a host.

| Layer        | What                                                                                                                                  |
| ------------ | ------------------------------------------------------------------------------------------------------------------------------------- |
| Radio        | A LoRa board flashed as a raw modem ([openhop_modem](https://github.com/openhop-dev/openhop_modem) or MeshCore's own modem software: [how](#use-a-meshcore-radio))          |
| Radio switch | [openHop Core](https://github.com/openhop-dev/openhop_core): one owner of the radio, every packet to every role, one transmit queue   |
| Roles        | openHop identities, one key pair each                                                                                                 |
| banshee-v    | Role lifecycle (start, stop, restart), one shared airtime budget with a share per role, loopback between local roles, health per role |

## What it does today

| Feature      | What                                                                                                             |
| ------------ | ---------------------------------------------------------------------------------------------------------------- |
| Nodes        | Companion (for the MeshCore app), room server and repeater, each with its own keys and name                      |
| Airtime      | One legal budget (e.g. 10% of a rolling hour) shared out per node; a packet over budget waits, never goes out    |
| Busy channel | Before each send banshee-v checks the channel is quiet. Chat goes ahead of bulk data, which gives way when it's busy |
| Known path   | A first message to someone goes along the route banshee-v has already heard them by, instead of to every repeater; if it isn't confirmed, the same message is flooded |
| Compressed chat | Direct messages between two banshee-v companions or apps are sent compressed when that saves airtime; everyone else gets ordinary MeshCore messages |
| Repeater     | Relays other nodes' packets once each, up to a hop limit set on its tile, and skips floods another repeater has already passed on; never repeats anything banshee-v's own nodes sent |
| Admin screen | Sign in from a browser on the home network: live tiles per node, add or remove nodes, shares, presets, passwords |
| App settings | Settings changed from the MeshCore app on a room server or repeater are kept across restarts                     |
| Repeater checks | Find the repeaters in direct range and see how good the signal is both ways                                    |
| Radio savings | The home page shows the bytes, airtime and floods saved in the last 24 hours                                     |
| Alerts and history | The home page says when something is wrong (a share used up, a silent node, a lost radio, a hot or underpowered computer) and keeps 30 days of charts per node and for the computer: [Alerts and history](#alerts-and-history) |
| Files         | Small files and shrunken photos between banshee-v systems, sent only when someone asks for them                  |
| Site link    | Two banshee-v sites joined over the internet: direct messages between their nodes use no airtime, and go by radio when the link is down: [Site link](#site-link) |
| Apps         | A program on the same computer can be its own node, with its own token: [APP-INTERFACE.md](APP-INTERFACE.md). Two to try: [MeshNameBot](https://github.com/nathanallmont/MeshNameBot) puts names to nodes, [MeshMailBot](https://github.com/nathanallmont/MeshMailBot) keeps messages for people whose node is off |
| Compact data | Apps send positions, statuses, readings and short notes in far fewer bytes than text: [DATA-FORMAT.md](DATA-FORMAT.md) |
| Without a computer | [banshee-v lite](#banshee-v-lite-no-computer-needed): the radio savings as firmware for a companion you carry |
| Phone access | A companion can accept the MeshCore app from listed phone addresses on the home network, and shows the ones it refused, with an Allow button |

Status: live on one home radio, a Heltec V4 on a Raspberry Pi. To run it yourself, see [Install and update](#install-and-update). The format for data between banshee-v nodes: [DATA-FORMAT.md](DATA-FORMAT.md).

## Install and update

You need a Raspberry Pi or other computer running Debian 12 or later, Raspberry Pi OS or Ubuntu 24.04, always on, and a LoRa board on a USB cable. Attach the board's antenna before you power it.

1. **Put the modem software on the board.** Use openHop's [browser flasher](https://flasher.openhop.dev/); its [guide](https://github.com/openhop-dev/openhop_modem) lists the boards. This replaces what is on the board. On a board with Wi-Fi, this software opens a setup network with no password (`openHop-Modem-...`); for a Heltec V4, `firmware/build-usb-only.sh` here builds it with Wi-Fi off. For a board running MeshCore's own modem software, see [Use a MeshCore radio](#use-a-meshcore-radio).
2. **Install what banshee-v needs**, on the computer:

   ```
   sudo apt update
   sudo apt install curl git python3-venv python3-dev build-essential polkitd
   ```

3. **Download the latest [release](https://github.com/nathanallmont/banshee-v/releases)** and check it (change the version if there is a newer one):

   ```
   V=0.6.0
   curl -LO https://github.com/nathanallmont/banshee-v/releases/download/v$V/banshee-v-$V.tar.gz
   curl -LO https://github.com/nathanallmont/banshee-v/releases/download/v$V/SHA256SUMS
   sha256sum -c --ignore-missing SHA256SUMS
   tar -xzf banshee-v-$V.tar.gz && cd banshee-v-$V
   ```

   It should say `OK`. That proves the download is whole. To prove too that GitHub built it from that version's tag, sign in to the GitHub CLI and run `gh attestation verify banshee-v-$V.tar.gz --repo nathanallmont/banshee-v` in the folder you downloaded it to.
4. **Plug the board in and install:**

   ```
   sudo bash deploy/install.sh
   ```

   If it stops with an error, put that right and run it again.
5. **Edit the settings** with `sudo nano /etc/banshee-v/banshee-v.toml`:

   | Setting | What to do |
   | ------- | ---------- |
   | `[radio]` | Must match the mesh near you and your local limits **before the first start**. It comes set for the UK and EU narrow preset |
   | `device` under `[modem]` | The board's port. `ls /dev/serial/by-id/` shows it; put `/dev/serial/by-id/` in front of the name. If it isn't `/dev/ttyACM0`, run step 4 again after saving |
   | `[admin]`, at the end | Take the `# ` off the start of `[admin]` and the four lines below it, to turn the admin screen on |

6. **Start it**, now and whenever the computer starts:

   ```
   sudo systemctl enable --now banshee-v
   ```

7. **Open the admin screen.** Get the setup code with `sudo journalctl -u banshee-v | grep "setup code"`, open `https://<the computer's address>:8443/` on your home network, accept the certificate warning ([check it first](#the-admin-screen)) and choose a password.
8. **Connect the MeshCore app.** On the companion's tile, turn on phone access and add your phone's IP address. In the app, connect over Wi-Fi to the address and port the tile shows.

If it doesn't start, `sudo journalctl -u banshee-v -n 30` says why. "The modem did not start" means it can't reach the board: check the cable and `device`.

### Room servers and repeaters

Add them with "Add role" on the admin screen.

A new one starts once both its passwords are set.

### Updating

Download and check the new release (step 3), then in its folder:

```
sudo bash deploy/install.sh
sudo systemctl restart banshee-v
```

Your settings, keys and nodes are kept. [CHANGELOG.md](CHANGELOG.md) says what is new and anything to do first.

### What the installer does

| Step | What |
| ---- | ---- |
| banshee-v | Into `/opt/banshee-v/venv`, every package hash-checked (`requirements.lock`) |
| Room servers and repeaters | Their program, openhop_repeater, into `/opt/banshee-v/guest-venv` at the versions in `deploy/guest.lock`; reinstalled only when that file changes |
| Templates | `room-server.yaml.template` and `repeater.yaml.template` in `/etc/banshee-v`, only when missing |
| Settings | `/etc/banshee-v/banshee-v.toml` from the example, only when missing |
| Modem | A udev rule so only banshee-v uses the USB modem, when the board is plugged in |
| Room servers and repeaters, kept apart | The user `banshee-v-guest`, the folder `/var/lib/banshee-v-guests`, the unit `banshee-v-guest@.service` and a polkit rule that lets banshee-v start and stop those units only (below) |

**Room servers and repeaters run as their own user.** They run openhop_repeater, which reads packets from anyone on the mesh, so each runs as `banshee-v-guest` in its own unit (`systemctl status banshee-v-guest@<role>`, `journalctl -u banshee-v-guest@<role>`). It sees only its own config and database in `/var/lib/banshee-v-guests`; banshee-v's keys, settings and admin password are out of its reach, and the companion and admin screen refuse its connections. banshee-v keeps its own copy of each guest's config (the role's `config_file`), hands it over before each start and takes back what the MeshCore app changed. In this mode a guest's `command` setting is not used: the unit runs `/opt/banshee-v/guest-venv`. The first install with this moves each guest's database to `/var/lib/banshee-v-guests/<role>`, stopping banshee-v while it does. Without the installer (development, other systems) guests run as banshee-v's own user, and banshee-v says so in its log.

banshee-v's log is `journalctl -u banshee-v`; add `-p warning` for warnings and errors only. It never holds the text of messages.

Both units are locked down with systemd's sandboxing; `systemd-analyze security banshee-v` shows the result.

A host set up by hand with `/opt/banshee-v/room-venv` is moved to `guest-venv`: the settings are rewritten (the old copy kept as `banshee-v.toml.before-guest-venv`), and `room-venv` is removed by the next install once banshee-v has restarted.

## banshee-v lite: no computer needed

banshee-v lite puts banshee-v's radio savings inside an ordinary MeshCore companion, the board you carry and pair with your phone. It sends first messages along a path it already knows, waits for a busy channel, and keeps to 10% of the time on air. The board's own menu shows what it has saved, a switch for each saving, and the other banshee-v nodes it has heard.

It runs on the Seeed Wio Tracker L1 and L1 Pro. It also builds for the Heltec V3, V4 and T114, RAK 4631, T-Echo and T1000-E, which have not been tried yet. The file for the Wio is on the [releases page](https://github.com/nathanallmont/banshee-v/releases). How to install it: [lite](lite/README.md#install-it-on-a-wio-tracker-l1).

## Use a MeshCore radio

banshee-v can use a radio running MeshCore's own modem software ("KISS modem") over USB. The modem software has been tried on a Seeed Wio Tracker L1 with MeshCore 1.19.0; banshee-v's support for it is new and has only been tested against a pretend radio so far. MeshCore's source has a modem build for many other boards; they should work but have not been tried here.

The board stops being a companion, repeater or room server until its own software is put back. MeshCore 1.19.0 does not offer the modem ready-made, so you build it. For the Wio Tracker L1:

1. **Back up.** In the MeshCore app, export the companion's private key and note its settings and private channels. Keep the key secret. Installing did not wipe the board we tried, but don't rely on that. Note the version it runs, and download the same version for your board from [MeshCore's releases](https://github.com/meshcore-dev/MeshCore/releases): it is your way back.
2. **Build the modem software** (needs Python and git; it downloads about 2 GB of tools):

   ```
   git clone --depth 1 --branch companion-v1.19.0 https://github.com/meshcore-dev/MeshCore.git
   cd MeshCore
   python3 -m venv ../pio && ../pio/bin/pip install platformio
   ../pio/bin/platformio run -e WioTrackerL1_kiss_modem
   python3 bin/uf2conv/uf2conv.py .pio/build/WioTrackerL1_kiss_modem/firmware.hex -c -f 0xADA52840 -o modem.uf2
   ```

   For another board, find its name ending in `_kiss_modem` in `variants/*/platformio.ini`. The last line is for nRF52840 boards only; install on others the way MeshCore says for that board.
3. **Install it.** Double-press the board's reset button. It appears as a USB drive: copy `modem.uf2` onto it, and the board restarts by itself.
4. **Tell banshee-v**, then restart it. Use the name under `/dev/serial/by-id/`, which stays the same:

   ```
   [modem]
   kind = "meshcore"
   device = "/dev/serial/by-id/usb-..."
   ```

   Run `sudo bash deploy/install.sh` once more too, so that only banshee-v can use the port.

`tx_power_dbm` is what the board's radio chip is told, 0 or more; some boards add an amplifier after it. banshee-v will not start if it can tell that the radio did not take its settings, or that it is running other software; `journalctl -u banshee-v` says which. The modem software does not report a frequency or power that the radio itself refused, so check once that other nodes hear you. Unplugged, also at the start, it shows as "Lost" and comes back by itself. A board without a receive amplifier control ignores `receive_amplifier`, and the radio settings say so.

**To go back,** double-press reset again, copy on the companion file from step 1, and check its name, contacts and channels in the app.

## The admin screen

With an `[admin]` table in the settings, open `https://<host>:8443/` from a browser on the home network (`http://<host>:8080/` sends you there).

| Step | What |
| ---- | ---- |
| Certificate | banshee-v makes its own the first time (`console-cert.pem` beside the admin file) and keeps it. Browsers warn that nobody vouches for it: check the fingerprint the browser shows against the one in `journalctl -u banshee-v` ("certificate SHA-256"), then accept it once |
| First run | Set the admin password with the setup code from `journalctl -u banshee-v` (also in `setup-code.txt` beside the admin file, readable by banshee-v only). The code works once |
| Signing in | Five wrong passwords from one address lock that address out for 15 minutes; the host itself (`https://localhost:8443/`) is never locked out |
| Keys and backups | Showing or downloading a private key, or a companion's backup, asks for the admin password again. The MeshCore app can't copy a companion's private key over the network, only from this computer |
| Sessions | Changing the password signs out every other browser; any session ends after 12 hours unused or 7 days at most |

### Alerts and history

With the admin screen on, banshee-v keeps a record of every minute for 30 days in `history.db` beside the admin file: what each node heard, sent and had refused, its airtime, and the computer's CPU, memory, temperature and free storage. Tap a node, or "Host computer over time", for the charts. It is saved every 10 minutes, so a power cut can lose up to the last 10 minutes.

Alerts show at the top of the home page, once when the trouble starts, and clear once it has been gone for 5 minutes. They are shown only there; for an email when the radio is off, see [below](#an-email-when-the-radio-is-off). Change the rules under Alerts, or in the settings file:

| `[alerts]` setting | Alerts when | Unless set |
| ------------------ | ----------- | ---------- |
| `share_percent` | a node has used this much of its own airtime share | 95 |
| `total_percent` | the whole radio has used this much of its hourly airtime | 90 |
| `quiet_minutes` | a node has heard and sent nothing for this long | the `[health]` table's `stale_after_s` |
| `hot_c` | the computer is this hot, in °C | 75 |
| `disk_free_percent` | less than this much storage is free | 10 |
| `radio` | the radio is lost or not answering | true |
| `crash` | a node stops by itself | true |
| `restart` | banshee-v restarts | true |
| `power` | the power supply is too weak, or the computer is slowed down (Raspberry Pi) | true |

0 or false turns a rule off. banshee-v 0.5.0 and earlier won't start with an `[alerts]` table in the settings: take it out before going back to one of those.

### An email when the radio is off

If the computer loses power or its internet, it can't send an email about it. So banshee-v tells a watching service "the radio is OK" once a minute, and the service emails you when that stops: the radio is off, banshee-v has stopped, or the computer or its internet is down.

Any service that gives you an `https://` link to call will do, such as Healthchecks.io: set it to expect a call every minute and to wait 5 minutes. Then, with the admin screen on, put the link in a file named `radio-ok-link.txt` beside the admin file, readable by banshee-v only:

```sh
sudo install -m 600 -o banshee-v -g banshee-v /dev/null /var/lib/banshee-v/radio-ok-link.txt
sudo nano /var/lib/banshee-v/radio-ok-link.txt
```

It is used within a minute, with no restart; take the file away to stop. The call is empty: the service learns only your internet address and that the radio works.

## Reading banshee-v's figures from another program

Another program on the same host may read these files, read-only, once its user is in the group `banshee-v-read` (the installer makes the group; add a reader with `sudo usermod -aG banshee-v-read <user>`, then restart that program). Every other banshee-v file stays banshee-v's alone.

| File | What it holds | Stable fields |
| ---- | ------------- | ------------- |
| `service.health_file` (`/run/banshee-v/health.json`) | Rewritten every `health_interval_s` | `airtime_used_s`: airtime used in the rolling window, seconds. `airtime_limit_s`: the legal allowance in that window, seconds |
| `service.echo_log` (`/var/lib/banshee-v/echoes.jsonl`, when set) | One JSON object per line, appended once a minute; past 1 MB the file moves to `echoes.jsonl.1` and a new one starts | `at`: when heard, UTC, ISO 8601 (`2026-12-10T21:12:27Z`). `role`: the banshee-v role whose packet was repeated. `hops`: the copy's path length. `repeater`: the repeater's path hash, hex. `rssi`, `snr`: as heard |
| `service.route_map` (`/run/banshee-v/routes.json`, when set) | One JSON object, rewritten once a minute: the mesh as heard in the last 24 hours, empty after each start | `version`: 1. `time`: when written, UTC. `nodes`: each node whose advert was heard, or repeater that answered a check from the admin screen, with `key` (public key, hex), `name` (or null), `path` (its best path: the repeaters' path hashes, hex, from the node to banshee-v), `hops`, `snr` (of the last copy heard by that path, or null) and `last_heard` (by any path). `links`: `from` and `to` (a node's key, a repeater's path hash, or `banshee-v`), `snr` (only for links ending at `banshee-v`, else null) and `last_heard` |
| `service.relay_watch` (`/run/banshee-v/relay-watch.json`, when set) | One JSON object, rewritten once a minute: counts since the service started | `version`: 1. `time`: when written, UTC. `running_s`. `turns`: each time a direct packet was heard with a repeater next on its path, as `passed_on`, `missed_by_us` (only a later repeater was heard), `lost_could_help` (nothing more heard, and the next stop is in our reach), `lost_could_not_help`, `lost_unsure` (the next stop isn't known) or `cant_tell` (not a repeater normally heard, or a short id several share). `packets`: how many had a turn that could be judged (`judged`), how many were lost, by the same names, and `dropped` (too many at once). `both_heard`: turns where the repeater and a later one were both heard. `missed_part`: of the turns a later repeater proves were passed on, the part we didn't hear, or null. `repeaters`: the turns by repeater path hash, hex |
| `service.damage_watch` (`/run/banshee-v/damage-watch.json`, when set) | One JSON object, rewritten once a minute: counts since the service started | `version`: 1. `time`: when written, UTC. `running_s`. `measured_s`: how much of that the radio's count is known for. `radio_reports`: whether this radio can count damaged packets (null until it has started). `good`: packets heard whole, every copy. `damaged`: packets that arrived damaged. `damaged_alone`: those with no good packet within about 5 seconds. `alone_runs`: groups of those close together, and `several_alone_runs`: groups of two or more. `copies`: good packets by how many copies were heard: `1`, `2`, or `3` and more |

Fields may be added; these ones keep their names and meaning.

In the route map, a repeater's path hash is the first 1 to 3 bytes of its public key, so match it to a node by the start of its `key`; two nodes can share a short hash. Names are whatever each node calls itself: treat them as untrusted text.

### Known path first

MeshCore normally sends the first message to someone to every repeater (a flood), and learns a path from the answer. With `service.route_map` set, banshee-v's companions and apps skip that first flood when they can:

1. The route map already holds the way the other node's advert reached us. The message goes back along it, using the fewest hops, and never a route whose last hop reached us weakly.
2. If it is confirmed, that becomes the contact's path, as if MeshCore had learnt it.
3. If not, after about 6 to 12 seconds, the same message is flooded as usual. Messages to that person then flood for 24 hours, or until a path is learnt.

Only direct messages do this, not logins, requests or channel messages. It sends nothing extra to learn routes, and the repeaters and the other node need no change: they can be stock MeshCore. A route heard coming in does not always work going out, which is why there is always the flood to fall back on.

## Site link

Two banshee-v sites can be linked over the internet. A direct message from a companion or app at one to a companion or app at the other then goes over the link, and so does its confirmation, so neither radio sends anything. If the link is down, or the message isn't confirmed within 5 seconds, it goes by radio as usual. The MeshCore app sees ordinary messages.

It is off until the two owners set it up, on "Site link" on the home page:

1. One site must be reachable from the other. A private network between the two, such as WireGuard or Tailscale, is the safest way; use the address it gives. Opening the port (8444 unless you change it) on a router also works, but then anyone can knock on it. Never open the admin screen's port.
2. At that site, enter its address and press "Make a link code". Give the code to the other owner privately. It works once, within 24 hours.
3. At the other site, paste the code and press "Link". Each site's nodes then appear in the other's contacts.

Either owner can end the link at any time.

### Joining the two radio areas

"Join the two radio areas" lets people with ordinary MeshCore radios near one site message people near the other. Their radios need no change. Both owners must press it, and each site needs a repeater role running. Either owner can stop it alone.

- **How it works.** The two sites' repeaters act as neighbours. The first message floods in both areas; after that, messages and confirmations go direct, and the near repeater hands them over without sending them on the air.
- **Who can be reached.** Each site tells the other which nodes its radio hears, from their own signed adverts. A node drops off after 4 days without one, so a phone's radio has to send an advert now and then. Someone who moves to the other area is found there once their radio sends an advert; the newest one counts. A message sent on the old route fails first, and goes through once the sender's app floods again. Adverts stay in their own area unless you press "Announce here" beside a node of the other area (up to 20). Your repeater then sends that node's own signed advert in your area, once a day at most and only when there is a newer one, so people near you can add it. Otherwise people add each other by QR code or link.
- **What crosses.** Direct messages, their confirmations, and logins and requests to rooms and repeaters, only when they could be for a node the other site hears. They stay encrypted and unchanged except for the route. Channels stay in their own area. Logging in to the other site's own banshee-v repeater doesn't work.
- **Your airtime.** What your repeater sends for the other site goes out as chat, for at most 6 seconds in any minute and half of the repeater's airtime share in any hour. Past that it is dropped, so a flood over there leaves your own area its airtime. A message handed over without being sent on the air costs nothing.
- **What you see.** While the areas are joined, "Site link" lists the nodes in each area and the last 24 hours' packets: went across, came across, stayed here, and not sent on, with the reasons. It never shows or logs what a message says. The counts start again when banshee-v restarts.
- **Areas that overlap.** A packet crosses once, and is dropped on arrival if that site's radio has already heard it.
- **If the link drops.** Each area carries on alone. A packet held up on the way for more than 5 seconds is dropped, so nothing bursts out when the link returns. A line that dies without a word can take 25 seconds to notice; messages handed over in that time are lost, and the sender's app shows them as not delivered.

Tested with two copies on one computer and pretend radios, not yet between two real sites.

| | |
| --- | --- |
| What crosses | Direct messages between nodes the two sites host, their confirmations, and those nodes' names. Nothing else, unless both owners join the areas |
| Security | TLS 1.3. Each site proves itself to the other; anyone else is refused before any of their data is read. Messages stay encrypted by MeshCore inside it. Each owner can see the other's internet address and when messages pass |
| Your radio | Unless both owners join the areas, nothing that arrives over the link can make it transmit. An app's answer to such a message goes back over the link or not at all; what an app does later, or for other people, is its own business |

## Recognising banshee-v nodes

Every advert a banshee-v role sends (companion, room server, repeater) carries MeshCore's optional feature 2 field set to `0x5642` ("BV"). It sits inside the signed part of the advert, so it cannot be copied onto another node's advert.

To read it, take an advert's appdata (after the 32-byte key, 4-byte time and 64-byte signature):

| Byte(s)                    | Meaning                                               |
| -------------------------- | ----------------------------------------------------- |
| 1: flags                   | `0x40` set means feature 2 is present                 |
| 8: latitude and longitude  | Only if flags has `0x10`                              |
| 2: feature 1               | Only if flags has `0x20`                              |
| 2: feature 2, little-endian | `0x5642` means a banshee-v node                      |
| Rest: name                 | As usual                                              |

MeshCore apps and firmware ignore the field and read the advert as before. The admin screen lists the other marked nodes heard, under "banshee-v nodes". banshee-v's own repeater passes their packets on like anyone else's.

## Why

MeshCore runs one role per board today ([its roadmap](https://github.com/meshcore-dev/MeshCore) lists virtual nodes as not started). openHop already hosts several identities on one radio; banshee-v adds the management layer on top and sends fixes upstream, running on a short-lived fork only while a fix waits for an openHop release.

## Requirements

Python 3.11 or later.

## Licence

MIT, matching MeshCore and openHop. See `LICENSE`.

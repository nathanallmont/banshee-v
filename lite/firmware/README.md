# Build the banshee-v lite firmware

MeshCore's own companion, with the savings and the banshee-v tag on top. To install it ready-made, see [banshee-v lite](../README.md#install).

```
pip install platformio
python lite/firmware/build.py --board heltec-v4
```

| Board | `--board` | Tried on one |
| ----- | --------- | ------------ |
| Seeed Wio Tracker L1 and L1 Pro | `wio-tracker-l1` | Yes, an L1 Pro |
| Heltec V4 | `heltec-v4` | No |
| Heltec V3 | `heltec-v3` | No |
| Heltec T114, with its screen | `heltec-t114` | No |
| RAK 4631 | `rak4631` | No |
| LilyGo T-Echo | `t-echo` | No |
| Seeed T1000-E | `t1000-e` | No |

The first run downloads the build tools: about 2 GB for the Heltec V3 and V4, and a download of about 400 MB for the others. The files go in `build/lite/firmware`. The Heltec V3 and V4 get two: one for the first install, and one to update a board that already runs MeshCore. The others get one `.uf2` file. Nothing is sent to a board.

## Commands

The app's command line, where the app has one, turns each saving on or off. The choice is kept after a restart.

| Command | What it does |
| ------- | ------------ |
| `lite` | Shows what is on, and how many paths were learnt and dropped |
| `lite off`, `lite on` | All savings off or on |
| `lite path off` | Known path only |
| `lite channel off` | Channel check only. MeshCore's own `cad` setting then applies |
| `lite limit off` | The 10% limit only. MeshCore's own duty cycle setting then applies |

## The light

The board's light flashes twice when one of the savings acts:

- it learns the way to someone it had none for, or drops one
- it sends a message a way it learnt
- it waits for a busy channel when MeshCore would not have
- it starts holding messages back for the 10% limit

It is the light that comes on while sending, so the two flashes come just after. The RAK 4631, T-Echo and T1000-E have no such light, so their green one flashes. Each light has one colour, which the firmware cannot change: look for the two flashes, not a colour.

## The repeater

The channel check and the 10% limit are also written for a repeater, with a saving of its own: it doesn't repeat a message once every node it hears directly has sent it, or is heard by another repeater that has. If it isn't sure, it repeats. This has run only in [the simulation](../sim/README.md); there is no repeater firmware yet.

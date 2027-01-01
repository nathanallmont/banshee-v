# banshee-v lite

banshee-v's savings for ordinary MeshCore boards, with no computer: a repeater, or a companion you carry. **The companion has run on a Seeed Wio Tracker L1 Pro since 1 January 2027, and also builds for six more boards, none of them tried yet. How much it saves has only been measured in a simulation. The repeater has no firmware yet.**

| Saving | In | What it does |
| ------ | -- | ------------ |
| Quiet repeater | Repeater | Doesn't repeat a message once every node it hears directly has sent it, or is heard by another repeater that has. If it isn't sure, it repeats |
| Channel check | Both | Listens for any transmission before sending, not only one it is already receiving |
| Known path | Companion | Uses the way someone's advert arrived to send them a first message, instead of sending it to every repeater. It forgets a way that fails, or that starts at a repeater it no longer hears |

It also keeps each node to 10% of the time on air; MeshCore's own default is 50%.

They are layers over MeshCore's own classes ([src](src)). MeshCore itself is not changed.

## Install it on a Wio Tracker L1

This replaces the software on the board. It should keep the board's name, contacts, channels and settings, but save a copy of them in the MeshCore app first. Attach the antenna before you power the board.

1. Download `banshee-v-lite-companion-wio-tracker-l1-install.uf2` from the [releases page](https://github.com/nathanallmont/banshee-v/releases).
2. Plug the board into a computer with a USB cable that carries data.
3. Press the reset button twice, quickly. After up to 15 seconds a drive called `TRACKER L1` appears.
4. Copy the file onto that drive. The board restarts by itself, and the drive goes away; a warning that it was removed is normal.
5. The screen shows the banshee-v logo. Connect from the MeshCore app as before.

To go back, do the same with MeshCore's own file for the board.

## The companion firmware

MeshCore's own companion for the boards below, with the savings and the banshee-v tag on top. It is made to work with the MeshCore app over Bluetooth, as usual. The PIN is random and shown on the board's screen; with no screen it is 123456, as in MeshCore.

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

The app's command line, where the app has one, turns each saving on or off. The choice is kept after a restart.

| Command | What it does |
| ------- | ------------ |
| `lite` | Shows what is on, and how many paths were learnt and dropped |
| `lite off`, `lite on` | All savings off or on |
| `lite path off` | Known path only |
| `lite channel off` | Channel check only. MeshCore's own `cad` setting then applies |
| `lite limit off` | The 10% limit only. MeshCore's own duty cycle setting then applies |

The board's light flashes twice when one of the savings acts:

- it learns the way to someone it had none for, or drops one
- it sends a message a way it learnt
- it waits for a busy channel when MeshCore would not have
- it starts holding messages back for the 10% limit

It is the light that comes on while sending, so the two flashes come just after. The RAK 4631, T-Echo and T1000-E have no such light, so their green one flashes. Each light has one colour, which the firmware cannot change: look for the two flashes, not a colour.

The board's screen starts with the banshee-v logo, and its menu has four more pages beside MeshCore's own. A board with no screen, such as the T1000-E, keeps MeshCore's buttons as they are:

| Page | What it shows |
| ---- | ------------- |
| Savings | Since the board started: messages sent a way it learnt instead of to every repeater, paths learnt, times it waited for a busy channel when MeshCore would not have, and times the 10% limit held messages back |
| Settings | Each saving, on or off. Left and right go through the list; Enter changes one. On a board with one button, press to go on and hold to change |
| banshee-v nodes | The last four banshee-v nodes whose adverts it heard: the signal, or the number of hops, and how long ago |
| About | Who made it, banshee-v lite's own version, and the MeshCore version it is built on |

Every advert the board sends carries the [banshee-v tag](../README.md#recognising-banshee-v-nodes), so others can tell it runs banshee-v. Only adverts carry it: a message names its sender by one byte, as in MeshCore. A banshee-v admin screen lists the tagged nodes it has heard. Up to version 0.5.0, a banshee-v repeater doesn't pass on adverts or logins from tagged nodes.

## The simulation

[sim/sim.cpp](sim/sim.cpp) runs MeshCore's own routing, queueing and companion code for every node. Only the radio, the clock and the people are made up. MeshCore's repeater program needs a board to build, so its settings and its rules for repeating are copied into the simulation.

```
pip install ziglang        # a C++ compiler, if you have none
python lite/sim/run.py     # about four minutes
```

30 random layouts of each kind, an hour and a half each, 60 messages an hour, half to a channel and half to one person. A quarter of the people only listen. The layouts are not the ones used to tune it. Change is against MeshCore as it is.

| Layout | Nodes | Airtime | Messages delivered (points) |
| ------ | ----- | ------- | --------------------------- |
| Town, 12 repeaters | Repeaters only | -23% | +3.7 |
| | Companions only | -34% | +3.8 |
| | A quarter of both | -14% | +1.5 |
| | All | -44% | +6.2 |
| Chain of 8 repeaters | All | -27% | +3.6 |
| Town with 4 far places | All | -38% | +3.5 |

What to know before relying on that:

- It is a model. Real radio is messier, and the saving has not been measured on the air.
- Known path needs adverts. When only 3 in 10 people sent one, the saving with everything on fell to about 24%.
- It saves less when people move: with everyone moving every 20 minutes, 17 to 20% with everything on, and 1 to 5% with only the companions. Messages are then confirmed at least as often as with MeshCore as it is.
- Two other ideas were tried and left out. A 4-hop limit saved airtime only by losing messages, and sending chat ahead of files made no difference.

## Credit

banshee-v lite is by [nathanallmont](https://github.com/nathanallmont). It is built on MeshCore, by Scott Powell and the MeshCore contributors, which is MIT licensed: [MESHCORE-LICENSE.txt](MESHCORE-LICENSE.txt).

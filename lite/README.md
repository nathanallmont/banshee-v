[![banshee-v lite: more messages through, less noise on the mesh](banner.png)](https://high-charity.online/banshee-v-lite)

# banshee-v lite

**More messages through. Less noise on the mesh.**

Free firmware for the MeshCore radio you carry. It learns when to send, and the best way to get there. Same board, same app, no computer needed once it's on.

### [Install it from your browser →](https://high-charity.online/banshee-v-lite)

## What it does for you

| | |
| --- | --- |
| **Knows the way** | MeshCore sends a first message through every repeater it can reach. banshee-v lite learns the way from each contact's advert, and sends it straight there |
| **Listens first** | It checks for anyone else sending before it does, so your message isn't lost under someone else's |
| **Leaves room** | Your radio keeps to 10% of the time on air, where MeshCore allows 50% |

With everyone's companion on banshee-v lite, a simulated town mesh used **34% less time on air**, and about **4 more of every 100 messages arrived**. [How that was measured, and its limits](sim/README.md)

## See it working

**Two quick flashes of the board's light** mean banshee-v lite just helped. On a board with a screen, its own pages show the rest:

| Page | What you see |
| --- | --- |
| **Savings** | Floods avoided, paths learnt, waits for a busy channel, and messages held back by the 10% limit |
| **Settings** | Each saving, yours to turn on or off |
| **banshee-v nodes** | Who else near you runs banshee-v, how well you hear them, and how long ago |
| **About** | Your version, and the MeshCore version it is built on |

## Supported boards

| Board | Status |
| --- | --- |
| Seeed Wio Tracker L1 and L1 Pro | **Ready** |
| Heltec V3 | Beta |
| Heltec V4 | Beta |
| Heltec T114, with its screen | Beta |
| RAK 4631 | Beta |
| LilyGo T-Echo | Beta |
| Seeed T1000-E | Beta |

Beta boards are built and checked, but not yet tried on a real one. [Be the first, and tell us how it went](https://github.com/nathanallmont/banshee-v/issues).

## Install

Save a copy of your contacts and channels in the MeshCore app first. They should stay on the board, but be safe. Fit the antenna before the board has power.

**From your browser.** Open [high-charity.online/banshee-v-lite](https://high-charity.online/banshee-v-lite) in Chrome or Edge on a computer, plug in a Wio Tracker L1 and press Connect.

**By hand, on a Wio Tracker L1:**

1. Download `banshee-v-lite-companion-wio-tracker-l1-install.uf2` from the [releases page](https://github.com/nathanallmont/banshee-v/releases).
2. Plug the board in with a USB cable that carries data, and press its reset button twice, quickly. A drive called `TRACKER L1` appears within 15 seconds.
3. Copy the file onto that drive. The board restarts by itself; a warning that the drive was removed is normal.
4. The screen shows the banshee-v logo. Connect from the MeshCore app as before.

**Beta boards:** the files and steps are on [the same page](https://high-charity.online/banshee-v-lite#download).

**Change your mind any time.** Put MeshCore's own file on the board the same way.

## Questions

**Do I need a different app?** No. It works with the MeshCore app over Bluetooth, as usual. The PIN is shown on the board's screen; on a board with no screen it is 123456, as in MeshCore.

**Do other people need it too?** No. It works with every MeshCore radio. The more people who run it, the quieter the mesh gets.

**Can others tell I'm running it?** Yes. The adverts your board sends carry the [banshee-v tag](../README.md#recognising-banshee-v-nodes). Messages don't.

**I have a Raspberry Pi. Is there more?** Yes: [banshee-v](https://high-charity.online/banshee-v) runs a companion, room server, repeater and bots on one radio.

## For developers

| | |
| --- | --- |
| [Build the firmware](firmware/README.md) | Every board, the app's commands, and exactly when the light flashes |
| [The simulation](sim/README.md) | The method, all the results, and what to know before relying on them |
| [The code](src) | Layers over MeshCore's own classes. MeshCore itself is not changed |

## Credit

banshee-v lite is by [nathanallmont](https://github.com/nathanallmont). It is built on MeshCore, by Scott Powell and the MeshCore contributors, which is MIT licensed: [MESHCORE-LICENSE.txt](MESHCORE-LICENSE.txt).

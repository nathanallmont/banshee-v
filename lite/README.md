# banshee-v lite

banshee-v's savings for ordinary MeshCore boards, with no computer: a repeater, or a companion you carry. **It has only run in a simulation so far. There is no firmware to install yet.**

| Saving | In | What it does |
| ------ | -- | ------------ |
| Quiet repeater | Repeater | Doesn't repeat a message once every node it hears directly has sent it, or is heard by another repeater that has. If it isn't sure, it repeats |
| Channel check | Both | Listens for any transmission before sending, not only one it is already receiving |
| Known path | Companion | Uses the way someone's advert arrived to send them a first message, instead of sending it to every repeater |

It also keeps each node to 10% of the time on air; MeshCore's own default is 50%.

They are layers over MeshCore's own classes ([src](src)). MeshCore itself is not changed.

## The simulation

[sim/sim.cpp](sim/sim.cpp) runs MeshCore's own routing, queueing and companion code for every node. Only the radio, the clock and the people are made up. MeshCore's repeater program needs a board to build, so its settings and its rules for repeating are copied into the simulation.

```
pip install ziglang        # a C++ compiler, if you have none
python lite/sim/run.py     # about four minutes
```

30 random layouts of each kind, an hour and a half each, 60 messages an hour, half to a channel and half to one person. A quarter of the people only listen. The layouts are not the ones used to tune it. Change is against MeshCore as it is.

| Layout | Nodes | Airtime | Messages delivered (points) |
| ------ | ----- | ------- | --------------------------- |
| Town, 12 repeaters | Repeaters only | -23% | +2.3 |
| | Companions only | -44% | +6.1 |
| | A quarter of both | -16% | +2.4 |
| | All | -51% | +6.9 |
| Chain of 8 repeaters | All | -31% | +3.4 |
| Town with 4 far places | All | -46% | +5.0 |

What to know before relying on that:

- It is a model. Real radio is messier, and this has not been tried on the air.
- Known path needs adverts. When only 3 in 10 people sent one, the saving with everything on fell to about 24%.
- It saves less when people move: about 25% when everyone does. Our companions by themselves were then also told less often that a message had arrived, though more did arrive.
- Two other ideas were tried and left out. A 4-hop limit saved airtime only by losing messages, and sending chat ahead of files made no difference.

MeshCore is MIT licensed: [MESHCORE-LICENSE.txt](MESHCORE-LICENSE.txt).

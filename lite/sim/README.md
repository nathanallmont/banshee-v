# The banshee-v lite simulation

[sim.cpp](sim.cpp) runs MeshCore's own routing, queueing and companion code for every node. Only the radio, the clock and the people are made up. MeshCore's repeater program needs a board to build, so its settings and its rules for repeating are copied into the simulation.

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

## What to know before relying on that

- It is a model. Real radio is messier, and the saving has not been measured on the air.
- Known path needs adverts. When only 3 in 10 people sent one, the saving with everything on fell to about 24%.
- It saves less when people move: with everyone moving every 20 minutes, 17 to 20% with everything on, and 1 to 5% with only the companions. Messages are then confirmed at least as often as with MeshCore as it is.
- Two other ideas were tried and left out. A 4-hop limit saved airtime only by losing messages, and sending chat ahead of files made no difference.

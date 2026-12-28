# The test places

A small world and a few rooms made only for testing: known ground, known distances, no passers-by. They need
FalloutNV.esm and nothing else, so the same place can be tried on the bare game and with the whole mod list.

```bash
python3 -m nvts cells                                                # list them
python3 -m nvts cells track --no-mods --codemod mods/dustrunner      # a code mod alone
python3 -m nvts cells track                                          # with your whole mod list
python3 -m nvts cells loot-range --no-mods --codemod <area-loot> --mod <area-loot-prompt>
```

Each start is a new game with a home and saves of its own. Nothing is added to your mods, load order or saves. To
reset a place, quit and open it again.

| Place | Cell | What is there |
|---|---|---|
| `hub` | `NVTSHub` | Doors to all the others |
| `track` | `NVTSTrack` | The vehicle track, outdoors |
| `loot-range` | `NVTSLootRange` | Bodies 3, 6, 9, 11 and 14 m from the first |
| `loot-walls` | `NVTSLootWalls` | A body in the same room, one behind the wall, one upstairs |
| `loot-items` | `NVTSLootItems` | A pile of 12 bodies; worn gear, a quest item, large amounts, nothing at all |
| `loot-prompt` | `NVTSLootPrompt` | One body alone; two with a full and an empty footlocker; two empty ones |

**Who was looted?** Every body and the full footlocker holds a token with its own name, such as `Token: 11 m`. After
looting, the tokens in your inventory say which ones it reached.

## The track

12 by 6 cells (702 by 351 m), flat, with a wall 14.5 m high round it that a car cannot climb.

| From the start, going | Lane | Measures |
|---|---|---|
| south | Strip | 600 m of flat asphalt, a marker every 50 m |
| north and east | Ramps | 7, 14, 21, 27 and 37 degrees up and down, 5.5 m high |
| | Side slope | 14 degrees across |
| | Bumps | 11 and 34 cm, every 1.8 m |
| | Jumps | up at 14 degrees, then a steep end 0.9, 1.8 and 3.7 m high |
| | Slabs | rows of concrete, 27 cm high |
| | Wall | 23 m long, 1.6 m high |
| far east | Turning circle | cones at 10, 20 and 30 m from the middle |

The door beside the start leads to the hub: in and straight out again is the test for a car that drops through the
ground.

## In a case or a recording

Name the cell and the rest is done: the plugin is added to that run, and the player stands on the place's marked spot.
`--pos=x,y,z` in a case's `args` picks another spot (`z` is the height of the eyes, 120 above the floor).

```json
{"id": "my-car-test", "world": "engine", "codemods": ["{repo}/mods/dustrunner"],
 "args": ["--play", "--cell", "NVTSTrack", "--pos=3000,6144,2168", "--heading=180"], "seconds": 30}
```

Dustrunner is parked facing to the player's left: `--heading=180` sends it east along the strip, `--heading=90` north
up the ramps.

`python3 -m nvts record --name bump --cell NVTSTrack` works too. Name the track with `--cell`, not only with `coc`: the
engine looks for an outdoor cell in the Mojave unless it is told the world, which the suite does for `--cell`.

## Changing them

[`testcells/layout.json`](../testcells/layout.json) holds every distance, body, item, door and slope. Change a number
and open the place again. `nvts/cells.py` turns it into a plugin for each run and says what does not fit, such as a
body outside its room or a door that leads nowhere. No plugin is kept in the repository, and nothing is copied out of
the game.

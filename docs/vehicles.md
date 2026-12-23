# A drivable car for NVForever

`mods/dustrunner` is a car you can drive, as a NVForever code mod: no ESP, no
xNVSE, no game assets. It replaces the upstream `wasteland-buggy` example, which
cannot be driven on NVForever 0.10.1 ([why](engine-bugs.md)). `tools/vehicle`
builds its model, checks models you make, and turns the game's own cars into
mods for your own use.

Tested on NVForever 0.10.1 with the base game and its DLC, on Windows. The mod
finds its place from where you stand, so nothing in it is tied to the Mojave; it
has not been tried on a TTW stack yet.

## Install

1. Copy `mods/dustrunner` into the `codemods` folder of your NVForever home, for
   example `<profile>/NVForever/codemods/dustrunner`.
2. Start the game, open **Settings → Code Mods**, switch **Dustrunner** on and
   accept its permissions. Switch **Wasteland Buggy** off: it uses the same keys.
3. Restart the game.

To write `codemods.ini` by hand instead, the permissions must be exactly these,
in this order:

```ini
[CodeMods]
dustrunner=1

[CodeModPermissions]
dustrunner=audio.play, config, events, game.read, game.write, input.bind, save, script.functions, ui, ui.overlay, vehicles.control, vfx.draw
```

## Driving

| Key | Does |
|---|---|
| B | parks the car on clear, level ground near you, whichever way you look |
| E | gets in (standing beside it) and out |
| W A S D, or the left stick | drive, brake and reverse, steer |
| Space | handbrake |
| L | headlights |
| G | trunk (T is the game's Wait key) |

The mouse looks around; the camera swings back behind the car by itself. A car
left on its side or roof is lifted and set on its wheels again. The car and its
trunk are kept in your saves.

**Settings → Code Mods → Dustrunner** has the top speed, engine power, grip,
camera distance, km/h and every key.

### Good to know

- **Get out before you fast-travel.** The engine keeps the driver in the seat, so
  a trip that starts there ends with you and the car back where it last stood.
- **Calling a car that has things in its trunk empties it.** The first press only
  warns; press B again to go ahead.
- There is no visible driver: the engine hides the player's body in a vehicle.
- People are not solid to it. You drive through them, unharmed.
- The keys do nothing while another window is in front of the game.
- **Leave the game's Physics rate at 60**, its default. The car's own physics counts
  on 60 steps a second; at 120 it is slow and wanders off its line.

## Your own model

The mod takes its measurements from `car.luau`, which the tools write, so there
is nothing to tune by hand when the model changes.

### One of the game's cars

```bash
python3 tools/vehicle/from_nif.py "meshes/vehicles/car10.nif" --mod my-mods/old-sedan --name "Old sedan"
```

This finds the model and its textures in the game's archives, fits new wheels
where the old hubs were, and writes a complete mod with its own id. It needs `nvts.json` (or `--engine-dir` and
`--data-dir`) for `fnvtool` and the game's files. Copy the folder into
`codemods` like any other mod.

| Option | For |
|---|---|
| `--list` | the model's loose pieces with their numbers, and stop |
| `--front -y` | a car that drives backwards (`meshes/vehicles/nv_chp-patrol-car.nif` needs it) |
| `--axles 80 -75`, `--track`, `--radius`, `--lift` | wheels in the wrong place or size |
| `--wheel fl=12 --wheel fr=13 --wheel rl=14 --wheel rr=15` | a model with four good wheels of its own |
| `--drop 7 9` | leaving pieces out |
| `--texture-size 512` | a smaller file |

`car10.nif`, `nv_chp-patrol-car.nif` and `nv_golfcart_01.nif` were converted and
driven in the game. **What it writes holds Bethesda's artwork: keep it to
yourself.** `my-mods/` is ignored by git for that reason.

### A model from Blender

Export a `.glb` (+Y up, images embedded, no compression) in which one node named
`car` sits at the origin and directly holds:

- `chassis`: everything that does not move;
- `wheel_fl`, `wheel_fr`, `wheel_rl`, `wheel_rr`: each with its origin at the
  hub, and with its rotation and scale applied;
- `steering_wheel`: optional, origin at its middle.

70 units are a metre, the ground is at height 0, and the car faces -Z in the
file. Then:

```bash
python3 tools/vehicle/glb.py my-car.glb   # says what would stop it loading or driving
```

It checks names, pivots and the engine's limits (16 MB, 200,000 vertices, 256
parts, 32 textures of 2048). Copy `mods/dustrunner`, give it its own `id`,
`name` and `function-prefix` in `codemod.toml`, and put the same id and prefix
and the hub positions that `glb.py` printed into `car.luau`.

`python3 tools/vehicle/build_dustrunner.py` builds the Dustrunner itself, sound
included; everything in it is made by that script and is under this
repository's licence.

## Handling

`physics.luau` works out springs, tyres, engine and knocks itself, 120 times a
second, and hands the engine one push a step. Change numbers there, then:

```bash
python3 tools/vehicle/simulate.py                    # 40 driving tests in a few seconds, no game
python3 -m nvts run --layer vehicle                  # six drives in the game
```

`simulate.py` needs [`luau`](https://github.com/luau-lang/luau/releases) on the
path or in the `LUAU` variable. Its limits fit the Dustrunner; a car of another
shape may miss one or two and still drive well.

## Testing a car

These console functions exist for tests (a converted car has its own prefix):

| Function | Does |
|---|---|
| `Dust_Spawn` | the same as B |
| `Dust_Enter`, `Dust_Exit` | get in from any distance, get out |
| `Dust_Drive <throttle> <steer> <seconds> [handbrake]` | drives by itself |
| `Dust_Lights`, `Dust_Trunk` | the same as L and G |
| `Dust_Status` | logs what the car did since the last call |

```
codemod[dustrunner]: dustrunner: status loose seated=1 travelled=57m speed=37kmh top=49kmh wheels=4 upright=1.00 clearance=2 highest=70 knocks=0 at=-62975,-76342,5407
```

`wheels` is how many touch the ground, `highest` the greatest height above it in
game units. Check those numbers, not only a screenshot: the upstream buggy
passes `exit_ok`, `no_errors` and "the picture exists" while it climbs into the
sky. `cases/vehicles.json` shows how:

```json
"log_peak:travelled=(\\d+)m >= 50",
"log_peak:highest=(-?\\d+) <= 250"
```

`vehicle-keys` presses real keys, so leave the game window in front while it runs.

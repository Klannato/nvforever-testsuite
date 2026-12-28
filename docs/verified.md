# Verified against NVForever 0.10.1

What this suite and the Dustrunner have been checked against, and the engine
behaviour that shaped them. Two rounds:

- **2026-12-22, this version**, on Windows 10, with the base game and its DLC;
- **earlier, the first version**, on Linux, with a 508-mod TTW stack and 202
  plugins. Those results are marked *first version*. This version has not been
  run on that stack yet; on Linux only its self-tests have (Python 3.14).

## In the game

| Case | Result | Notes |
|---|---|---|
| `l0-engine-version`, `l0-engine-screenshot` | pass | |
| `l1-boot-menu` | pass | 32 s in all |
| `l2-testmentats` | pass | |
| `l2-testmentats-golden` | pass, golden skipped | two runs of the same cell differ by RMSE 0.0037 (limit 0.02) |
| `l3-*`: Goodsprings, Primm, Freeside, Boulder City, Strip, Sharecropper Farms | pass | |
| `l3-megaton`, `l3-vault101` | not run | need TTW; passed in the *first version* |
| `vehicle-park`, `vehicle-drive`, `vehicle-keys`, `vehicle-pad`, `vehicle-indoors`, `vehicle-in-and-out`, `vehicle-travel-seated` | pass | the drive covers about 60 m, top speed 52 km/h |

At 60 km/h the car used to shake against the camera by 10 units on average and up
to 36. Since 2026-12-23 it is 0, at 59 and at 99 fps.

## Mods, in the game

Small mods made for the purpose, since the test machine has no mod pack:

- Two mods repaint the same ground, red above blue in `modlist.txt`: the ground is
  red. With green in the overwrite folder, it is green. (The *first version*
  merged the other way round and left the overwrite folder out, so its results on
  a pack with conflicts are for a different load order than the player's.)
- `bisect` on four mods, one with a plugin the engine cannot read: that mod alone
  is named after 5 runs, one minute in all.

## Recording and replay

Checked again on 2026-12-24 with recorder 0.4, on Windows, with the base game. Each
session below was recorded in the game with keys sent by the engine's test aids in
place of a person, and then replayed.

| Session | Replay | Worst point |
|---|---|---|
| a walk into the saloon and a look around | pass | 7.3 units, 0.00° |
| three pages of the Pip-Boy, a message box, walking on | pass | 1.6 units, 0.00° |
| a conversation with two choices | pass | 0.1 units, 0.04° |
| from a save, with a controller | pass | 3.5 units, 0.00° |
| a door, a conversation begun by a script, a pause | pass on the second try | 1.3 units, 0.04° |
| in through a door and out again | pass on the second try | 1.1 units, 0.02° |
| a drive in the Dustrunner | **fail** | 2,700 units |

The limits are 150 units and 2°. The first tries of the two with doors missed the
door and said so. In the drive every key came at its time, within 0.02 s, and the car
still took another line: its physics are not the same twice.

All were played with the script trace on, which leaves the engine attended: message
boxes stay open until somebody answers them.

What the replay before this one got wrong, all found by replaying such sessions:

- It never got past a conversation, a message box or a loading screen: those take
  another time in every run, and the keys after them came too early or too late.
- The recorder used a test aid (`NVF_PLAY_TEST_MOTION_TRACE`), which makes the engine
  close message boxes and answer people by itself *while a person plays*.
- F10, the old mark key, opens the nearest container in a run with key aids.
- Keys alone do not find a door again. The same press of E at the same place opened
  it in some runs only, when the crosshair was just beside it. That is why a replay
  that got lost is tried once more with the player put back on the recorded places.

### Key names

`input.register_action` returns success before the engine has read the key's
name. A name the parser (`parse_dynamic_bind`) does not know is accepted and
never fires. Ten of the first recorder's 37 bindings were like that on 0.10.1:
`Left Mouse`, `Right Mouse`, `Middle Mouse`, `Left Ctrl`, `Esc`, `KeyF10` and
the arrows, so "all 37 bindings accepted" did not mean that they worked. The
table now uses the parser's names (`MouseLeft`, `ControlLeft`): 31 of its 35 work
on 0.10.1, and the other four, the arrow keys, work on newer engines. Esc has no
name at all. `record` says which binds the engine cannot hear.

### Clocks

- Every log line carries a UTC time stamp, the recorder's lines as well, so the log
  is the one clock. Times count from the end of the first loading screen, as the
  engine's own test aids and `--run-seconds` do.
- With `NVF_PLAY_AIDS_FROM_SCRIPTS=1` the engine holds the aids back when the scripts
  start later than 6.5 s, and says by how much (`test aids: clock starts when …`).
  `NVF_PLAY_TEST_GOTO` is not held back. On the test machine it is always 0 s; 2.7 s
  has been seen elsewhere.
- One unknown name in `NVF_PLAY_TEST_KEYS` makes the engine drop the whole list, with
  no more than a warning. A case whose aid was refused is reported as an error.

## Engine behaviour worth knowing

- `modlist.txt` lists the highest priority **first**, and MO2's overwrite folder
  beats every mod (`crates/fnv-install/src/mo2.rs`).
- The MO2 loader wants `# This file was automatically generated by Mod
  Organizer.` as the **first line** of `plugins.txt`; the view writes it.
- `--version` prints to stdout and writes no log, so such cases use `stdout_re:`.
- With `--play`, the suite sets `NVF_PLAY_AIDS_FROM_SCRIPTS=1`, so aid times
  count from the first frame in the world and not from loading.
- Mod Organizer marks `Fallout.ini` read-only, and Windows does not delete
  read-only files. The view copies such files without the mark. It never takes
  the mark off a hard link, because that would change the live mod.
- The engine approves a code mod only when `codemods.ini` lists exactly the
  permissions of its `codemod.toml`, **in alphabetical order**.
- A code mod that calls an API without its permission fails with nothing but
  `init failed` in the log, as a warning. `no_script_errors` counts it.
- Code mods hear no keys while the game window is not in front. Cases that press
  keys have to run with nobody else at the computer.
- `coc` needs a cell with a marker or a door: `ElDoradoDryLake` works,
  `IvanpahDryLake` does not (`--cell IvanpahDryLake` does).
- The test console cannot `save`; `"NVF_PLAY_TEST_KEYS": "24:f5"` can.

Engine bugs are in [engine-bugs.md](engine-bugs.md).

## Still to verify

- This version and the Dustrunner in the game on Linux, and on a TTW stack or any
  large mod pack.
- A recording played by a person, with a mouse, for several minutes. The sessions
  above were short and their keys came from test aids.
- A recording with a real controller in somebody's hands.
- A replay on a machine whose scripts start late (only the stand-in engine of the
  self-tests has done that).

# NVForever bugs found with this suite

Found on 0.10.1. The code for the first two is unchanged in the `main` branch of
2026-12-22 (80e5141). None has been reported yet; each entry is written so that
it can be pasted into an issue.

## 1. A spawned vehicle climbs its own V.A.T.S. box into the sky

**What happens.** Any vehicle with wheels, the `wasteland-buggy` example
included, rises steadily (roughly 300 units a second) as soon as its wheels or
hull reach its own collision box. There is no error in the log.

**Reproduce.** Enable `examples/codemods/wasteland-buggy`, start with
`--play --cell Goodsprings`, run `Buggy_Spawn`, `Buggy_Enter`, `Buggy_DriveDemo`
in the console and log `vehicles.get_vehicle_state(...).pos.z`.

**Cause.** `drive_vehicles` in `engine/nvforever/src/codemod_vehicles.rs` adds a
static box (`vehicle_collider_box`, half extents 48 x 90 x 28, ref
`VEHICLE_VATS_REF_BASE + n`) at the vehicle's position so that V.A.T.S. can
target it. The vehicle's own suspension rays and hull contacts are tested
against the static world, that box included. The wheels stand on it, the vehicle
rises, the box is moved up after it, and so on. The box is also axis-aligned: it
does not turn with the vehicle.

**Fix.** Leave refs from `VEHICLE_VATS_REF_BASE` up out of vehicle wheel rays
and contacts, or keep those boxes in a layer that only targeting asks.

**What the Dustrunner does.** Its origin sits 80 units above the centre of mass,
out of the wheels' way, it declares no wheels to the engine, and it casts its own
rays and looks through hits on those refs.

## 2. A code mod dies on a long loading screen

**What happens.** A mod that does ordinary work in `movement-tick` is switched
off during a long loading screen:
`codemod[...]: gameplay stopped after 45646 fuel: all fuel consumed`.

**Cause.** `movement-tick` is still delivered while the loading screen is up,
but `begin_frame` in `crates/fnv-codemod/src/runtime.rs` refills `frame_fuel`
only when `time.frame` changes, and the game's frame counter stands still. A few
hundred ticks share one frame's fuel. Hearing the event is enough: a mod that does
nothing in it was stopped by loads of 412 and 735 frames.

**Fix.** Refill once per engine frame, or do not send `movement-tick` while the
game is stopped.

**What the Dustrunner does.** It unsubscribes from `movement-tick` when the game
clock stands still, and subscribes again from `tick`.

## 3. Vehicles fall while a loading screen is up

Vehicle physics keeps running on the loading screen, over ground that is not
loaded, and the mod's `tick` is not called. Vehicles drop thousands of units. A
seated player stays pinned to the vehicle, so fast travel from the seat is
undone.

**Fix.** Stop vehicle physics with the rest of the world, and dismount the
player on travel.

**What the Dustrunner does.** It notes where the car last stood and puts it back
there. Ground that has loaded again above the car is solid from below, so if it
does not get back within 1.5 s it is made anew.

## 4. Vehicles shake at speed

**What happens.** A driven vehicle shakes back and forth in the picture, further
the faster it goes: 10 units on average and up to 36 at 60 km/h and 90 fps.

**Cause.** Two things. `render_snapshot` in `engine/nvf-play/src/codemod_p2d.rs`
hands on the pose of the last physics step as it is, so at more than 60 frames a
second some frames move the vehicle and some do not (loose objects and the player
are drawn between steps, by `Stepper::alpha`). And `place_camera` runs in
`PlaySet::Physics`, before the mods' `movement-tick`, so a mod's camera shows
where the vehicle was a frame ago.

**Fix.** Draw vehicles between steps too, give mods that pose, and apply mods'
camera layers after `movement-tick`.

**What the Dustrunner does.** `Physics.glide` works out the pose between steps;
the model is drawn, and the next frame's camera placed, from that same pose.

## 5. Smaller ones

- `input.register_action` answers before the engine has read the key's name, so
  a name it does not know (`Left Mouse`, `Esc`, `ArrowUp` on 0.10.1) looks
  accepted and never fires.
- `align` in `hud_overlay.draw_text` changes nothing for a single line: the text
  box is only as wide as its text and always starts at `x`.
- `fnvtool codemod check` accepts a mod that calls an API it has no permission
  for, and in the game the log says only `init failed`, not which permission.
- `input-action` tells a mod about other mods' actions too, by name alone, so
  action names have to be unique.
- The test aid `NVF_PLAY_TEST_CONSOLE` cannot run `save`: "a menu is open". (The
  open console is that menu.) Use `NVF_PLAY_TEST_KEYS` with `f5`.

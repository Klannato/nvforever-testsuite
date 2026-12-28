# Playing through quests: research

2026-12-27, engine 0.10.2, TwoWastelandsForever snapshot of 14:44 (200 plugins). Everything here was run
offline with `fnvtool`; no game was started. Step 1 of the
proposed build has since been built: `python3 -m nvts quests` (see the README).

## Finding

The engine already has the hard parts, so the suite needs a layer around them, not a quest player of its own.

| Piece | Where | What it does |
|---|---|---|
| Quest chains | upstream `crates/fnv-game/walkthrough/ttw/` | 80 TTW quests as JSON steps. 13 files cover the Fallout 3 main story, Vault 101 to Take It Back! |
| `fnvtool script run` | installed | Runs a chain with no graphics: real scripts, dialogue and stages; travel, fights and NPC walks are faked |
| `nvforever --play --pilot <chain>` | installed | Plays the same chain in the real game: walks the navmesh, talks, fights, and reports soft locks |
| `fnvtool quest sweep` | installed | Static search for soft-lock shapes in the plugins |

Upstream: issue 2365, `docs/design/quest-pilot.md`, `docs/handoff/mq-walkthrough-2026-10-27.md`.

## Trial on this pack

All 13 main-story chains ran twice: on TTW alone (control) and on the full list. 10 to 19 s and about 4 GB each;
all 26 runs took under 2 minutes, three at a time.

- **No main-story script break found.** Both load orders set the same quest stages in every chain, apart from one
  sound mod's own quest. The full list added two failed script calls, both in one NVWillow dialogue line
  (0x6905A501).
- Differences and failures, all explained:

| Chain | Runs | Cause | Kind |
|---|---|---|---|
| MQ06, MacCready's Speech choice missing | full | `BiRepChecks.esm` requires Speech 75. With Speech 100 the chain completes | mod working as designed |
| Vault 101, no start box | full | `TTW No Mojave Start Option.esp` replaces the start script. The chain still completes | mod working as designed |
| MQ09, Sarah's choices missing | both | The chain waits 60 s, less than the conversation takes. With 150 s it completes | chain timing |
| MQ05, stage 26 not reached | both | The chain waits 2 s, less than the quest script's interval. With 10 s it is reached | chain timing |

- **It catches a planted fault.** A plugin that renumbers MQ02 stage 30 made `MQ02 30` and `MQ02 40` fail and logged
  `stage_ignored: undefined_stage`. The quest still reached "completed", so checks must read every milestone, not
  only the ending.

## A break the chains step over: Waters of Life

Three times in MQ05 Dad talks over an intercom, and the **end** script of his line sets the next stage: the pumps
(stage 40), the fuses (60) and the mainframe (65). Using that intercom while he is still talking cuts the line, and
the engine does not run the end script of a cut line. The panel works only once, so the quest stops there.

- Seen in the player's logs of 2026-12-27, twice at the mainframe: 6 s and 14 s into a 25 s line.
- Repeated offline at all three places, with and without mods. The upstream chain always waits, so it passes.
- `SetStage MQ05 40`, `60` or `65` at the place it stopped lets the quest finish (offline, full list).
- The code is the same in upstream `main` on that day, and no report of it was found there. Whether the original game
  also loses the stage is not known; upstream marks its rule for cut lines as a hypothesis.

The suite keeps all three as known bugs, and says so when an engine update fixes them.
`mods/quest-patches` in the TwoWastelandsForever project repairs them.

### The same break elsewhere in the main story

Every line said in the world on the 12 chains whose end sets a quest stage, or a variable in the same frame, was cut
half way by using its speaker: 111 lines, on the full list. 65 could be cut and 43 of those cost the quest something.

| Where | Lines | Can it happen in play? |
|---|---|---|
| Waters of Life intercoms | 3 | **Yes, and the quest stops** |
| Following in His Footsteps, Lyons' squad at Galaxy News Radio | 17 | Yes, but only their talk stops. Later triggers go on, and nothing found needs the lost stages |
| Finding the Garden of Eden, Autumn and the President | 2 | No: the controls are locked until the President's last line |
| Vault 101: birthday, G.O.A.T. and the moves between them | 21 | No: the controls are locked |

Not covered: lines off the chains' route, scenes the headless runner stands in for (Autumn at Project Purity), side
quests and the add-ons. A text search finds 287 such lines in the whole game.

## Soft-lock sweep

17 s. Leads from reading the data, not confirmed bugs:

- 12 conversation lines with no way out, none of them in TTW itself: 11 are Ranger Rubin in `TheInheritance.esm`
  (quest `aaInheritancePost09`), 1 is Felina in `NewVegasBountiesIII.esm` (0x6403E40E).
- `ExtraGoodies - TTW.esp` changes the quest scripts of DLC02OA1 (Aiding the Outcasts) and DLC05MZ1 (Not of This
  World), which take the player's controls. The first has no release the sweep could find.

## What headless runs cannot see

- NPCs that never arrive, blocked doors, unreachable objects, fights. Upstream lists these as most quest blockers.
- State carried between quests: each chain starts from a prepared state, not from the end of the one before.
- Other routes. The Tranquility Lane chain takes the failsafe, so it skips Betty's tasks, where a player with a
  similar list reported a bug (upstream issue 10268).
- Probably the pack's 191 files in `NVSE/Plugins/Scripts`: upstream's notes say the game runs those, and name a
  separate offline checker.

## Proposed build

1. **`nvts quests`, headless.** Run the chains on TTW alone and on the full list, and fail on a missed milestone,
   changed stage, undefined stage or new script error. Keep a reviewed list of accepted differences with a reason
   each, and per-pack inputs such as Speech 100. Bisect failures by plugin, at about 10 s a try.
2. **Live pilot.** The same chains through `--pilot` in the suite's throwaway home. Start with MQ02. Upstream
   averaged about 9 minutes a chain, so roughly 2 hours for the main story. Not tried on this pack yet.
3. **Campaign.** `--pilot-campaign` plays the chains in one continuous game, which covers carried-over state.
4. **More routes and side quests**, starting with Betty's tasks. 67 more TTW chains exist upstream.

The chains are GPL-3 and this repository is MIT, so download them at the tag that matches the installed engine
instead of committing them. Five of the 13 files differ from, or are absent at, `v0.10.2`.

## Script sweep

`fnvtool script sweep` ran all 25,500 quest-stage, dialogue, terminal and package scripts of the full list once each,
out of context, in about 10 minutes. 416 met a problem. Most are the test's own: a script run alone has no caller or
an empty reference. No plain-TTW control was run, so these are not split into pack and base game.

One is a real engine gap: `TweaksTTW.esm` INFO 0x04BD95 calls `DuplicateNPCStats`, which 0.10.2 has not built.

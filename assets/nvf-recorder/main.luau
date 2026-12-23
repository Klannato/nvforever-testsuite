-- nvf-recorder: play-test recorder used by the nvts test suite.
-- Emits [REC] lines into the engine log:
--   * every bound input action (key/button press and release, with action name)
--   * MARK events for the mark key (config.toml: mark_key, F10 by default)
--   * player movement ticks (feet/velocity/grounded, every 0.25 s of game time)
--   * move-axis changes (for replay MOVE entries)
-- The action bindings cover the gameplay inputs replay needs (use/aim, VATS,
-- menus, movement, inventory, quick slots). Plain input.register_action does
-- not consume or steal the game's own key binding. `t` is the movement-tick
-- clock; nvts maps events onto the engine clock using the log wall timestamps.
local PLAYER = 0x14

local t = 0.0
local last_pose_log = -1.0
local last_mx = 99.0
local last_my = 99.0
local marks = 0

-- Only names the engine's own parser knows (parse_dynamic_bind) ever fire.
-- input.register_action answers before the engine has read the name, so a name
-- such as "Left Mouse" or "Esc" looks accepted and then stays silent; the
-- suite's self-test checks this table against the parser's list.
local BINDINGS = {
    -- Recording controls (config.toml's mark_key and stop_key win)
    { "rec.mark", "F10" },
    { "rec.stop", "F11" },
    { "rec.f6", "F6" },
    { "rec.f7", "F7" },
    -- Gameplay keys the replay needs to reproduce (binds do not steal keys)
    { "rec.e", "KeyE" },
    { "rec.tab", "Tab" },
    { "rec.use", "MouseLeft" },
    { "rec.aim", "MouseRight" },
    { "rec.middle", "MouseMiddle" },
    { "rec.enter", "Enter" },
    -- Esc has no name a code mod may use. The arrows work on engines newer than
    -- 0.10.1; there these four are silent.
    { "rec.up", "ArrowUp" },
    { "rec.down", "ArrowDown" },
    { "rec.left", "ArrowLeft" },
    { "rec.right", "ArrowRight" },
    { "rec.sneak", "ControlLeft" },
    { "rec.shift", "ShiftLeft" },
    { "rec.space", "Space" },
    { "rec.r", "KeyR" },
    { "rec.v", "KeyV" },
    { "rec.f", "KeyF" },
    { "rec.c", "KeyC" },
    { "rec.g", "KeyG" },
    { "rec.q", "KeyQ" },
    { "rec.t", "KeyT" },
    { "rec.z", "KeyZ" },
    { "rec.x", "KeyX" },
    { "rec.d1", "Digit1" },
    { "rec.d2", "Digit2" },
    { "rec.d3", "Digit3" },
    { "rec.d4", "Digit4" },
    { "rec.d5", "Digit5" },
    { "rec.d6", "Digit6" },
    { "rec.d7", "Digit7" },
    { "rec.d8", "Digit8" },
    { "rec.d9", "Digit9" },
}

local function log_bind(name, bind)
    local ok, res, err = pcall(input.register_action, name, bind)
    if not ok then
        log.info(string.format("[REC] bind %s -> %s ERROR %s", name, bind, tostring(res)))
    elseif res == nil or res == false then
        log.info(string.format("[REC] bind %s -> %s FAILED %s", name, bind, tostring(err)))
    else
        log.info(string.format("[REC] bind %s -> %s ok", name, bind))
    end
end

function on_init()
    events_v02.subscribe("movement-tick")
    events_v02.subscribe("input-action")
    local chosen = { ["rec.mark"] = config.get_text("mark_key"), ["rec.stop"] = config.get_text("stop_key") }
    for _, b in ipairs(BINDINGS) do
        log_bind(b[1], chosen[b[1]] or b[2])
    end
    log.info("[REC] recorder probe initialized")
end

function on_event_v02(kind, data)
    if kind == "input-action" then
        log.info(string.format("[REC] key t=%.3f name=%s pressed=%s", t, data.name, tostring(data.pressed)))
        if data.pressed and data.name == "rec.mark" then
            marks = marks + 1
            log.info(string.format("[REC] MARK t=%.3f index=%d", t, marks))
        end
    elseif kind == "movement-tick" then
        if data.actor == PLAYER then
            t = t + (data.dt or 0.0)
            local mx = input.axis("move-x") or 0.0
            local my = input.axis("move-y") or 0.0
            local lx = input.axis("look-x") or 0.0
            local ly = input.axis("look-y") or 0.0
            if math.abs(mx - last_mx) > 0.01 or math.abs(my - last_my) > 0.01 then
                last_mx = mx
                last_my = my
                log.info(string.format("[REC] axis t=%.3f move=%.2f,%.2f look=%.3f,%.3f", t, mx, my, lx, ly))
            end
            if t - last_pose_log >= 0.25 then
                last_pose_log = t
                log.info(string.format(
                    "[REC] move t=%.3f feet=%.1f,%.1f,%.1f vel=%.1f,%.1f,%.1f grounded=%s swim=%s slide=%s look=%.3f,%.3f",
                    t, data.feet.x, data.feet.y, data.feet.z,
                    data.velocity.x, data.velocity.y, data.velocity.z,
                    tostring(data.grounded), tostring(data.swimming), tostring(data.sliding),
                    lx, ly))
            end
        end
    end
end

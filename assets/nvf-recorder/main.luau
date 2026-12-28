-- nvf-recorder: play-test recorder used by the nvts test suite.
-- Writes [REC] lines into the engine log; nvts reads them back with the log's
-- own time stamps, so everything in a recording is on one clock:
--   * pose      where the player stands and looks, 20 times a second
--   * key       every key, mouse button and controller button, down and up
--   * axis      the movement stick (or the movement keys) changing
--   * menu      a menu opening or closing
--   * activate  what the player used
--   * MARK      the mark key (config.toml: mark_key, F12 by default)
-- The pose comes from the scripts' GetPos and GetAngle rather than from a
-- NVF_PLAY_TEST_* aid: with one of those set the engine takes the session for an
-- unattended one, and then closes message boxes and leaves conversations by itself.
-- input.register_action does not take a key away from the game.
local PLAYER = 0x14
local POSE_EVERY = 0.05 -- seconds
local STILL_EVERY = 1.0 -- while nothing changes

local t = 0.0 -- seconds of play; ticks go on in menus and stop in the pause menu
local last_pose, last_pose_at = "", -10.0
local pose_failed = false
local last_mx, last_my = 0.0, 0.0
local marks = 0

-- An action is called rec.<name of the key in NVF_PLAY_TEST_KEYS>, so the replay
-- presses what was recorded. The second name is the one the engine's own parser
-- knows (parse_dynamic_bind); register_action answers before the engine has read
-- it, so a name such as "Left Mouse" or "Esc" looks accepted and stays silent.
-- The suite's self-test checks this table against both lists.
local BINDINGS = {
    { "rec.space", "Space" },
    { "rec.tab", "Tab" },
    { "rec.enter", "Enter" },
    { "rec.shift", "ShiftLeft" },
    { "rec.ctrl", "ControlLeft" },
    { "rec.alt", "AltLeft" },
    { "rec.mouse-left", "MouseLeft" },
    { "rec.mouse-right", "MouseRight" },
    { "rec.mouse-middle", "MouseMiddle" },
    -- Esc has no name a code mod may use (nvts reads the pause menu from the log).
    -- These six work on engines newer than 0.10.1; there they are silent.
    { "rec.up", "ArrowUp" },
    { "rec.down", "ArrowDown" },
    { "rec.left", "ArrowLeft" },
    { "rec.right", "ArrowRight" },
    { "rec.pageup", "PageUp" },
    { "rec.pagedown", "PageDown" },
    -- A controller, with Input Device = Controller.
    { "rec.pad-A", "PadA" },
    { "rec.pad-B", "PadB" },
    { "rec.pad-X", "PadX" },
    { "rec.pad-Y", "PadY" },
    { "rec.pad-LB", "PadLB" },
    { "rec.pad-RB", "PadRB" },
    { "rec.pad-LT", "PadLT" },
    { "rec.pad-RT", "PadRT" },
    { "rec.pad-LS", "PadL3" },
    { "rec.pad-RS", "PadR3" },
    { "rec.pad-Back", "PadBack" },
    { "rec.pad-Start", "PadStart" },
    { "rec.pad-DpadUp", "PadDpadUp" },
    { "rec.pad-DpadDown", "PadDpadDown" },
    { "rec.pad-DpadLeft", "PadDpadLeft" },
    { "rec.pad-DpadRight", "PadDpadRight" },
}
for c in string.gmatch("abcdefghijklmnopqrstuvwxyz", ".") do
    table.insert(BINDINGS, { "rec." .. c, "Key" .. string.upper(c) })
end
for n = 0, 9 do
    table.insert(BINDINGS, { "rec." .. n, "Digit" .. n })
end
for n = 1, 12 do
    table.insert(BINDINGS, { "rec.f" .. n, "F" .. n })
end

local function bind(name, key)
    local ok, res, err = pcall(input.register_action, name, key)
    local answer = "ok"
    if not ok then
        answer = "ERROR " .. tostring(res)
    elseif not res then
        answer = "FAILED " .. tostring(err)
    end
    log.info(string.format("[REC] bind %s -> %s %s", name, key, answer))
end

function on_init()
    events_v02.subscribe("input-action")
    for _, kind in { "tick", "menu-open", "menu-close", "activate" } do
        events.subscribe(kind)
    end
    for _, b in BINDINGS do
        bind(b[1], b[2])
    end
    bind("rec.mark", config.get_text("mark_key") or "F12")
    bind("rec.stop", config.get_text("stop_key") or "F11")
    log.info("[REC] recorder ready")
end

local function place(name, axis)
    return script.call(name, PLAYER, { axis })
end

local function log_pose()
    -- GetAngle X is the pitch turned round: -89 looks up.
    local ok, x, y, z, heading, pitch = pcall(function()
        return place("GetPos", "X"), place("GetPos", "Y"), place("GetPos", "Z"),
            place("GetAngle", "Z"), -place("GetAngle", "X")
    end)
    if not ok then
        if not pose_failed then
            pose_failed = true
            log.warn("[REC] no pose: " .. tostring(x))
        end
        return
    end
    local pose = string.format("pos=%.1f,%.1f,%.1f heading=%.2f pitch=%.2f", x, y, z, heading, pitch)
    if pose ~= last_pose or t - last_pose_at >= STILL_EVERY then
        last_pose, last_pose_at = pose, t
        log.info(string.format("[REC] pose t=%.3f %s", t, pose))
    end
end

local since_pose = POSE_EVERY

local function tick(dt)
    t = t + dt
    local mx = input.axis("move-x") or 0.0
    local my = input.axis("move-y") or 0.0
    if math.abs(mx - last_mx) > 0.01 or math.abs(my - last_my) > 0.01 then
        last_mx, last_my = mx, my
        log.info(string.format("[REC] axis t=%.3f move=%.2f,%.2f", t, mx, my))
    end
    since_pose = since_pose + dt
    if since_pose >= POSE_EVERY then
        since_pose = 0.0
        log_pose()
    end
end

function on_event(kind, data)
    if kind == "tick" then
        tick(data.dt)
    elseif kind == "menu-open" or kind == "menu-close" then
        log.info(string.format("[REC] menu t=%.3f %s %s", t, kind == "menu-open" and "open" or "close", tostring(data.name)))
    elseif kind == "activate" and data.by == PLAYER then
        log.info(string.format("[REC] activate t=%.3f ref=%08X", t, data.target))
    end
end

function on_event_v02(kind, data)
    if kind ~= "input-action" then
        return
    end
    if data.name == "rec.mark" then
        if data.pressed then
            marks = marks + 1
            log.info(string.format("[REC] MARK t=%.3f index=%d", t, marks))
        end
    else
        log.info(string.format("[REC] key t=%.3f name=%s pressed=%s", t, data.name, tostring(data.pressed)))
    end
end

-- Drives the car's physics on made-up ground, without the game, in a second or two:
--
--   python tools/vehicle/simulate.py          (needs the `luau` command; see docs/vehicles.md)
--
-- The runner puts car.luau and physics.luau in front of this file. World below stands in
-- for the engine: gravity, whole 1/60 s steps, a one-frame-old state, and forces that act
-- on the next step only.

local vec, dot, length = vector.create, vector.dot, vector.magnitude
local STEP, LIFT = Physics.STEP, Physics.LIFT

local ground -- (x, y) -> height
local walls = {} -- { point, normal } planes that rays also hit

local function ground_normal(x, y)
    local e = 0.5
    return vector.normalize(vec(ground(x - e, y) - ground(x + e, y), ground(x, y - e) - ground(x, y + e), 2 * e))
end

local function cast(a, b)
    local best, normal = nil, nil
    -- March down to the ground, then close in on it.
    local last = 0
    for i = 1, 40 do
        local t = i / 40
        local p = a + (b - a) * t
        if p.z < ground(p.x, p.y) then
            local lo, hi = last, t
            for _ = 1, 24 do
                local mid = (lo + hi) / 2
                local q = a + (b - a) * mid
                if q.z < ground(q.x, q.y) then hi = mid else lo = mid end
            end
            local q = a + (b - a) * hi
            best, normal = hi, ground_normal(q.x, q.y)
            break
        end
        last = t
    end
    for _, wall in walls do
        local before, after = dot(a - wall[1], wall[2]), dot(b - wall[1], wall[2])
        if before > 0 and after < 0 then
            local t = before / (before - after)
            if not best or t < best then
                best, normal = t, wall[2]
            end
        end
    end
    if not best then
        return nil
    end
    local p = a + (b - a) * best
    return { point = { x = p.x, y = p.y, z = p.z }, normal = { x = normal.x, y = normal.y, z = normal.z } }
end

spatial = {
    raycast_batch = function(rays)
        local out = {}
        for i, ray in ipairs(rays) do
            out[i] = cast(vec(ray.from.x, ray.from.y, ray.from.z), vec(ray.to.x, ray.to.y, ray.to.z))
        end
        return out
    end,
}

local World = {}
World.__index = World

local function world(options)
    ground, walls = options.ground or function() return 0 end, options.walls or {}
    Physics.setup(CAR, { top_speed = options.top_speed or 1720, power = 1, grip = 1 })
    local at = options.at or vec(0, 0, 0)
    local normal = ground_normal(at.x, at.y)
    local pos, turn = Physics.rest_pose(vec(at.x, at.y, ground(at.x, at.y) + (options.drop or 0)), options.up or normal, vec(0, 1, 0))
    local _, _, up = Physics.axes(turn)
    return setmetatable({
        x = pos - up * LIFT, q = turn, v = options.v or vec(0, 0, 0), w = vec(0, 0, 0),
        controls = { throttle = 0, steer = 0, brake = 0, handbrake = false },
        fps = options.fps or 60, owed = 0, carry = 0, force = vec(0, 0, 0), torque = vec(0, 0, 0), time = 0, max_z = -1e9, shake = 0,
    }, World)
end

local function record(v)
    return { x = v.x, y = v.y, z = v.z }
end

function World:state()
    local _, _, up = Physics.axes(self.q)
    return { pos = record(self.x + up * LIFT), rot = self.q, linear_vel = record(self.v), angular_vel = record(self.w) }
end

--- The engine's part of a frame: whole steps, the script's push in the first of them.
function World:step()
    self.v += self.force - vec(0, 0, Physics.GRAVITY * STEP)
    self.w += self.torque
    self.force, self.torque = vec(0, 0, 0), vec(0, 0, 0)
    self.x += self.v * STEP
    local w, q = self.w * (STEP / 2), self.q
    local x = q.x + w.x * q.w + w.y * q.z - w.z * q.y
    local y = q.y + w.y * q.w + w.z * q.x - w.x * q.z
    local z = q.z + w.z * q.w + w.x * q.y - w.y * q.x
    local s = q.w - w.x * q.x - w.y * q.y - w.z * q.z
    local n = 1 / math.sqrt(x * x + y * y + z * z + s * s)
    self.q = { x = x * n, y = y * n, z = z * n, w = s * n }
end

function World:run(seconds, each)
    for i = 1, math.floor(seconds * self.fps + 0.5) do
        local dt = 1 / self.fps * (1 + (self.uneven or 0) * math.sin(i * 2.4))
        self.dt = dt
        -- the script's tick, with the state the last frame left
        self.carry += dt
        if self.moved ~= false or self.carry >= STEP then
            local steps = math.clamp(math.floor(self.carry / STEP + 0.5), 1, 8)
            self.carry = math.clamp(self.carry - steps * STEP, -STEP, STEP)
            local out = if self.anchor then Physics.hold(self:state(), self.anchor, self.anchor_turn, steps) else Physics.drive(self:state(), self.controls, steps)
            self.force += out.dv
            self.torque += out.dw
            self.out = out
        end
        self.owed += dt
        self.moved = false
        while self.owed >= STEP - 1e-9 do
            self.owed -= STEP
            self:step()
            self.moved = true
        end
        self.time += dt
        self.max_z = math.max(self.max_z, self.x.z - ground(self.x.x, self.x.y) - Physics.com_height())
        if each then each(self) end
    end
    return self
end

function World:clearance(): number
    return self.x.z - ground(self.x.x, self.x.y) - Physics.com_height()
end

-- --- the tests -----------------------------------------------------------------------
local failed, passed = 0, 0
local function test(name, run)
    local problems = {}
    local function check(ok, text, ...)
        if not ok then
            table.insert(problems, string.format(text, ...))
        end
    end
    local fine, err = pcall(run, check)
    if not fine then
        table.insert(problems, tostring(err))
    end
    if #problems == 0 then
        passed += 1
        print("ok    " .. name)
    else
        failed += 1
        print("FAIL  " .. name .. ": " .. table.concat(problems, "; "))
    end
end

local function near(a, b, by) return math.abs(a - b) <= by end
local FPS = { 30, 60, 75, 144 }

for _, fps in FPS do
    test(`stands still on level ground at {fps} fps`, function(check)
        local w = world({ fps = fps, drop = 10 })
        w.controls.brake = 1
        w:run(3)
        local lo, hi = 1e9, -1e9
        local from = w.x
        w:run(2, function(s) lo, hi = math.min(lo, s.x.z), math.max(hi, s.x.z) end)
        check(near(w:clearance(), 0, 2.5), "rides %.1f units off its height", w:clearance())
        check(hi - lo < 0.6, "bounces by %.2f units", hi - lo)
        check(length(w.x - from) < 0.6 and length(w.w) < 0.05, "crept %.2f units, turning at %.3f rad/s", length(w.x - from), length(w.w))
    end)
    test(`gets away and reaches its top speed at {fps} fps`, function(check)
        local w = world({ fps = fps })
        w:run(1)
        w.controls.throttle = 1
        w:run(3)
        local early = w.v.y
        w:run(12)
        check(early > 700, "only %.0f units/s after 3 s", early)
        local limit = if fps == 30 then 1500 else 1650
        check(w.v.y > limit and w.v.y < 1760, "%.0f units/s after 15 s", w.v.y)
        check(near(w.x.x, 0, 20), "pulled %.0f units to the side", w.x.x)
        check(near(w:clearance(), 0, 4) and w.max_z < 8, "left the ground by %.1f", w.max_z)
    end)
end

for _, fps in { 24, 45, 60, 97, 144, 240 } do
    test(`is drawn without shaking at {fps} fps`, function(check)
        local w = world({ fps = fps, v = vec(0, 1500, 0), top_speed = 1500 })
        w.uneven = 0.2
        w.controls.throttle = 1
        w:run(1)
        local glide, last, worst, behind = {}, nil, 0, 0
        w:run(0.5, function(s) last = Physics.glide(glide, s:state(), s.dt) end)
        w:run(3, function(s)
            local now = Physics.glide(glide, s:state(), s.dt)
            worst = math.max(worst, math.abs(now.y - last.y - s.v.y * s.dt))
            behind = math.max(behind, (s.x.y - now.y) / (s.v.y * STEP))
            last = now
        end)
        check(worst < 1.5, "jumps by %.1f units", worst)
        check(behind < 1.1, "is drawn %.1f steps late", behind)
    end)
end

test("is drawn where it is, turned as it is, once it stands", function(check)
    local w = world({ fps = 144, v = vec(0, 300, 0) })
    w.controls.brake, w.controls.steer = 1, 1
    local glide, pos, turn = {}, nil, nil
    w:run(4, function(s) pos, turn = Physics.glide(glide, s:state(), s.dt) end)
    local off, by = Physics.between(w:state(), pos, turn)
    check(length(off) < 0.1 and math.abs(by.w) > 0.99999, "%.2f units off, turned to %.5f", length(off), by.w)
end)

test("moving the model to another pose puts it there", function(check)
    local q = Physics.turn(Physics.axes({ x = 0.1, y = 0.2, z = 0.3, w = math.sqrt(1 - 0.14) }))
    local p = Physics.turn(Physics.axes({ x = -0.3, y = 0.1, z = 0.2, w = math.sqrt(1 - 0.14) }))
    local from = vec(50, -20, 7)
    local off, by = Physics.between({ pos = record(vec(10, 20, 30)), rot = q }, from, p)
    local r, f, u = Physics.axes(q)
    local x, y, z = Physics.axes(by)
    local want_r, want_f = Physics.axes(p)
    check(length(vec(10, 20, 30) + r * off.x + f * off.y + u * off.z - from) < 0.01, "is in the wrong place")
    check(length(r * x.x + f * x.y + u * x.z - want_r) < 0.001 and length(r * y.x + f * y.y + u * y.z - want_f) < 0.001, "is turned the wrong way")
end)

test("holds on a 25 degree slope", function(check)
    local slope = math.tan(math.rad(25))
    local w = world({ ground = function(_, y) return y * slope end })
    w.controls.brake = 1
    w:run(2)
    local start = w.x
    w:run(3)
    check(length(w.x - start) < 6, "slid %.1f units", length(w.x - start))
end)

test("climbs a 25 degree slope", function(check)
    local slope = math.tan(math.rad(25))
    local w = world({ ground = function(_, y) return y * slope end })
    w.controls.throttle = 1
    w:run(6)
    check(w.x.y > 1000, "only got %.0f units up", w.x.y)
end)

test("brakes to a stop from speed", function(check)
    local w = world({ v = vec(0, 1500, 0) })
    w.controls.brake = 1
    local from = w.x.y
    local stopped = nil
    w:run(6, function(s) if not stopped and length(s.v) < 10 then stopped = s.time end end)
    check(stopped and stopped < 4.5, "took %s s", tostring(stopped))
    check(w.out.upright > 0.98, "tipped to %.2f", w.out.upright)
    check(w.x.y - from < 3300, "needed %.0f units", w.x.y - from)
end)

for _, speed in { 400, 900, 1600 } do
    test(`turns at {speed} units/s without rolling over`, function(check)
        local w = world({ v = vec(0, speed, 0), top_speed = speed })
        w.controls.throttle = 1
        w.controls.steer = 1
        local least, turned, before = 1, 0, 0
        w:run(5, function(s)
            local _, ahead = Physics.axes(s.q)
            local now = math.atan2(ahead.x, ahead.y)
            turned += (now - before + math.pi) % (2 * math.pi) - math.pi
            before, least = now, math.min(least, s.out.upright)
        end)
        check(least > 0.9, "leaned to %.2f", least)
        local rate = turned / 5 * speed / Physics.GRAVITY -- sideways pull, in g
        check(rate > 0.45 and rate < 1.4, "turned %.0f degrees, %.2f g", math.deg(turned), rate)
        check(w.max_z < 12, "left the ground by %.1f", w.max_z)
    end)
end

test("the handbrake swings the tail out", function(check)
    local w = world({ v = vec(0, 1000, 0) })
    w.controls.steer, w.controls.handbrake = 1, true
    w:run(1.2)
    local _, ahead = Physics.axes(w.q)
    local slide = dot(ahead, vector.normalize(w.v))
    check(slide < 0.93, "the tail stayed in line (%.2f)", slide)
    check(w.out.upright > 0.9, "leaned to %.2f", w.out.upright)
end)

for _, fps in { 30, 60, 144 } do
    test(`crosses rough ground at {fps} fps`, function(check)
        local w = world({
            fps = fps, top_speed = 1000,
            ground = function(x, y) return 16 * math.sin(y / 90) * math.cos(x / 110) + 60 * math.sin(y / 900) end,
        })
        w.controls.throttle = 1
        local least = 1
        w:run(14, function(s) least = math.min(least, s.out.upright) end)
        check(w.x.y > 6000, "only got %.0f units", w.x.y)
        check(least > 0.7, "leaned to %.2f", least)
        check(w.max_z < 130, "flew %.0f units up", w.max_z)
    end)
end

test("comes down from a jump on its wheels", function(check)
    local w = world({ ground = function(_, y) return if y > 600 and y < 1200 then (y - 600) * 0.3 else 0 end, v = vec(0, 1300, 0) })
    w.controls.throttle = 0.5
    w:run(5)
    check(w.max_z > 60, "never left the ground (%.0f)", w.max_z)
    check(w.out.upright > 0.95 and w.out.on == 4, "ended at %.2f with %d wheels down", w.out.upright, w.out.on)
end)

test("climbs a kerb", function(check)
    local w = world({ ground = function(_, y) return if y > 500 then 14 else 0 end, v = vec(0, 300, 0) })
    w.controls.throttle = 0.6
    w:run(5)
    check(w.x.y > 1200, "stuck at %.0f", w.x.y)
    check(near(w:clearance(), 0, 4), "rides %.1f off its height", w:clearance())
end)

for _, fps in { 30, 60, 144 } do
    for _, speed in { 200, 900, 1500 } do
        test(`a wall stops it at {speed} units/s and {fps} fps`, function(check)
            local w = world({ fps = fps, walls = { { vec(0, 800, 0), vec(0, -1, 0) } }, v = vec(0, speed, 0) })
            w.controls.throttle = 1
            local furthest, highest, worst = -1e9, 0, 1
            w:run(5, function(s)
                furthest, highest = math.max(furthest, s.x.y), math.max(highest, s.max_z)
                worst = math.min(worst, s.out.upright)
            end)
            check(furthest + CAR.hull_max.y < 830, "went %.0f units into it", furthest + CAR.hull_max.y - 800)
            check(highest < 90, "was thrown %.0f units up", highest)
            check(worst > 0.5, "tipped to %.2f", worst)
        end)
    end
end

test("scrapes along a wall instead of sticking", function(check)
    local w = world({ walls = { { vec(200, 0, 0), vector.normalize(vec(-1, 0, 0)) } }, v = vec(300, 900, 0) })
    w.controls.throttle = 1
    w:run(3)
    check(w.x.y > 1500, "only got %.0f units", w.x.y)
    check(w.x.x + CAR.hull_max.x < 230, "went into it")
end)

test("holds a pose, and comes back to it", function(check)
    local w = world({ drop = 100 })
    w.anchor, w.anchor_turn = Physics.rest_pose(vec(50, 60, 0), vec(0, 0, 1), vec(1, 1, 0))
    w:run(3)
    local s = w:state()
    check(length(w.anchor - vec(s.pos.x, s.pos.y, s.pos.z)) < 0.5, "ended %.1f units away", length(w.anchor - vec(s.pos.x, s.pos.y, s.pos.z)))
    check(math.abs(s.rot.x * w.anchor_turn.x + s.rot.y * w.anchor_turn.y + s.rot.z * w.anchor_turn.z + s.rot.w * w.anchor_turn.w) > 0.9999, "is turned the wrong way")
end)

test("lands on its roof without sinking or shaking", function(check)
    local w = world({ up = vec(0.05, 0, -1), drop = 160 })
    w:run(5)
    check(w.x.z > 40 and w.x.z < 130, "rests at %.0f", w.x.z)
    check(length(w.v) < 25, "still moves at %.0f units/s", length(w.v))
end)

print(string.format("%d passed, %d failed", passed, failed))
if failed > 0 then
    error("some tests failed", 0)
end

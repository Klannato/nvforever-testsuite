-- How the car moves: suspension, tyres, engine, brakes and knocks against the world.
--
-- NVForever 0.10.1 puts an invisible solid box (for V.A.T.S.) around every vehicle's
-- origin, and its built-in wheels and body climb that box into the sky. So the car's
-- origin is held LIFT units above its centre of mass, clear of the wheels; the body the
-- engine simulates is a small weight with no wheels; and everything that makes it a car
-- is worked out here and handed to the engine as one force and one torque a step.
--
-- Units: game units (70 to a metre) and seconds, forces per unit of mass. Car space is
-- x right, y forward, z up from the centre of mass.

local dot, cross, length = vector.dot, vector.cross, vector.magnitude
local vec = vector.create
local clamp = math.clamp
local ZERO, UP = vec(0, 0, 0), vec(0, 0, 1)

Physics = {
    LIFT = 80, -- the origin's height above the centre of mass
    STEP = 1 / 60, -- the engine's fixed physics step
    GRAVITY = 9.81 * 70,
    MASS = 20, -- what the engine is told; only the ratio of force to mass matters
}
local STEP, GRAVITY = Physics.STEP, Physics.GRAVITY

local SAG = 7.5 -- how far the springs settle under the car's weight
local BUMP = 12 -- travel left above that before the bump stops
local TRAVEL = SAG + BUMP
local SPRING = GRAVITY / (4 * SAG) -- each wheel carries a quarter
local DAMPER = 0.55 * 2 * math.sqrt(4 * SPRING) / 4
local ROLL_ARM = 0.6 -- below 1 leans less in corners than a real car would
local HULL_FRICTION = 0.35

-- Filled in by Physics.setup.
local wheels, hull = {}, {}
local com_height, wheelbase = 0, 0
local inertia = ZERO
local tune = { top_speed = 1500, power = 1, grip = 1 }

--- Take the model's measurements (car.luau) and the player's settings.
function Physics.setup(car, settings)
    local lo, hi = car.hull_min, car.hull_max
    tune = settings
    com_height = car.wheels[1].radius * 1.3
    wheels = {}
    for i, w in ipairs(car.wheels) do
        wheels[i] = {
            x = w.x, y = w.y, z = w.z - com_height, radius = w.radius,
            front = i <= 2, height = 0, load = 0, spin = 0, slip = 0, on = false, probes = {},
        }
    end
    wheelbase = car.wheels[1].y - car.wheels[3].y
    local size = vec(hi.x - lo.x, hi.y - lo.y, hi.z - lo.z)
    local sq = size * size / 12
    inertia = vec(sq.y + sq.z, sq.x + sq.z, sq.x + sq.y)

    -- Points on the body that knock against things, each found by a ray from inside.
    hull = {}
    local low, top = math.max(lo.z, car.wheels[1].radius * 0.9) - com_height, hi.z - com_height
    local mid = low + (top - low) * 0.35
    local function point(x, y, z, from_x, from_y)
        table.insert(hull, { at = vec(x, y, z), from = vec(from_x, from_y, math.min(z, mid + 10)) })
    end
    for _, end_y in { hi.y, lo.y } do
        for _, side in { -0.9, -0.45, 0, 0.45, 0.9 } do
            local x = side * (if side < 0 then -lo.x else hi.x)
            point(x, end_y, if math.abs(side) > 0.5 then mid else low + 8, x * 0.6, 0)
        end
        for _, side in { -0.5, 0.5 } do
            point(side * hi.x, end_y * 0.35, top, side * hi.x * 0.5, 0) -- the roof's corners
        end
    end
    for _, x in { lo.x, hi.x } do
        for _, y in { lo.y * 0.75, 0, hi.y * 0.75 } do
            point(x, y, mid, 0, y)
        end
    end
end

function Physics.com_height(): number
    return com_height
end

--- A resting pose: the origin and turn that set the car on the plane (point, normal), facing `forward`.
function Physics.rest_pose(point, normal, forward)
    local up = vector.normalize(normal)
    local ahead = vector.normalize(forward - up * dot(forward, up))
    return point + up * (com_height + Physics.LIFT), Physics.turn(cross(ahead, up), ahead, up)
end

-- --- turns, as quaternions {x, y, z, w} ----------------------------------------
--- The quaternion whose right, forward and up are these.
function Physics.turn(r, f, u)
    local trace = r.x + f.y + u.z
    local x, y, z, w
    if trace > 0 then
        local s = 2 * math.sqrt(trace + 1)
        x, y, z, w = (f.z - u.y) / s, (u.x - r.z) / s, (r.y - f.x) / s, s / 4
    elseif r.x > f.y and r.x > u.z then
        local s = 2 * math.sqrt(1 + r.x - f.y - u.z)
        x, y, z, w = s / 4, (f.x + r.y) / s, (u.x + r.z) / s, (f.z - u.y) / s
    elseif f.y > u.z then
        local s = 2 * math.sqrt(1 + f.y - r.x - u.z)
        x, y, z, w = (f.x + r.y) / s, s / 4, (u.y + f.z) / s, (u.x - r.z) / s
    else
        local s = 2 * math.sqrt(1 + u.z - r.x - f.y)
        x, y, z, w = (u.x + r.z) / s, (u.y + f.z) / s, s / 4, (r.y - f.x) / s
    end
    return { x = x, y = y, z = z, w = w }
end

--- Right, forward and up of a quaternion.
function Physics.axes(q)
    local x, y, z, w = q.x, q.y, q.z, q.w
    return vec(1 - 2 * (y * y + z * z), 2 * (x * y + z * w), 2 * (x * z - y * w)),
        vec(2 * (x * y - z * w), 1 - 2 * (x * x + z * z), 2 * (y * z + x * w)),
        vec(2 * (x * z + y * w), 2 * (y * z - x * w), 1 - 2 * (x * x + y * y))
end
local axes = Physics.axes

local function turned_by(q, w, dt)
    local hx, hy, hz = w.x * dt / 2, w.y * dt / 2, w.z * dt / 2
    local x = q.x + hx * q.w + hy * q.z - hz * q.y
    local y = q.y + hy * q.w + hz * q.x - hx * q.z
    local z = q.z + hz * q.w + hx * q.y - hy * q.x
    local s = q.w - hx * q.x - hy * q.y - hz * q.z
    local n = 1 / math.sqrt(x * x + y * y + z * z + s * s)
    return { x = x * n, y = y * n, z = z * n, w = s * n }
end

-- --- what is around the car ----------------------------------------------------
local function table_of(v)
    return { x = v.x, y = v.y, z = v.z }
end

local function is_ghost(ref): boolean
    return ref ~= nil and ref >= 0x7E900000 and ref <= 0x7E9FFFFF
end

--- Cast rays {from, to} (vectors) at the solid world. Returns {point, normal} or false for
--- each, with the engine's boxes around vehicles seen through; nil when rays cannot be cast.
function Physics.look(rays)
    local ask, index = {}, {}
    for i, ray in ipairs(rays) do
        ask[i], index[i] = { from = table_of(ray[1]), to = table_of(ray[2]) }, i
    end
    local found = table.create(#rays, false)
    for _ = 1, 4 do
        local hits = spatial.raycast_batch(ask, "static-only")
        if not hits then
            return nil
        end
        local again, again_index = {}, {}
        for k, i in ipairs(index) do
            local hit = hits[k]
            if hit then
                local p = vec(hit.point.x, hit.point.y, hit.point.z)
                local way = rays[i][2] - rays[i][1]
                if is_ghost(hit.hit_ref) then
                    local on = p + vector.normalize(way) * 0.5
                    if dot(rays[i][2] - on, way) > 0 then
                        table.insert(again, { from = table_of(on), to = table_of(rays[i][2]) })
                        table.insert(again_index, i)
                    end
                else
                    local n = vec(hit.normal.x, hit.normal.y, hit.normal.z)
                    found[i] = { p, if dot(n, way) > 0 then -n else n }
                end
            end
        end
        if #again == 0 then
            break
        end
        ask, index = again, again_index
    end
    return found
end

--- Find the ground under each wheel and the walls near the body. False when the engine
--- will not cast rays now (what was found last still holds).
local function look_around(x, v, r, f, u, ahead): boolean
    local rays = {}
    for _, w in ipairs(wheels) do
        for k = -1, 1 do -- under the tyre's front, middle and back
            local from = x + r * w.x + f * (w.y + 0.6 * k * w.radius) + u * (w.z + w.radius)
            table.insert(rays, { from, from - u * (2 * w.radius + SAG + 4) })
        end
    end
    local reach = v * ahead
    for _, h in ipairs(hull) do
        local from, at = h.from, h.at
        local a = x + r * from.x + f * from.y + u * from.z
        local b = x + r * at.x + f * at.y + u * at.z
        local way = vector.normalize(b - a)
        table.insert(rays, { a, b + way * (3 + math.max(0, dot(reach, way))) })
    end
    local hits = Physics.look(rays)
    if not hits then
        return false
    end
    local n = 0
    for _, w in ipairs(wheels) do
        for k = 1, 3 do
            n += 1
            w.probes[k] = hits[n]
        end
    end
    for _, h in ipairs(hull) do
        n += 1
        h.wall = hits[n]
    end
    return true
end

-- --- one step ------------------------------------------------------------------
local v, w -- the velocities being worked out
local R, F, U

--- What a push `j` at `arm` from the centre does to the spin.
local function spin_of(arm, j)
    local t = cross(arm, j)
    return R * (dot(t, R) / inertia.x) + F * (dot(t, F) / inertia.y) + U * (dot(t, U) / inertia.z)
end

local function push(arm, j)
    v += j
    w += spin_of(arm, j)
end

--- Work out a push for each wheel from first to last, then give them all at once: left and
--- right must count the same, or the car pulls to one side.
local function push_together(first, last, work, ...)
    local dv, dw = ZERO, ZERO
    for i = first, last do
        local arm, j = work(wheels[i], ...)
        if arm then
            dv += j
            dw += spin_of(arm, j)
        end
    end
    v += dv
    w += dw
end

--- How easily a unit push along `n` at `arm` moves that point along `n`.
local function give(arm, n): number
    return 1 + dot(cross(spin_of(arm, n), arm), n)
end

--- The spring's push on the body, and where the tyre meets the ground.
local function suspend(wheel, x, dt)
    wheel.on, wheel.load = false, 0
    local reach, touch, normal = 0, nil, nil
    for k = 1, 3 do
        local hit = wheel.probes[k]
        local lean = hit and dot(hit[2], U) or 0
        if lean > 0.35 then
            local off = 0.6 * (k - 2) * wheel.radius
            local from = x + R * wheel.x + F * (wheel.y + off)
            local ground = dot(hit[1] - from, hit[2]) / lean -- its height in the car
            local hub = ground + math.sqrt(wheel.radius ^ 2 - off ^ 2)
            local squash = hub - (wheel.z - SAG)
            if squash > reach then
                reach, touch, normal = squash, from + U * ground - x, hit[2]
            end
        end
    end
    wheel.height = clamp(reach, 0, TRAVEL) - SAG
    if not touch then
        return
    end
    local closing = dot(v + cross(w, touch), normal)
    local a = SPRING * reach - DAMPER * closing
    if reach > TRAVEL then
        a += 6 * SPRING * (reach - TRAVEL)
    end
    a = clamp(a, 0, 6 * GRAVITY)
    wheel.on, wheel.load, wheel.touch, wheel.normal = true, a * dt, touch, normal
    return touch, normal * wheel.load
end

--- The tyre's push along the ground.
local function roll(wheel, drive, dt)
    if not wheel.on then
        wheel.slip = 0
        return
    end
    local n, arm = wheel.normal, wheel.touch
    arm -= U * (dot(arm, U) * (1 - ROLL_ARM))
    local steer = if wheel.front then drive.angle else 0
    local along = F * math.cos(steer) + R * math.sin(steer)
    along = vector.normalize(along - n * dot(along, n))
    local side = cross(along, n)

    local speed = v + cross(w, arm)
    local locked = drive.handbrake and not wheel.front
    local hold = tune.grip * 1.15 * wheel.load
    local sideways, forwards = dot(speed, side), dot(speed, along)
    local j_side = -0.5 * sideways / give(arm, side)
    local stop = -0.5 * forwards / give(arm, along)
    local most = (drive.brake * 0.9 * GRAVITY / 4 + drive.drag / 4) * dt
    if locked then
        most += 0.5 * GRAVITY / 4 * dt
        hold *= 0.55
    end
    local j_along = clamp(stop, -most, most) + drive.push / 4 * dt
    local total = math.sqrt(j_side ^ 2 + j_along ^ 2)
    if total > hold then
        j_side, j_along = j_side * hold / total, j_along * hold / total
    end
    wheel.slip = if total > hold then math.abs(sideways) + (if locked then math.abs(forwards) else 0) else 0
    if not locked then
        wheel.spin = (wheel.spin + forwards / wheel.radius * dt) % (2 * math.pi)
    end
    return arm, side * j_side + along * j_along
end

--- Keep the body out of what it runs into. Returns the hardest knock, a change of speed.
local function knock(x, dt)
    local hardest, where, face = 0, nil, nil
    for _, h in ipairs(hull) do
        local wall = h.wall
        h.gap = nil
        if wall then
            local at = h.at
            local arm = R * at.x + F * at.y + U * at.z
            local n = wall[2]
            local gap = dot(x + arm - wall[1], n)
            h.gap = gap
            local speed = v + cross(w, arm)
            local closing = dot(speed, n)
            local want = if gap > 0 then -gap / dt else math.min(-gap * 6, 70)
            if gap > -45 and closing < want then
                local j = 0.8 * (want - closing) / give(arm, n)
                push(arm, n * j)
                local slide = speed - n * closing
                local sliding = length(slide)
                if sliding > 1 then
                    local t = slide / sliding
                    push(arm, t * -math.min(HULL_FRICTION * j, 0.5 * sliding / give(arm, t)))
                end
                if closing < -60 and j > hardest then
                    hardest, where, face = j, x + arm, n
                end
            end
        end
    end
    return hardest, where, face
end

--- Work out `steps` engine steps from the engine's state. Returns the force and torque that
--- make them happen, and what the driver should see and feel.
function Physics.drive(state, controls, steps)
    local q = state.rot
    R, F, U = axes(q)
    local x = vec(state.pos.x, state.pos.y, state.pos.z) - U * Physics.LIFT
    v = vec(state.linear_vel.x, state.linear_vel.y, state.linear_vel.z)
    w = vec(state.angular_vel.x, state.angular_vel.y, state.angular_vel.z)
    local v0, w0 = v, w
    local span = steps * STEP
    look_around(x, v, R, F, U, span)

    local forward = dot(v, F)
    local speed = math.abs(forward)
    -- Turn in only as far as the tyres can hold at this speed.
    local most = math.min(0.58, math.atan(1.25 * wheelbase * tune.grip * GRAVITY / math.max(speed, 1) ^ 2))
    local change = 3.2 * span
    controls.angle = clamp(controls.steer * most, (controls.angle or 0) - change, (controls.angle or 0) + change)

    local drive = { angle = controls.angle, handbrake = controls.handbrake, brake = controls.brake, push = 0, drag = 25 }
    if controls.throttle ~= 0 then
        local top = if controls.throttle > 0 then tune.top_speed else tune.top_speed * 0.3
        local pull = tune.power * 420 * math.min(1, 620 / math.max(speed, 1))
        local ease = clamp((top - forward * math.sign(controls.throttle)) / (0.12 * top), 0, 1)
        drive.push = controls.throttle * pull * ease
        drive.drag = 0
    elseif speed > 20 then
        drive.drag = 90 -- the engine holding back
    end

    local parts = math.max(1, math.min(16, steps * 2))
    local dt = span / parts
    local hardest, where, face = 0, nil, nil
    for part = 1, parts do
        if part > 1 then
            R, F, U = axes(q)
        end
        v -= UP * (GRAVITY * dt)
        push_together(1, 4, suspend, x, dt)
        push_together(1, 2, roll, drive, dt)
        push_together(3, 4, roll, drive, dt)
        for _ = 1, 2 do
            local hit, at, n = knock(x, dt)
            if hit > hardest then
                hardest, where, face = hit, at, n
            end
        end
        w *= 1 - 0.6 * dt
        x += v * dt
        q = turned_by(q, w, dt)
    end

    -- The engine moves its box once a frame; never let the body inside it reach a side.
    local most_moved = math.max(math.abs(v.x) / 42, math.abs(v.y) / 84, math.abs(v.z) / 22) * span
    if most_moved > 1 then
        v /= most_moved
    end
    local on, slip = 0, 0
    for _, wheel in ipairs(wheels) do
        on += if wheel.on then 1 else 0
        slip = math.max(slip, wheel.slip)
    end
    return {
        dv = v - v0 + UP * (GRAVITY * span), -- the engine adds gravity itself
        dw = w - w0,
        speed = forward, on = on, slip = slip, upright = U.z,
        knock = hardest, knock_at = where, knock_face = face,
    }
end

--- Hold the car at a pose (its origin and turn), however far it is pushed.
function Physics.hold(state, pos, rot, steps)
    local span = steps * STEP
    local _, _, up = axes(state.rot)
    local _, _, want_up = axes(rot)
    local away = (pos - want_up * Physics.LIFT) - (vec(state.pos.x, state.pos.y, state.pos.z) - up * Physics.LIFT)
    local v_now = vec(state.linear_vel.x, state.linear_vel.y, state.linear_vel.z)
    local w_now = vec(state.angular_vel.x, state.angular_vel.y, state.angular_vel.z)
    -- The turn still to go: rot * inverse(state.rot), as an axis times an angle.
    local a, b = rot, state.rot
    local x = -a.w * b.x + a.x * b.w - a.y * b.z + a.z * b.y
    local y = -a.w * b.y + a.x * b.z + a.y * b.w - a.z * b.x
    local z = -a.w * b.z - a.x * b.y + a.y * b.x + a.z * b.w
    local c = a.w * b.w + a.x * b.x + a.y * b.y + a.z * b.z
    local turn = vec(x, y, z) * (if c < 0 then -2 else 2)
    local rate = 0.25 / span
    local go = away * rate
    -- Unhurried when it is close enough to be seen moving. While a loading screen is up the
    -- engine lets the car fall without asking the mod, and then it has a long way back.
    if length(go) > 600 and length(away) < 400 then
        go = vector.normalize(go) * 600
    end
    return { dv = go - v_now + UP * (GRAVITY * span), dw = turn * rate - w_now }
end

--- Where to draw the car at this frame's own moment, as an origin and a turn. The engine moves
--- it in whole steps and draws it where the last one left it, so frames that fall between
--- steps would show it standing still and then jumping, further the faster it goes. `g` is a
--- table to keep between frames.
---
--- The engine does not say how far it is into the next step, but every frame narrows it down:
--- with a step it was at least a whole one, without a step it was less.
function Physics.glide(g, state, dt)
    local x, q = vec(state.pos.x, state.pos.y, state.pos.z), state.rot
    if not g.to or length(x - g.to) > 400 then -- new, or put somewhere else
        g.from, g.to, g.from_turn, g.to_turn, g.steps, g.least, g.most = x, x, q, q, 1, 0, STEP
        return x, q
    end
    g.least += dt
    g.most += dt
    local last = g.to_turn
    if x ~= g.to or q.x ~= last.x or q.y ~= last.y or q.z ~= last.z or q.w ~= last.w then
        local fewest, most = math.max(1, math.floor(g.least / STEP)), math.max(1, math.floor(g.most / STEP))
        local speed = length(vec(state.linear_vel.x, state.linear_vel.y, state.linear_vel.z))
        local steps = clamp(math.floor(length(x - g.to) / math.max(speed * STEP, 0.01) + 0.5), fewest, most)
        g.least -= steps * STEP
        g.most -= steps * STEP
        g.from, g.from_turn, g.to, g.to_turn, g.steps = g.to, last, x, q, steps
    elseif g.least >= STEP then -- at rest
        g.from, g.from_turn = g.to, last
    end
    g.least, g.most = math.max(g.least, 0), math.min(g.most, STEP)
    if g.least > g.most then
        g.least, g.most = 0, STEP
    end
    local part = (g.steps - 1 + (g.least + g.most) / 2 / STEP) / g.steps
    local a, b = g.from_turn, g.to_turn
    local far = if a.x * b.x + a.y * b.y + a.z * b.z + a.w * b.w < 0 then -part else part
    local near = 1 - part
    local tx, ty, tz, tw = a.x * near + b.x * far, a.y * near + b.y * far, a.z * near + b.z * far, a.w * near + b.w * far
    local n = 1 / math.sqrt(tx * tx + ty * ty + tz * tz + tw * tw)
    return g.from + (g.to - g.from) * part, { x = tx * n, y = ty * n, z = tz * n, w = tw * n }
end

--- What moves something from the engine's pose of the car to another: an offset and a turn, in
--- the car's own space.
function Physics.between(state, pos, turn)
    local r, f, u = axes(state.rot)
    local off = pos - vec(state.pos.x, state.pos.y, state.pos.z)
    local a, b = state.rot, turn
    return vec(dot(off, r), dot(off, f), dot(off, u)), {
        x = a.w * b.x - a.x * b.w - a.y * b.z + a.z * b.y,
        y = a.w * b.y + a.x * b.z - a.y * b.w - a.z * b.x,
        z = a.w * b.z - a.x * b.y + a.y * b.x - a.z * b.w,
        w = a.w * b.w + a.x * b.x + a.y * b.y + a.z * b.z,
    }
end

--- Hand a step's changes of speed and spin to the engine.
function Physics.apply(handle, change)
    local force = change.dv * (Physics.MASS / 70 / STEP)
    local torque = change.dw / STEP -- the engine's body has an inertia of 1 kg m2 every way
    vehicles.apply_force(handle, table_of(force), { x = 0, y = 0, z = -Physics.LIFT })
    vehicles.apply_torque(handle, table_of(torque))
end

--- What the body is touching, for the log: each point and how far it is in (below 0) or off.
function Physics.touching(): string
    local out = {}
    for i, h in ipairs(hull) do
        if h.gap and h.gap < 2 then
            table.insert(out, string.format("%d:%.0f(%.1f %.1f %.1f)", i, h.gap, h.wall[2].x, h.wall[2].y, h.wall[2].z))
        end
    end
    return table.concat(out, " ")
end

--- Each wheel's height against its resting place, and its roll, for the model.
function Physics.wheels()
    return wheels
end

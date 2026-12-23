-- The Dustrunner: a car to drive around the wasteland. No plugin and no quest needed.
--
-- car.luau      the model's measurements, written by tools/vehicle
-- physics.luau  how it moves
-- main.luau     calling it, getting in and out, the camera, sound, lights and saves
--
-- To drive another model, replace assets/ and car.luau (see docs/vehicles.md in the
-- test suite). Nothing below knows what the car looks like.

local PLAYER = 0x14
local vec, dot, length = vector.create, vector.dot, vector.magnitude
local clamp = math.clamp
local REACH = 170 -- how close to its body you must stand to use the car
local LIFT = Physics.LIFT
local MPH, KMH = 0.44704 * 70, 70 / 3.6 -- game units a second

local settings = {}
local origin_height = 0 -- the origin above the ground at rest

local car = nil -- { handle, mode, ... } while there is one
local seated = false
local player = { feet = vec(0, 0, 0), world = nil }
local demo = nil -- controls held by Dust_Drive instead of the keys
local asked_again = 0 -- until when a second press of the call key moves the car
local clock = 0

local function tell(text)
    ui.show_message(text)
end

local function table_of(v)
    return { x = v.x, y = v.y, z = v.z }
end

local function key(name, fallback)
    local text = config.get_text(name)
    return if text and text ~= "" then text else fallback
end

local function release(handle)
    if handle then
        mod_scope.release_handle(handle)
    end
    return nil
end

-- --- where the player is ---------------------------------------------------------
--- The worldspace's form, or 0 indoors.
local function current_world(): number
    if script.call("IsInInterior", PLAYER) == 1 then
        return 0
    end
    local world = script.call("GetParentWorldspace", PLAYER)
    return if type(world) == "table" then world.form else 0
end

local function player_view()
    local angle = math.rad(tonumber(script.call("GetAngle", PLAYER, { "Z" })) or 0)
    return vec(math.sin(angle), math.cos(angle), 0)
end

-- --- the car's life ----------------------------------------------------------------
local function define()
    local seat = CAR.seat or { x = -19, y = -8, z = 40 }
    local doors = math.max(-CAR.hull_min.x, CAR.hull_max.x) + 36
    local ok, problem = vehicles.define_vehicle({
        vehicle_key = "car",
        name = CAR.name,
        asset = CAR.asset,
        drive_kind = "wheeled",
        mass = Physics.MASS,
        half_extents = { x = 2, y = 2, z = 2 },
        com_offset = { x = 0, y = 0, z = -LIFT },
        wheels = {},
        seats = {
            {
                role = "driver",
                local_pos = { x = seat.x, y = seat.y, z = seat.z - origin_height },
                exit_offset = { x = -doors, y = seat.y, z = 10 - origin_height },
            },
        },
        trunk_capacity = 300,
        tuning = { linear_drag = 0, angular_drag = 0 },
    })
    if not ok then
        log.error(CAR.id .. ": the engine refused the car: " .. tostring(problem and problem.message))
    end
end

local function remember()
    if not car then
        storage.remove("car")
        return
    end
    local p, q = car.home, car.home_turn
    local numbers = { p.x, p.y, p.z, q.x, q.y, q.z, q.w, car.world, if seated then 1 else 0, if car.trunk_used then 1 else 0 }
    for i, n in ipairs(numbers) do
        numbers[i] = string.format("%.5f", n)
    end
    storage.set("car", table.concat(numbers, " "))
end

local function show_model(shown)
    local size = if shown then 1 else 0.001
    vehicles.set_part_transform(car.handle, "car", { x = 0, y = 0, z = -origin_height }, nil, { x = size, y = size, z = size })
    car.shown, car.drawn = shown, nil
end

--- Draw the model at a pose (an origin and a turn) that is not quite the engine's.
local function draw_at(state, pose)
    local off, turn = Physics.between(state, pose.pos, pose.turn)
    local _, _, up = Physics.axes(turn)
    vehicles.set_part_transform(car.handle, "car", table_of(off - up * origin_height), turn)
end

local function put(pos, turn, world): boolean
    local handle, problem = vehicles.spawn_vehicle("car", table_of(pos), turn)
    if not handle then
        log.error(CAR.id .. ": the engine would not make the car: " .. tostring(problem and problem.message))
        return false
    end
    car = {
        handle = handle, mode = "loose", world = world, home = pos, home_turn = turn, still = 0, upset = 0,
        carry = 0, last = nil, waited = 0, dust = {}, controls = { throttle = 0, steer = 0, brake = 1, handbrake = true },
        travelled = 0, clearance = 0, highest = 0, top = 0, knocks = 0, glide = {}, astray = 0,
    }
    show_model(true)
    remember()
    log.info(string.format("%s: parked at %.0f %.0f %.0f", CAR.id, pos.x, pos.y, pos.z))
    return true
end

local function drop_effects()
    if car then
        for i, emitter in car.dust do
            car.dust[i] = release(emitter)
        end
        car.lamp = release(car.lamp)
    end
end

local function remove()
    drop_effects()
    release(car.handle)
    car = nil
end

--- The ground under a car standing at `centre`, side on to `out`: middle, up and ahead, or
--- nil where it is too steep, too rough, out of reach or something stands in the way.
local function try_spot(feet, out, away)
    local half_x, half_y = CAR.hull_max.x + 10, math.max(CAR.hull_max.y, -CAR.hull_min.y) + 10
    local right, ahead = out, vec(-out.y, out.x, 0) -- the driver's door is on this side
    local centre = feet + out * away
    local rays = { { feet + vec(0, 0, 100), centre + vec(0, 0, 100) } }
    for _, k in { { 0, 0 }, { -1, 1 }, { 1, 1 }, { -1, -1 }, { 1, -1 } } do
        local at = centre + right * (k[1] * half_x) + ahead * (k[2] * half_y)
        table.insert(rays, { at + vec(0, 0, 230), at - vec(0, 0, 330) })
    end
    local hits = Physics.look(rays)
    if not hits or hits[1] then
        return nil
    end
    local ground = {}
    for i = 2, 6 do
        if not hits[i] then
            return nil
        end
        ground[i - 1] = hits[i][1]
    end
    local across = (ground[3] - ground[2]) + (ground[5] - ground[4])
    local along = (ground[2] - ground[4]) + (ground[3] - ground[5])
    local up = vector.normalize(vector.cross(across, along))
    local middle = (ground[2] + ground[3] + ground[4] + ground[5]) / 4
    local bump = ground[1].z - middle.z
    local twist = math.abs(ground[2].z + ground[5].z - ground[3].z - ground[4].z)
    if up.z < 0.85 or math.abs(bump) > 25 or twist > 50 or math.abs(middle.z - feet.z) > 130 then
        return nil
    end

    -- Nothing may stand in the space the body will fill. The lines are close enough
    -- together to find a fence post.
    local lines = {}
    local function line(at, way)
        table.insert(lines, { middle + at - way, middle + at + way })
    end
    for i = -6, 6 do
        line(right * (i / 6 * half_x) + up * 45, ahead * half_y)
    end
    for i = -12, 12 do
        line(ahead * (i / 12 * half_y) + up * 45, right * half_x)
    end
    for i = -2, 2 do
        line(right * (i / 2 * half_x) + up * 100, ahead * half_y)
    end
    for _, blocked in Physics.look(lines) or {} do
        if blocked then
            return nil
        end
    end
    return middle + up * math.max(0, bump), up, ahead
end

local AWAY, AROUND = { 230, 330, 430 }, { 0, 25, -25, 50, -50, 80, -80, 115, -115, 150, -150, 180 }
local search = nil -- { feet, view, world, tried } while looking for a place to park

--- Try a few places a frame: a script may only do so much at once.
local function look_for_spot()
    for _ = 1, 3 do
        local n = search.tried
        if n >= #AWAY * #AROUND then
            search = nil
            tell("No room for the " .. CAR.name .. " here. Try somewhere flatter and more open.")
            return
        end
        search.tried = n + 1
        local turn = math.rad(AROUND[n % #AROUND + 1])
        local c, s, view = math.cos(turn), math.sin(turn), search.view
        local out = vec(view.x * c + view.y * s, view.y * c - view.x * s, 0)
        local ground, up, ahead = try_spot(search.feet, out, AWAY[n // #AROUND + 1])
        if ground then
            local pos, rot = Physics.rest_pose(ground, up, ahead)
            if car then
                remove()
            end
            put(pos, rot, search.world)
            search = nil
            return
        end
    end
end

local COMPASS = { "north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest" }

local function call_car(): boolean
    if seated or search then
        return false
    end
    local world = current_world()
    if world == 0 then
        tell("There is no room for the " .. CAR.name .. " in here.")
        return false
    end
    if car and clock > asked_again then
        asked_again = clock + 8
        local emptied = if car.trunk_used then " What is in its trunk will be lost." else ""
        if car.world == world then
            local way = car.home - player.feet
            local point = COMPASS[math.floor(math.deg(math.atan2(way.x, way.y)) / 45 + 0.5) % 8 + 1]
            local metres = math.floor(length(vec(way.x, way.y, 0)) / 70 + 0.5)
            tell(string.format("The %s is %d m to the %s. Press again to bring it here.%s", CAR.name, metres, point, emptied))
        else
            tell(string.format("The %s is parked in another part of the world. Press again to bring it here.%s", CAR.name, emptied))
        end
        return false
    end
    asked_again = 0
    search = { feet = player.feet, view = player_view(), world = world, tried = 0 }
    return true
end

-- --- getting in and out --------------------------------------------------------------
local hud = {}

local function hud_text(name, text, spec)
    local shown = hud[name]
    if text == nil then
        if shown then
            release(shown.handle)
            hud[name] = nil
        end
    elseif not shown or shown.text ~= text then
        spec.text, spec.shadow, spec.z_order = text, true, 12
        if shown then
            hud_overlay.update_text(shown.handle, spec)
            shown.text = text
        else
            hud[name] = { handle = hud_overlay.draw_text(spec), text = text }
        end
    end
end

--- Where to start a line of text to centre it (0.10.1 draws every `align` from the left).
local function middle(text): number
    return 0.5 - 0.0033 * #(text or "")
end

local AMBER = { r = 1, g = 0.76, b = 0.3, a = 1 }

local function near(): boolean
    if not car or not car.shown or car.astray > 0 or seated then
        return false
    end
    local right, ahead, up = Physics.axes(car.home_turn)
    local from = player.feet - (car.home - up * origin_height)
    local x, y, z = dot(from, right), dot(from, ahead), dot(from, up)
    local lo, hi = CAR.hull_min, CAR.hull_max
    return length(vec(x - clamp(x, lo.x, hi.x), y - clamp(y, lo.y, hi.y), 0)) < REACH and math.abs(z) < 150
end

local engine_sound = nil
local view = { yaw = 0, pitch = 0, turned = 0, distance = 0, room = 1 }

local function set_seated(now)
    seated = now
    car.controls.throttle, car.controls.steer = 0, 0
    if now then
        car.mode, car.still, car.spot = "loose", 0, nil
        car.hint_until = clock + 10
        local _, ahead = Physics.axes(car.home_turn)
        view.yaw, view.pitch, view.turned, view.room = math.atan2(ahead.x, ahead.y), 0, 0, 1
        engine_sound = audio.attach_sound_to_ref({ asset = "assets/audio/engine.wav" }, PLAYER, 0.4, 0.7, 200, 3000, true)
    else
        demo = nil
        car.controls.brake, car.controls.handbrake = 1, true
        camera.clear_layer("drive")
        if engine_sound then
            audio.stop_sound_fade(engine_sound, 350)
            engine_sound = nil
        end
        for _, name in { "speed", "hint" } do
            hud_text(name, nil)
        end
    end
    remember()
end

local function enter(from_anywhere): boolean
    if seated or not car or not car.shown or car.astray > 0 or not (from_anywhere or near()) then
        return false
    end
    if not vehicles.mount_actor(car.handle, 0, PLAYER) then
        return false
    end
    set_seated(true)
    log.info(CAR.id .. ": got in")
    return true
end

local function leave(): boolean
    if not car or not seated then
        return false
    end
    if car.speed and math.abs(car.speed) > 350 then
        tell("Slow down first.")
        return false
    end
    vehicles.dismount_actor(car.handle, PLAYER)
    set_seated(false)
    log.info(CAR.id .. ": got out")
    return true
end

local function open_trunk(): boolean
    if not car or not (seated or near()) or math.abs(car.speed or 0) > 60 then
        return false
    end
    car.trunk_used = true
    remember()
    return vehicles.open_vehicle_trunk(car.handle) == true
end

-- --- every frame ----------------------------------------------------------------------
local function read_controls(state)
    local c = car.controls
    if demo then
        demo.left -= state.dt
        c.throttle, c.steer, c.brake, c.handbrake = math.max(demo.throttle, 0), demo.steer, 0, demo.handbrake
        if demo.throttle < 0 then
            c.throttle, c.brake = demo.throttle, 0
        end
        if demo.left <= 0 then
            demo = nil
            c.throttle, c.steer, c.brake, c.handbrake = 0, 0, 1, false
        end
        return
    end
    local go = input.axis("move-y") or 0
    c.steer = clamp(input.axis("move-x") or 0, -1, 1)
    c.handbrake = input.is_pressed(CAR.id .. ".handbrake") or false
    c.throttle, c.brake = 0, 0
    local speed = car.speed or 0
    if go > 0.05 then
        if speed < -40 then c.brake = go else c.throttle = go end
    elseif go < -0.05 then
        if speed > 40 then c.brake = -go else c.throttle = go end
    elseif math.abs(speed) < 25 then
        c.brake = 1 -- stand still when nothing is pressed
    end
end

local stalled = 0 -- how many frames in a row went by with the game's clock standing still
local deaf = false -- not asking for movement-tick, during a loading screen

--- Set the car down where it last stood well.
local function rescue(why)
    log.info(CAR.id .. ": " .. why .. "; back to where it last stood")
    car.mode, car.anchor, car.anchor_turn, car.upset = "fly", car.good or car.home, car.good_turn or car.home_turn, 0
end

--- Make the car anew where it should be. It loses what is in its trunk.
local function replace()
    local pos, turn, world, board, lights = car.anchor, car.anchor_turn, car.world, seated, car.lights
    log.info(CAR.id .. ": stuck below the ground; put back")
    if car.trunk_used then
        tell("The " .. CAR.name .. " got stuck and had to be replaced. What was in its trunk is lost.")
    end
    if seated then
        vehicles.dismount_actor(car.handle, PLAYER)
        set_seated(false)
    end
    remove()
    if put(pos, turn, world) then
        car.board, car.lights = board, lights
    end
end

local function drive_step(state, steps)
    local pos = vec(state.pos.x, state.pos.y, state.pos.z)
    local span = steps * Physics.STEP
    if car.mode == "loose" then
        local out = Physics.drive(state, car.controls, steps)
        Physics.apply(car.handle, out)
        car.speed, car.on, car.slip, car.upright = out.speed, out.on, out.slip, out.upright
        car.top = math.max(car.top, math.abs(out.speed))
        if out.knock > 170 then
            car.knocks += 1
            car.shake = math.min(1, out.knock / 700)
            vfx.burst_particles({
                anchor = { world = table_of(out.knock_at) }, burst_count = 14, lifetime = 0.5, size_start = 4, size_end = 1,
                velocity = table_of(out.knock_face * 130 + vec(0, 0, 70)), spread_angle = 0.8, gravity = -380,
                color_start = { r = 1, g = 0.8, b = 0.4 }, color_end = { r = 0.9, g = 0.3, b = 0.1 },
                alpha = 0.9, additive = true, emit_radius = 5,
            })
        end
        -- Still means not having left a small spot for a while: speeds are jumpy at low frame rates.
        if not car.spot or length(pos - car.spot) > 4 then
            car.spot, car.still = pos, 0
        end
        car.still += span
        if out.on >= 3 and out.upright > 0.6 then
            car.good, car.good_turn, car.upset = pos, state.rot, 0
            if car.still > 0.8 and not seated then
                car.mode, car.anchor, car.anchor_turn = "parked", pos, state.rot
                car.home, car.home_turn = pos, state.rot
                remember()
            end
        else
            car.upset += span
            if car.upset > 2.5 and car.still > 1 then
                -- On its side or roof: lift it, turn it over and let it down.
                local _, ahead = Physics.axes(state.rot)
                if math.abs(ahead.z) > 0.9 then
                    ahead = vec(1, 0, 0)
                end
                car.mode, car.upset = "righting", 0
                car.anchor, car.anchor_turn = Physics.rest_pose(car.centre - vec(0, 0, 10), vec(0, 0, 1), ahead)
                log.info(CAR.id .. ": righting itself")
            elseif car.upset > 9 then
                rescue("in the air for too long")
            end
        end
    else
        Physics.apply(car.handle, Physics.hold(state, car.anchor, car.anchor_turn, steps))
        car.speed, car.on, car.slip, car.upright = 0, 4, 0, 1
        local off = length(car.anchor - pos)
        -- It drops during a loading screen, and the ground that comes back above it is solid
        -- from below. With things in the trunk and nobody on board, leave that to the player.
        car.astray = if off > 150 and not car.away then car.astray + span else 0
        if car.astray > 1.5 and (seated or not car.trunk_used) then
            replace()
            return
        end
        if car.mode ~= "parked" then
            car.upset += span
            if (off < 4 and car.upset > 0.7) or car.upset > 6 then
                car.mode, car.upset = "loose", 0
            end
        end
    end
end

--- The car stays in its own world: elsewhere it waits, unseen, high above its place.
local function mind_worlds()
    if clock < (car.world_check or 0) then
        return
    end
    car.world_check = clock + 0.5
    local world = current_world()
    if world ~= player.world then
        player.world = world
        log.debug(CAR.id .. ": the player is in world " .. tostring(world))
    end
    local away = world ~= car.world
    if away and not car.away then
        if seated then
            vehicles.dismount_actor(car.handle, PLAYER)
            set_seated(false)
        end
        car.away = true
        car.mode, car.anchor, car.anchor_turn = "parked", car.home + vec(0, 0, 3000), car.home_turn
        drop_effects()
        show_model(false)
    elseif car.away and not away then
        car.anchor = car.home
        car.away = false
    end
end

local function tick(dt)
    clock += dt
    local loaded = stalled > 5
    stalled = 0
    if deaf then
        deaf = false
        events_v02.subscribe("movement-tick")
    end
    if search then
        look_for_spot()
    end
    if not car then
        return
    end
    local state = vehicles.get_vehicle_state(car.handle)
    if not state then
        car.waited += 1
        if car.waited > 120 then
            log.warn(CAR.id .. ": the engine no longer has the car")
            if seated then
                set_seated(false)
            end
            drop_effects()
            car = nil
        end
        return
    end
    car.waited, state.dt = 0, dt
    mind_worlds()
    -- The engine lets things fall while a loading screen is up, and does not ask the mod.
    if loaded and car.mode == "loose" and not car.away and car.last and length(vec(state.pos.x - car.last.x, state.pos.y - car.last.y, state.pos.z - car.last.z)) > 100 then
        rescue("the car fell during a loading screen")
    end
    if not car.shown and not car.away then
        if length(car.anchor - vec(state.pos.x, state.pos.y, state.pos.z)) < 4 then
            show_model(true)
        end
    end

    -- The engine moves things in whole steps of 1/60 s, so some frames have none and slow
    -- ones have several. Push once for each batch of steps.
    car.carry += dt
    local last, now = car.last, state.pos
    local moved = not last or last.x ~= now.x or last.y ~= now.y or last.z ~= now.z
    if moved or car.carry >= Physics.STEP then
        local steps = clamp(math.floor(car.carry / Physics.STEP + 0.5), 1, 8)
        car.carry = clamp(car.carry - steps * Physics.STEP, -Physics.STEP, Physics.STEP)
        if last then
            car.travelled += length(vec(now.x - last.x, now.y - last.y, 0))
        end
        car.last = now
        local _, _, up = Physics.axes(state.rot)
        car.centre = vec(now.x, now.y, now.z) - up * LIFT
        if seated then
            read_controls(state)
            car.home, car.home_turn = vec(now.x, now.y, now.z), state.rot
        elseif car.mode == "loose" then
            car.home, car.home_turn = vec(now.x, now.y, now.z), state.rot
        end
        local this = car
        drive_step(state, steps)
        if car ~= this then
            return
        end
    end

    -- How high it is over the ground, and how much room the camera has.
    local back = view.back
    local rays = { { car.centre, car.centre - vec(0, 0, 4000) } }
    if seated and back then
        rays[2] = { view.target, view.target + back }
    end
    local hits = Physics.look(rays)
    if hits then
        if hits[1] then
            car.clearance = car.centre.z - hits[1][1].z - Physics.com_height()
            car.highest = math.max(car.highest, car.clearance)
        end
        if rays[2] then
            local free = if hits[2] then clamp(length(hits[2][1] - view.target) / length(back) - 0.08, 0.5, 1) else 1
            view.room = if free < view.room then free else math.min(free, view.room + dt * 0.8)
        end
    end
end

-- --- what the player sees and hears, just after the engine has moved the car ------------
local function spin(axis, angle)
    local s = math.sin(angle / 2)
    return { x = axis.x * s, y = axis.y * s, z = axis.z * s, w = math.cos(angle / 2) }
end

local function times(a, b)
    return {
        x = a.w * b.x + a.x * b.w + a.y * b.z - a.z * b.y,
        y = a.w * b.y - a.x * b.z + a.y * b.w + a.z * b.x,
        z = a.w * b.z + a.x * b.y - a.y * b.x + a.z * b.w,
        w = a.w * b.w - a.x * b.x - a.y * b.y - a.z * b.z,
    }
end

local AXLE, DOWN = vec(1, 0, 0), vec(0, 0, 1)

local function pose_parts()
    local angle = car.controls.angle or 0
    for i, wheel in ipairs(Physics.wheels()) do
        local turn = spin(AXLE, -wheel.spin)
        if wheel.front then
            turn = times(spin(DOWN, -angle), turn)
        end
        vehicles.set_part_transform(car.handle, CAR.wheels[i].name, { x = 0, y = 0, z = wheel.height }, turn)
    end
    if CAR.steering_axis then
        vehicles.set_part_transform(car.handle, "steering_wheel", nil, spin(CAR.steering_axis, -angle * 3))
    end
end

local function follow(centre, ahead, dt)
    local heading = math.atan2(ahead.x, ahead.y)
    local look_x, look_y = input.axis("look-x") or 0, input.axis("look-y") or 0
    if math.abs(look_x) + math.abs(look_y) > 0.5 then
        view.turned = clock + 2.5
    end
    view.yaw += look_x * 0.004
    view.pitch = clamp(view.pitch + look_y * 0.003, -0.35, 0.9)
    if clock > view.turned then
        local off = (heading - view.yaw + math.pi) % (2 * math.pi) - math.pi
        local pull = 1 - math.exp(-dt * clamp(math.abs(car.speed or 0) / 220, 0.6, 3.2))
        view.yaw += off * pull
        view.pitch -= view.pitch * pull
    end
    local pitch = 0.3 + view.pitch
    local flat = math.cos(pitch) * settings.camera
    view.target = centre + vec(0, 0, 55)
    view.back = vec(-math.sin(view.yaw) * flat, -math.cos(view.yaw) * flat, math.sin(pitch) * settings.camera)
    car.shake = (car.shake or 0) * math.exp(-dt * 6)
    camera.set_layer_with_body(
        { name = "drive", priority = 50, weight = 1, mode = "override" },
        {
            override_pos = table_of(view.target + view.back * view.room),
            look_at = table_of(view.target + vec(math.sin(view.yaw), math.cos(view.yaw), 0) * 70),
            fov_offset = 9 * clamp(math.abs(car.speed or 0) / settings.top_speed, 0, 1),
            trauma_shake = if car.shake > 0.03 then car.shake else nil,
        },
        "hide-all"
    )
end

local function raise_dust(centre, right, ahead, up)
    local speed = math.abs(car.speed or 0)
    local rate = if (car.on or 0) >= 2 and car.mode == "loose" then clamp((speed - 180) / 22, 0, 45) + clamp((car.slip or 0) / 9, 0, 45) else 0
    for i = 1, 2 do
        if rate > 0 or (car.dusty or 0) > 0 then
            local wheel = CAR.wheels[i + 2]
            local at = centre + right * wheel.x + ahead * (wheel.y - 15) + up * (6 - Physics.com_height())
            local spec = {
                anchor = { world = table_of(at) }, rate = rate, lifetime = 1, size_start = 16, size_end = 75,
                velocity = table_of(ahead * (0.5 * (car.speed or 0)) + vec(0, 0, 34)), spread_angle = 0.12, gravity = -8,
                color_start = { r = 0.66, g = 0.54, b = 0.38 }, color_end = { r = 0.58, g = 0.48, b = 0.35 },
                alpha = 0.4, additive = false, emit_radius = 14,
            }
            if car.dust[i] then
                vfx.update_particle_emitter(car.dust[i], spec)
            else
                car.dust[i] = vfx.spawn_particle_emitter(spec)
            end
        end
    end
    car.dusty = rate
end

local function shine(centre, ahead, up)
    if not car.lights then
        car.lamp = release(car.lamp)
        return
    end
    local spec = {
        kind = "spot", anchor = { world = table_of(centre + ahead * (CAR.hull_max.y + 6) + up * 26) },
        direction = table_of(ahead - up * 0.1), color = { r = 1, g = 0.93, b = 0.78 }, intensity = 4500, radius = 4000,
        inner_angle = 0.2, outer_angle = 0.6, casts_shadows = false,
    }
    if car.lamp then
        vfx.update_light(car.lamp, spec)
    else
        car.lamp = vfx.spawn_dynamic_light(spec)
    end
end

local function dashboard()
    local unit, per = "mph", MPH
    if settings.metric then
        unit, per = "km/h", KMH
    end
    local speed = math.floor(math.abs(car.speed or 0) / per + 0.5)
    hud_text("speed", string.format("%3d %s", speed, unit), { x = 0.86, y = 0.76, font_size = 34, color = AMBER })
    local hint = nil
    if clock < (car.hint_until or 0) then
        hint = string.format("[%s] Get out   [%s] Handbrake   [%s] Trunk   [%s] Lights", settings.keys.drive, settings.keys.handbrake, settings.keys.trunk, settings.keys.lights)
    end
    hud_text("hint", hint, { x = middle(hint), y = 0.8, font_size = 18, color = AMBER })
end

local HELD = { "Attack", "Block", "Jump", "CrouchSneak", "Vats", "Activate", "ReadyItem", "Grab", "Sprint", "Rest", "TogglePov" }

local function show(dt)
    local prompt = if near() and car.mode ~= "fly" then string.format("[%s] Drive   [%s] Trunk", settings.keys.drive, settings.keys.trunk) else nil
    hud_text("prompt", prompt, { x = middle(prompt), y = 0.72, font_size = 18, color = AMBER })
    if not car or not car.shown then
        return
    end
    local state = vehicles.get_vehicle_state(car.handle)
    if not state then
        return
    end
    -- The engine has placed this frame's camera already, from what it was told a frame ago. So
    -- the car is drawn where it was then too, or it would shake in the picture at speed.
    local pos, turn = Physics.glide(car.glide, state, dt)
    local now = { pos = pos, turn = turn }
    local drawn = car.drawn or now
    car.drawn = now
    draw_at(state, drawn)
    local right, ahead, up = Physics.axes(drawn.turn)
    local centre = drawn.pos - up * LIFT
    if car.mode ~= "parked" then
        pose_parts()
    end
    raise_dust(centre, right, ahead, up)
    shine(centre, ahead, up)
    if seated then
        for _, name in HELD do
            input.consume_control(name)
        end
        local _, next_ahead, next_up = Physics.axes(turn)
        follow(pos - next_up * LIFT, next_ahead, dt)
        dashboard()
        if engine_sound then
            local revs = clamp(math.abs(car.speed or 0) / settings.top_speed, 0, 1)
            local gear = (revs * 4) % 1 -- the note climbs and drops as if changing up
            local throttle = math.abs(car.controls.throttle)
            local pitch = 0.62 + 0.55 * revs + (if revs > 0.02 then 0.45 * gear else 0) + 0.12 * throttle
            car.note = (car.note or pitch) + (pitch - (car.note or pitch)) * (1 - math.exp(-dt * 9))
            audio.update_sound(engine_sound, 0.32 + 0.28 * throttle, car.note)
        end
    end
end

-- --- the engine's calls -----------------------------------------------------------------
--- After a load, the car is where the save left it (the engine puts it there itself).
local function load_car()
    drop_effects()
    car, demo, search = nil, nil, nil
    if seated then
        seated = false
        camera.clear_layer("drive")
        engine_sound = nil
    end
    for name in hud do
        hud_text(name, nil)
    end
    define()
    local saved = storage.get("car")
    if not saved then
        return
    end
    local n = {}
    for word in string.gmatch(saved, "%S+") do
        table.insert(n, tonumber(word))
    end
    if #n < 10 then
        return
    end
    if put(vec(n[1], n[2], n[3]), { x = n[4], y = n[5], z = n[6], w = n[7] }, n[8]) then
        car.trunk_used = n[10] == 1
        car.board = n[9] == 1
    end
end

local functions = {}

local function register(name, params, call)
    local list = {}
    for i, param in params do
        list[i] = { name = param, kind = "number", optional = true }
    end
    functions[script.register_function(CAR.prefix .. name, list, "int")] = call
end

function on_init()
    settings = {
        top_speed = (config.get_float("top_speed") or 55) * MPH,
        power = config.get_float("power") or 1,
        grip = config.get_float("grip") or 1,
        camera = config.get_float("camera_distance") or 330,
        metric = config.get_bool("metric") or false,
        keys = {
            call = key("key_call", "B"), drive = key("key_drive", "E"), trunk = key("key_trunk", "G"),
            lights = key("key_lights", "L"), handbrake = key("key_handbrake", "Space"),
        },
    }
    Physics.setup(CAR, settings)
    origin_height = Physics.com_height() + LIFT
    define()
    events.subscribe("tick")
    events.subscribe("game-loaded")
    events_v02.subscribe("movement-tick")
    events_v02.subscribe("input-action")
    for name, bind in settings.keys do
        input.register_action(CAR.id .. "." .. name, bind)
    end
    register("Spawn", {}, call_car)
    register("Enter", {}, function() -- from any distance, for tests
        return enter(true)
    end)
    register("Exit", {}, leave)
    register("Trunk", {}, open_trunk)
    register("Lights", {}, function()
        car.lights = not car.lights
        return true
    end)
    -- Dust_Drive throttle steer seconds [handbrake]: drive without the keys, for tests.
    register("Drive", { "throttle", "steer", "seconds", "handbrake" }, function(throttle, steer, seconds, handbrake)
        if not seated then
            return false
        end
        demo = {
            throttle = clamp(throttle or 1, -1, 1), steer = clamp(steer or 0, -1, 1),
            left = seconds or 5, handbrake = (handbrake or 0) ~= 0,
        }
        return true
    end)
    -- Dust_Status: one line in the log about the time since the last one, for tests.
    register("Status", {}, function()
        if not car then
            log.info(CAR.id .. ": status none")
            return false
        end
        local p = car.last or { x = 0, y = 0, z = 0 }
        log.info(string.format(
            "%s: status %s seated=%d travelled=%dm speed=%dkmh top=%dkmh wheels=%d upright=%.2f clearance=%.0f highest=%.0f knocks=%d at=%.0f,%.0f,%.0f", CAR.id,
            car.mode, if seated then 1 else 0, math.floor(car.travelled / 70), math.floor((car.speed or 0) / KMH + 0.5),
            math.floor(car.top / KMH + 0.5), car.on or 0, car.upright or 0, car.clearance, car.highest, car.knocks, p.x, p.y, p.z
        ))
        log.info(CAR.id .. ": touching " .. Physics.touching())
        car.travelled, car.top, car.highest, car.knocks = 0, 0, 0, 0
        return true
    end)
    log.info(CAR.id .. ": ready")
end

function on_call(id, args, _context)
    local call = functions[id]
    return if call and call(table.unpack(args)) then 1 else 0
end

local ticked = false -- whether the game's clock has moved since the last movement-tick

function on_event(kind, data)
    if kind == "tick" then
        ticked = true
        tick(data.dt)
    elseif kind == "game-loaded" then
        load_car()
    end
end

-- Every mod hears of every mod's keys, by name alone, so the names carry the mod's id.
local ON_KEY = {
    [CAR.id .. ".call"] = call_car,
    [CAR.id .. ".drive"] = function()
        return if seated then leave() else enter(false)
    end,
    [CAR.id .. ".trunk"] = open_trunk,
    [CAR.id .. ".lights"] = function()
        if seated then
            car.lights = not car.lights
        end
    end,
}

function on_event_v02(kind, data)
    if kind == "movement-tick" then
        -- These keep coming on a loading screen, where the clock stands still and 0.10.1
        -- does not refill a script's budget. Just hearing some 400 of them uses it up and stops
        -- the mod, so it stops listening until the clock moves again.
        if data.actor ~= PLAYER then
            return
        elseif not ticked then
            stalled += 1
            if stalled > 30 and not deaf then
                deaf = true
                events_v02.unsubscribe("movement-tick")
            end
            return
        end
        ticked = false
        player.feet = vec(data.feet.x, data.feet.y, data.feet.z)
        if car and car.board and car.last then
            car.board = nil
            enter(true)
        end
        show(data.dt)
    elseif kind == "input-action" and data.pressed then
        local press = ON_KEY[data.name]
        if press then
            press()
        end
    end
end

-- Written by tools/vehicle: the measurements of the model in assets/. Game units
-- (70 to a metre), x right, y forward, z up from the ground. Build the model again
-- instead of editing this file.
CAR = {
    id = "dustrunner", -- as in codemod.toml, like the prefix
    prefix = "Dust_",
    name = "Dustrunner",
    asset = "assets/dustrunner.glb",
    wheels = {
        { name = "wheel_fl", x = -58.00, y = 86.00, z = 27.00, radius = 27.00 },
        { name = "wheel_fr", x = 58.00, y = 86.00, z = 27.00, radius = 27.00 },
        { name = "wheel_rl", x = -58.00, y = -86.00, z = 27.00, radius = 27.00 },
        { name = "wheel_rr", x = 58.00, y = -86.00, z = 27.00, radius = 27.00 },
    },
    hull_min = { x = -70.00, y = -127.53, z = 18.00 },
    hull_max = { x = 70.00, y = 131.30, z = 129.00 },
    steering_axis = { x = 0.0000, y = -0.8211, z = 0.5708 },
}

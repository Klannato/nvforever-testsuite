"""The places made for testing: what the builder writes, and how a run gets them."""
import copy
import os
import struct
import unittest

from common import SuiteTest

from nvts import cells
from nvts.config import Config


def records(data, at=0, end=None):
    """(type, form, fields) of every record."""
    end = len(data) if end is None else end
    while at < end:
        tag, size = data[at:at + 4], struct.unpack_from("<I", data, at + 4)[0]
        if tag == b"GRUP":
            yield from records(data, at + 24, at + size)
            at += size
            continue
        form, fields, i, stop = struct.unpack_from("<I", data, at + 12)[0], [], at + 24, at + 24 + size
        while i < stop:
            n = struct.unpack_from("<H", data, i + 4)[0]
            fields.append((data[i:i + 4].decode(), data[i + 6:i + 6 + n]))
            i += 6 + n
        assert i == stop
        yield tag.decode(), form, fields
        at = stop
    assert at == end


class LayoutTests(SuiteTest):
    def setUp(self):
        super().setUp()
        self.layout = cells.load_layout()

    def test_the_same_layout_gives_the_same_plugin(self):
        self.assertEqual(cells.build(self.layout), cells.build(copy.deepcopy(self.layout)))

    def test_it_needs_only_the_base_game_and_form_ids_are_its_own(self):
        found = list(records(cells.build(self.layout)))
        self.assertEqual([v for k, v in found[0][2] if k == "MAST"], [b"FalloutNV.esm\0"])
        forms = [form for _tag, form, _fields in found[1:]]
        self.assertEqual(len(forms), len(set(forms)))
        self.assertTrue(all(form >> 24 == 1 for form in forms))

    def test_every_door_leads_to_a_door_that_leads_back(self):
        ways = {}
        for tag, form, fields in records(cells.build(self.layout)):
            link = dict(fields).get("XTEL") if tag == "REFR" else None
            if link:
                ways[form] = struct.unpack_from("<I", link)[0]
        self.assertEqual(len(ways), 2 * len(self.layout["links"]))
        self.assertTrue(all(ways[ways[form]] == form for form in ways))

    def test_neighbouring_ground_meets_without_a_gap(self):
        t = self.layout["track"]
        builder = cells.Builder(self.layout)
        ground = builder.heights(t)

        def corners(cx, cy):
            data = builder.land(ground, cx, cy, cells.SAND)
            i = data.index(b"VHGT") + 6
            row = struct.unpack_from("<f", data, i)[0]
            out = []
            for j in range(33):
                steps = struct.unpack_from("<33b", data, i + 4 + 33 * j)
                row += steps[0]
                line = [row]
                for step in steps[1:]:
                    line.append(line[-1] + step)
                out.append([h * 8 for h in line])
            return out

        west, east, north = corners(1, 2), corners(2, 2), corners(1, 3)
        self.assertEqual([r[-1] for r in west], [r[0] for r in east])
        self.assertEqual(west[-1], north[0])
        self.assertEqual(west[5][7], ground[64 + 5][32 + 7])

    def test_mistakes_are_named(self):
        for change, message in (
            (lambda l: l["links"].pop(0), "leads nowhere"),
            (lambda l: l["links"].append(["NVTSHub.main.none", "NVTSHub.main.no"]), "do not exist"),
            (lambda l: l["rooms"]["NVTSLootRange"]["boxes"]["main"]["bodies"][0].update(at=[90, 1]), "outside the room"),
            (lambda l: l["rooms"]["NVTSLootRange"]["boxes"]["main"]["bodies"][0].update(items={"gold": 1}), "unknown item"),
            (lambda l: l["rooms"]["NVTSLootRange"]["boxes"]["main"]["bodies"][0].update(items={"token": "Token: 3 m"}), "used twice"),
            (lambda l: l["track"]["bank"].update(x=100), "grid of 128"),
            (lambda l: l["track"]["bank"].update(x=128 * 380), "past the edge"),
            (lambda l: l["track"].pop("strip"), "lacks 'strip'"),
            (lambda l: l["track"].update(rim=1024), "wrong kind"),
        ):
            layout = copy.deepcopy(self.layout)
            change(layout)
            with self.assertRaisesRegex(cells.LayoutError, message):
                cells.build(layout)

    def test_names(self):
        self.assertEqual(cells.find("loot-range", self.layout), "NVTSLootRange")
        self.assertEqual(cells.find("NVTSTrack", self.layout), "NVTSTrack")
        with self.assertRaisesRegex(cells.LayoutError, "there are: hub"):
            cells.find("moon", self.layout)


class AttachTests(SuiteTest):
    def test_the_view_gets_a_second_profile_and_keeps_its_own(self):
        view = os.path.join(self.root, "view")
        self.write("view/profiles/Main/modlist.txt", cells.MO2_HEADER + "\n+Main\n")
        self.write("view/profiles/Main/plugins.txt", cells.MO2_HEADER + "\nFalloutNV.esm\n")
        for _again in range(2):
            profile, extra = cells.attach(Config(view_profile_name="Main"), view, self.root, ["--play"])
        self.assertEqual((profile, extra), (cells.PROFILE, []))

        def read(name, file):
            with open(os.path.join(view, "profiles", name, file)) as fh:
                return fh.read().splitlines()

        self.assertEqual(read(profile, "modlist.txt"), [cells.MO2_HEADER, f"+{profile}", "+Main"])
        self.assertEqual(read(profile, "plugins.txt"), [cells.MO2_HEADER, "FalloutNV.esm", cells.PLUGIN])
        self.assertEqual(read("Main", "plugins.txt"), [cells.MO2_HEADER, "FalloutNV.esm"])
        self.assertTrue(os.path.isfile(os.path.join(view, "mods", profile, cells.PLUGIN)))

    def test_the_bare_game_gets_a_layer(self):
        self.write("data/FalloutNV.esm", "x")
        self.write("mod/Extra.esp", "x")
        profile, args = cells.attach(Config(data_dir=os.path.join(self.root, "data")), None, self.root, ["--play"],
                                     mods=[os.path.join(self.root, "mod")])
        self.assertIsNone(profile)
        self.assertEqual(args[-4:], ["--plugins", "FalloutNV.esm", "Extra.esp", cells.PLUGIN])
        self.assertTrue(os.path.isfile(os.path.join(args[3], cells.PLUGIN)))

    def test_a_place_has_a_start_unless_the_run_names_one(self):
        view = os.path.join(self.root, "view")
        self.write("view/profiles/Main/modlist.txt", "")
        self.write("view/profiles/Main/plugins.txt", "")

        def extra(*args):
            return cells.attach(Config(view_profile_name="Main"), view, self.root, ["--play", *args])[1]

        self.assertEqual(extra("--cell", "NVTSTrack"), ["--world", "NVTSTrackWorld", "--pos=2560,9728,2168", "--heading=0"])
        self.assertEqual(extra("--cell", "NVTSTrack", "--pos=1,2,3"), ["--world", "NVTSTrackWorld"])
        self.assertTrue(extra("--cell", "NVTSHub")[0].startswith("--pos="))
        self.assertEqual(extra("--cell", "Goodsprings"), [])

    def test_only_cases_that_go_there(self):
        self.assertTrue(cells.wanted({"args": ["--play", "--cell", "NVTSTrack"]}))
        self.assertTrue(cells.wanted({"console": [{"t": 5, "line": "coc NVTSHub"}]}))
        self.assertFalse(cells.wanted({"args": ["--play", "--cell", "Goodsprings"]}))


if __name__ == "__main__":
    unittest.main()

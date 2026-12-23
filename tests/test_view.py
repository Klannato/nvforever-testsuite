"""The snapshot view: which file wins, what is left out, and what is never touched."""
import json
import os
import stat
import unittest
from pathlib import Path

from common import SuiteTest, plugin
from nvts import view
from nvts.lock import EngineBusy, run_lock
from nvts.storage import remove_tree


class ViewTests(SuiteTest):
    def merged(self, *parts):
        return self.path("view/mods/NVForever", *parts)

    def names(self, folder):
        return {n.lower() for n in os.listdir(folder)}

    def shared(self):
        """What the one file that both mods bring holds, however the view spells its path."""
        (folder,) = [n for n in os.listdir(self.merged()) if n.lower() == "textures"]
        (name,) = os.listdir(self.merged(folder))  # one, although the mods spell it differently
        return self.read("view/mods/NVForever", folder, name)

    def test_first_mod_in_modlist_wins(self):
        view.build_view(self.cfg)
        self.assertEqual(view.enabled_mods(self.cfg.profile_dir), ["ModA", "ModB"])
        self.assertEqual(self.names(self.merged()), {"moda.esm", "modb.esp", "textures"})
        self.assertEqual(self.shared(), "from A")

    def test_overwrite_beats_every_mod(self):
        self.write("profile/overwrite/textures/shared.dds", "from overwrite")
        view.build_view(self.cfg)
        self.assertEqual(self.shared(), "from overwrite")

    def test_data_folder_inside_a_mod(self):
        self.write("profile/mods/ModB/Data/meshes/car.nif", "mesh")
        view.build_view(self.cfg)
        self.assertEqual(self.read("view/mods/NVForever/meshes/car.nif"), "mesh")

    def test_mods_of_an_mo2_instance(self):
        """profiles/<name> and mods/ side by side, or wherever ModOrganizer.ini says."""
        for name in ("Fallout.ini", "FalloutPrefs.ini", "plugins.txt"):
            self.write(f"mo2/profiles/Main/{name}")
        self.write("mo2/profiles/Main/modlist.txt", "+Near\n")
        self.write("mo2/mods/Near/near.txt", "near")
        cfg = self.make_config(profile_dir="mo2/profiles/Main")
        view.build_view(cfg)
        self.assertEqual(self.read("view/mods/NVForever/near.txt"), "near")
        self.write("far/mods/Near/far.txt", "far")
        self.write("mo2/ModOrganizer.ini", "[Settings]\nbase_directory=" + self.path("far").replace("\\", "\\\\"))
        os.rename(self.path("mo2/mods"), self.path("mo2/elsewhere"))
        self.assertEqual(os.path.normcase(cfg._instance_dirs()["mods"]), os.path.normcase(self.path("far/mods")))

    def test_absent_mods_and_plugins_are_reported(self):
        self.write("profile/modlist.txt", "+ModA\n+Gone\n")
        info = view.build_view(self.cfg)
        self.assertEqual((info.missing_mods, info.dropped_plugins), (["Gone"], ["ModB.esp"]))
        self.assertIn("Gone", info.warnings()[0])
        self.assertIn("ModB.esp", info.warnings()[1])
        self.assertEqual(self.nvts("check")[0], 1)
        self.write("profile/modlist.txt", "+Gone\n+Away\n")
        with self.assertRaisesRegex(view.ViewError, "mods_dir"):
            view.build_view(self.cfg)

    def test_plugins_txt_starts_with_the_line_the_engine_looks_for(self):
        self.write("profile/plugins.txt", "# my notes\nFalloutNV.esm\nmoda.ESM\nGhost.esp\n")
        view.build_view(self.cfg)
        lines = self.read("view/profiles/NVForever/plugins.txt").splitlines()
        self.assertEqual(lines, [view.MO2_HEADER, "# my notes", "FalloutNV.esm", "ModA.esm"])

    def test_subset_leaves_out_plugins_without_their_master(self):
        view.build_view(self.cfg, mods=["ModB"])
        self.assertNotIn("ModB.esp", self.read("view/profiles/NVForever/plugins.txt"))
        self.assertEqual(json.loads(self.read("view/nvts-view.json"))["plugins_without_master"], ["ModB.esp"])
        self.assertFalse(view.view_is_fresh(self.cfg))  # never mistaken for the whole stack

    def test_masters_are_read_from_the_header(self):
        path = self.write("x.esp", plugin("FalloutNV.esm", "Other.esm"))
        self.assertEqual(view.plugin_masters(path), ["FalloutNV.esm", "Other.esm"])
        self.assertEqual(view.plugin_masters(self.write("y.esp", b"TES4")), [])

    def test_unticked_archives_are_reported_and_stay_unticked(self):
        self.write("profile/archives.txt", "Listed.bsa\nAbsent.bsa\n")
        self.write("profile/mods/ModA/Listed.bsa")
        self.write("profile/mods/ModA/Extra.bsa")
        info = view.build_view(self.cfg)
        self.assertEqual(info.unlisted_archives, ["Extra.bsa"])
        self.assertEqual(self.read("view/profiles/NVForever/archives.txt"), "Listed.bsa\n")

    def test_settings_from_the_ini_files_folder(self):
        for name in ("Fallout.ini", "FalloutPrefs.ini"):
            os.remove(self.path("profile", name))
            self.write(f"profile/ini files/{name.lower()}", name)
        view.build_view(self.cfg)
        self.assertEqual(self.read("view/profiles/NVForever/FalloutPrefs.ini"), "FalloutPrefs.ini")
        os.remove(self.path("profile/ini files/fallout.ini"))
        with self.assertRaisesRegex(view.ViewError, "Fallout.ini"):
            view.build_view(self.cfg)

    def test_reused_until_a_mod_file_changes(self):
        self.assertFalse(view.ensure_view(self.cfg).reused)
        self.assertTrue(view.ensure_view(self.cfg).reused)
        self.assertFalse(view.ensure_view(self.cfg, force=True).reused)
        # Replaced, as a mod manager does it: a new file under the old name.
        new = self.write("new", "newer!")
        os.utime(new, (1, 1))  # another time than the old one's, however fast this runs
        os.replace(new, self.path("profile/mods/ModA/textures/shared.dds"))
        self.assertFalse(view.ensure_view(self.cfg).reused)
        self.write("profile/modlist.txt", "+ModB\n+ModA\n")
        self.assertFalse(view.ensure_view(self.cfg).reused)

    def test_unfinished_view_is_built_again(self):
        view.build_view(self.cfg)
        manifest = json.loads(self.read("view/nvts-view.json"))
        self.write("view/nvts-view.json", json.dumps({**manifest, "complete": False}))
        self.assertFalse(view.ensure_view(self.cfg).reused)

    def test_a_view_in_use_is_left_alone(self):
        view.build_view(self.cfg)
        self.write("profile/modlist.txt", "+ModB\n")
        cfg = self.make_config(lock_timeout=0)
        with run_lock(cfg):  # as while a game runs
            with self.assertRaises(EngineBusy):
                view.ensure_view(cfg)
        self.assertTrue(os.path.isfile(self.merged("ModA.esm")))
        self.assertFalse(view.ensure_view(cfg).reused)
        self.assertFalse(os.path.exists(self.merged("ModA.esm")))

    def test_read_only_files(self):
        """Mod Organizer marks Fallout.ini read-only; Windows does not delete such files."""
        mod, ini = self.path("profile/mods/ModA/ModA.esm"), self.write("profile/Fallout.ini", "[General]\n")
        for path in (mod, ini):
            os.chmod(path, stat.S_IREAD)
            self.addCleanup(os.chmod, path, stat.S_IREAD | stat.S_IWRITE)
        view.build_view(self.cfg)
        view.build_view(self.cfg)
        self.assertTrue(os.path.isfile(self.merged("ModA.esm")))
        for path in (mod, ini):
            self.assertFalse(os.stat(path).st_mode & stat.S_IWRITE, f"the live {path} was changed")

        self.write("old/copy.txt", "x")
        os.chmod(self.path("old/copy.txt"), stat.S_IREAD)
        self.assertEqual(remove_tree(self.path("old")), "")

    @unittest.skipUnless(os.name == "nt", "only Windows refuses to delete read-only files")
    def test_a_view_that_cannot_be_deleted(self):
        """A mod file marked read-only after the view linked it: its mark is not ours to take off."""
        view.build_view(self.cfg)
        mod = self.path("profile/mods/ModA/ModA.esm")
        os.chmod(mod, stat.S_IREAD)
        for _ in range(2):  # the second time the view must still be known as one
            with self.assertRaisesRegex(view.ViewError, "cannot replace the old view"):
                view.build_view(self.cfg)
            self.assertFalse(view.view_is_fresh(self.cfg, self.cfg.view_dir))
        self.assertFalse(os.stat(mod).st_mode & stat.S_IWRITE)
        os.chmod(mod, stat.S_IREAD | stat.S_IWRITE)
        view.build_view(self.cfg)
        self.assertTrue(os.path.isfile(self.merged("ModA.esm")))

    def test_never_deletes_a_folder_it_did_not_make(self):
        mine = self.write("holiday/photo.txt", "keep me")
        with self.assertRaisesRegex(view.ViewError, "refusing to delete"):
            view.build_view(self.cfg, dest=self.path("holiday"))
        for inside in ("profile", "profile/mods/ModA", "data"):
            with self.assertRaisesRegex(view.ViewError, "overlaps"):
                view.build_view(self.cfg, dest=self.path(inside))
        self.assertTrue(os.path.isfile(mine))

    def test_the_live_profile_stays_as_it_was(self):
        def state():
            files = [p for p in Path(self.path("profile")).rglob("*") if p.is_file()]
            return {p: p.read_bytes() for p in files}

        before = state()
        view.build_view(self.cfg)
        view.build_view(self.cfg)  # throws the first view away
        self.assertEqual(state(), before)


if __name__ == "__main__":
    unittest.main()

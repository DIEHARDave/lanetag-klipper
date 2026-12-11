"""Backup lanes from "; lanetag_runout" (runout.py)."""

import os
import tempfile
import unittest

import helpers  # noqa: F401  (puts python/ on the path)

from lanetag.runout import BackupLanes, WIPE_VARIABLE, parse_runout


class Lane(object):
    def __init__(self, name):
        self.name = name
        self.runout_lane = None


class Afc(object):
    def __init__(self, names):
        self.lanes = {name: Lane(name) for name in names}


class Stats(object):
    def __init__(self):
        self.state = "standby"
        self.filename = ""

    def get_status(self, eventtime):
        return {"state": self.state, "filename": self.filename}


class SaveVariables(object):
    def __init__(self):
        self.allVariables = {}


class Gcode(object):
    def __init__(self, printer):
        self.printer = printer
        self.ready_gcode_handlers = {"SET_RUNOUT": None, "SAVE_VARIABLE": None}
        self.scripts, self.info = [], []

    def run_script(self, script):
        self.scripts.append(script)
        words = dict(w.split("=", 1) for w in script.split()[1:])
        if script.startswith("SET_RUNOUT"):
            lane = self.printer.objects["AFC"].lanes[words["LANE"]]
            lane.runout_lane = None if words["RUNOUT"] == "NONE" else words["RUNOUT"]
        elif script.startswith("SAVE_VARIABLE"):
            self.printer.objects["save_variables"].allVariables[words["VARIABLE"]] = int(words["VALUE"])

    def respond_info(self, text):
        self.info.append(text)


class Sdcard(object):
    def __init__(self, dirname):
        self.sdcard_dirname = dirname


class Printer(object):
    def __init__(self, objects):
        self.objects = objects

    def lookup_object(self, name, default=None):
        return self.objects.get(name, default)


class Reactor(object):
    NEVER = 9e9

    def monotonic(self):
        return 0.0


class Core(object):
    def __init__(self, dirname, names=("lane1", "lane2", "lane3"), zmod_full=None):
        self.stats = Stats()
        objects = {"AFC": Afc(names), "print_stats": self.stats, "save_variables": SaveVariables(),
                   "virtual_sdcard": Sdcard(dirname)}
        if zmod_full is not None:
            objects["zmod_afc"] = type("ZmodAfc", (), {"full": zmod_full})()
        self.printer = Printer(objects)
        self.gcode = Gcode(self.printer)
        self.reactor = Reactor()
        self.platform = object()


class ParseTest(unittest.TestCase):
    def test_pairs(self):
        names = ["lane1", "lane2", "lane3"]
        self.assertEqual(parse_runout("lane1:lane3, LANE2:none", names), {"lane1": "lane3", "lane2": None})

    def test_bad_pairs_dropped(self):
        names = ["lane1", "lane2"]
        self.assertEqual(parse_runout("lane1:lane1,lane9:lane2,lane2:lane9,lane2", names), {})


class BackupLanesTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        with open(os.path.join(self.dir, "a.gcode"), "w") as handle:
            handle.write("; HEADER_BLOCK_END\n; lanetag_runout = lane1:lane3,lane2:none\nG28\n")
        with open(os.path.join(self.dir, "plain.gcode"), "w") as handle:
            handle.write("G28\n")

    def run_print(self, core, name, end="complete"):
        backup = BackupLanes(core)
        backup._watch(0)
        core.stats.filename = name
        core.stats.state = "printing"
        backup._watch(1)
        during = {n: lane.runout_lane for n, lane in core.printer.objects["AFC"].lanes.items()}
        core.stats.state = end
        backup._watch(2)
        return backup, during

    def test_set_at_start_wiped_at_end(self):
        core = Core(self.dir)
        core.printer.objects["AFC"].lanes["lane2"].runout_lane = "lane3"   # from the LaneTag tab
        _backup, during = self.run_print(core, "a.gcode", end="cancelled")
        self.assertEqual(during, {"lane1": "lane3", "lane2": None, "lane3": None})
        self.assertTrue(all(lane.runout_lane is None for lane in core.printer.objects["AFC"].lanes.values()))
        self.assertEqual(core.printer.objects["save_variables"].allVariables[WIPE_VARIABLE], 0)

    def test_file_without_line_leaves_backups(self):
        core = Core(self.dir)
        core.printer.objects["AFC"].lanes["lane2"].runout_lane = "lane3"
        self.run_print(core, "plain.gcode")
        self.assertEqual(core.printer.objects["AFC"].lanes["lane2"].runout_lane, "lane3")
        self.assertEqual(core.gcode.scripts, [])

    def test_wipe_after_restart(self):
        core = Core(self.dir)
        core.printer.objects["save_variables"].allVariables[WIPE_VARIABLE] = 1
        core.printer.objects["AFC"].lanes["lane1"].runout_lane = "lane2"
        BackupLanes(core)._watch(0)
        self.assertIsNone(core.printer.objects["AFC"].lanes["lane1"].runout_lane)

    def test_zmod_panel_without_full_afc(self):
        core = Core(self.dir, zmod_full=False)
        backup, during = self.run_print(core, "a.gcode")
        self.assertEqual(backup.get_status(), {"available": False, "lanes": []})
        self.assertEqual(core.gcode.scripts, [])

    def test_platform_hears_every_chosen_lane_before_gcode(self):
        core = Core(self.dir)
        heard = []
        core.platform = type("Platform", (), {"backups_chosen": lambda _self, lanes: heard.append(
            ([lane.name for lane in lanes], list(core.gcode.scripts)))})()
        self.run_print(core, "a.gcode")
        self.run_print(core, "plain.gcode")
        self.assertEqual(heard, [(["lane1", "lane2"], [])])

    def test_status(self):
        core = Core(self.dir, names=("lane1", "lane2"), zmod_full=True)
        core.printer.objects["AFC"].lanes["lane1"].runout_lane = "NONE"
        core.printer.objects["AFC"].lanes["lane2"].runout_lane = "lane1"
        self.assertEqual(BackupLanes(core).get_status(),
                         {"available": True, "lanes": [{"name": "lane1", "runout": None},
                                                       {"name": "lane2", "runout": "lane1"}]})


if __name__ == "__main__":
    unittest.main()

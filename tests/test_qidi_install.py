"""The qidi install scripts against a sandbox tree: install, re-run,
wipe + reconcile, uninstall, and the Valve Oil launcher resolution. The
scripts run with LANETAG_SANDBOX=1, where root actions are logged instead
of executed."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

with open(REPO + "/qidi/common.sh") as _common:
    SAVE_MARK = re.search(r'SAVE_MARK="([^"]+)"', _common.read()).group(1)

FACTORY_CFG = """[respond]

[virtual_sdcard]
path: ~/printer_data/gcodes

[save_variables]
filename: ~/printer_data/config/saved_variables.cfg

""" + SAVE_MARK + """
#*# [bed_mesh] gone
"""

FACTORY_MOONRAKER = """[server]
host: 0.0.0.0

[machine]
"""


class Sandbox(object):
    """A $HOME with a Qidi-shaped tree: both Klipper trees, printer_data,
    the Valve Oil choice file and a launcher that says valve_oil runs."""

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="ff_nfc_qidi_install_")
        for path in ("printer_data/config", "klipper/klippy/extras", "klipper/.git/info",
                     "vo-klipper/klippy/extras", "vo-klipper/.git/info", "systemd", "bin"):
            os.makedirs(self.dir + "/" + path)
        with open(self.dir + "/printer_data/config/printer.cfg", "w") as handle:
            handle.write(FACTORY_CFG)
        with open(self.dir + "/printer_data/config/moonraker.conf", "w") as handle:
            handle.write(FACTORY_MOONRAKER)
        with open(self.dir + "/printer_data/.vo_klipper.json", "w") as handle:
            handle.write('{"use": "valve_oil"}')
        with open(self.dir + "/bin/vo_klipper_launch.py", "w") as handle:
            handle.write('#!/usr/bin/env python3\n'
                         'import json\nprint(json.dumps({"would_run": "valve_oil"}))\n')

    def run(self, script, **extra):
        env = dict(os.environ,
                   HOME=self.dir, REPO_DIR=REPO,
                   PRINTER_DATA=self.dir + "/printer_data",
                   UNIT_DIR=self.dir + "/systemd",
                   VO_LAUNCHER=self.dir + "/bin/vo_klipper_launch.py",
                   VO_KLIPPER_DIR=self.dir + "/vo-klipper",
                   LANETAG_SANDBOX="1",
                   LANETAG_ACTION_LOG=self.dir + "/actions.log")
        env.pop("KLIPPER_DIR", None)
        env.update(extra)
        return subprocess.run(["bash", REPO + "/qidi/" + script],
                              env=env, capture_output=True, text=True)

    def read(self, path):
        with open(self.dir + "/" + path) as handle:
            return handle.read()


class QidiInstallTest(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(shutil.rmtree, self.box.dir, True)

    def test_install(self):
        done = self.box.run("install.sh")
        self.assertEqual(done.returncode, 0, done.stderr)
        extras = self.box.dir + "/vo-klipper/klippy/extras/lanetag_klipper.py"
        self.assertTrue(os.path.islink(extras))
        self.assertEqual(os.path.realpath(extras), REPO + "/qidi/lanetag_klipper.py")
        self.assertTrue(os.path.islink(self.box.dir + "/printer_data/config/qidi_user.cfg"))
        cfg = self.box.read("printer_data/config/printer.cfg")
        self.assertIn("[include lanetag_klipper.cfg]", cfg)
        self.assertIn("[include qidi_user.cfg]", cfg)
        self.assertLess(cfg.index("[include lanetag_klipper.cfg]"), cfg.index("SAVE_CONFIG"))
        self.assertLess(cfg.index("[include qidi_user.cfg]"), cfg.index("SAVE_CONFIG"))
        unit = self.box.read("systemd/lanetag-qidi-reconcile.service")
        self.assertIn("Environment=KLIPPER_DIR=" + self.box.dir + "/vo-klipper", unit)
        self.assertIn("ExecStart=" + REPO + "/qidi/reconcile.sh", unit)
        actions = self.box.read("actions.log")
        self.assertIn("install -m 644 " + REPO + "/klipper/99-lanetag-klipper.rules", actions)
        self.assertIn("usermod -aG plugdev", actions)
        self.assertIn("systemctl enable lanetag-qidi-reconcile.service", actions)

    def test_update_manager_entry_is_registered_but_disabled(self):
        done = self.box.run("install.sh")
        self.assertEqual(done.returncode, 0, done.stderr)
        conf = self.box.read("printer_data/config/lanetag-klipper.conf")
        self.assertIn("path: " + REPO, conf)
        self.assertIn("origin: https://github.com/DIEHARDave/lanetag-klipper.git", conf)
        self.assertIn("managed_services: klipper", conf)
        self.assertIn("is_enabled: false", conf)
        mconf = self.box.read("printer_data/config/moonraker.conf")
        self.assertIn("[include lanetag-klipper.conf]", mconf)

    def test_rerun_keeps_moonraker_include_single(self):
        self.assertEqual(self.box.run("install.sh").returncode, 0)
        first = self.box.read("printer_data/config/moonraker.conf")
        again = self.box.run("install.sh")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(self.box.read("printer_data/config/moonraker.conf"), first)

    def test_wipe_reconcile_restores_the_update_entry(self):
        self.box.run("install.sh")
        with open(self.box.dir + "/printer_data/config/moonraker.conf", "w") as handle:
            handle.write(FACTORY_MOONRAKER)
        for link in ("printer_data/config/lanetag_klipper.cfg", "printer_data/config/qidi_user.cfg",
                     "printer_data/config/lanetag-klipper.conf",
                     "vo-klipper/klippy/extras/lanetag_klipper.py",
                     "systemd/lanetag-qidi-reconcile.service"):
            os.remove(self.box.dir + "/" + link)
        done = self.box.run("reconcile.sh")
        self.assertEqual(done.returncode, 0, done.stderr)
        mconf = self.box.read("printer_data/config/moonraker.conf")
        self.assertIn("[include lanetag-klipper.conf]", mconf)
        conf = self.box.read("printer_data/config/lanetag-klipper.conf")
        self.assertIn("is_enabled: false", conf)
        self.assertTrue(os.path.islink(self.box.dir + "/printer_data/config/qidi_user.cfg"))

    def test_uninstall_removes_the_update_entry(self):
        self.box.run("install.sh")
        done = self.box.run("uninstall.sh")
        self.assertEqual(done.returncode, 0, done.stderr)
        mconf = self.box.read("printer_data/config/moonraker.conf")
        self.assertNotIn("[include lanetag-klipper.conf]", mconf)
        self.assertFalse(os.path.exists(self.box.dir + "/printer_data/config/lanetag-klipper.conf"))
        actions = self.box.read("actions.log")
        self.assertIn("systemctl disable --now lanetag-qidi-reconcile.service", actions)
        self.assertIn("rm -f /etc/udev/rules.d/99-lanetag-klipper.rules", actions)

    def test_rerun_is_idempotent(self):
        self.assertEqual(self.box.run("install.sh").returncode, 0)
        first = self.box.read("printer_data/config/printer.cfg")
        again = self.box.run("install.sh")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(self.box.read("printer_data/config/printer.cfg"), first)

    def test_wipe_then_reconcile_restores(self):
        self.box.run("install.sh")
        with open(self.box.dir + "/printer_data/config/printer.cfg", "w") as handle:
            handle.write(FACTORY_CFG)           # a firmware update restores its own printer.cfg
        for link in ("printer_data/config/lanetag_klipper.cfg", "printer_data/config/qidi_user.cfg",
                     "vo-klipper/klippy/extras/lanetag_klipper.py",
                     "systemd/lanetag-qidi-reconcile.service"):
            os.remove(self.box.dir + "/" + link)
        done = self.box.run("reconcile.sh")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(os.path.islink(self.box.dir + "/vo-klipper/klippy/extras/lanetag_klipper.py"))
        cfg = self.box.read("printer_data/config/printer.cfg")
        self.assertIn("[include lanetag_klipper.cfg]", cfg)
        self.assertIn("[include qidi_user.cfg]", cfg)
        self.assertTrue(os.path.isfile(self.box.dir + "/systemd/lanetag-qidi-reconcile.service"))

    def test_uninstall(self):
        self.box.run("install.sh")
        done = self.box.run("uninstall.sh")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(os.path.exists(self.box.dir + "/vo-klipper/klippy/extras/lanetag_klipper.py"))
        self.assertFalse(os.path.islink(self.box.dir + "/printer_data/config/lanetag_klipper.cfg"))
        self.assertFalse(os.path.islink(self.box.dir + "/printer_data/config/qidi_user.cfg"))
        cfg = self.box.read("printer_data/config/printer.cfg")
        self.assertNotIn("[include lanetag_klipper.cfg]", cfg)
        self.assertNotIn("[include qidi_user.cfg]", cfg)
        self.assertFalse(os.path.exists(self.box.dir + "/systemd/lanetag-qidi-reconcile.service"))
        actions = self.box.read("actions.log")
        self.assertIn("systemctl disable --now lanetag-qidi-reconcile.service", actions)
        self.assertIn("rm -f /etc/udev/rules.d/99-lanetag-klipper.rules", actions)

    def test_tree_without_the_launcher_falls_back(self):
        done = self.box.run("install.sh", VO_LAUNCHER="/nonexistent/launcher.py")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(os.path.islink(self.box.dir + "/klipper/klippy/extras/lanetag_klipper.py"))

    def test_klipper_dir_override_wins(self):
        done = self.box.run("install.sh", KLIPPER_DIR=self.box.dir + "/klipper")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(os.path.islink(self.box.dir + "/klipper/klippy/extras/lanetag_klipper.py"))
        unit = self.box.read("systemd/lanetag-qidi-reconcile.service")
        self.assertIn("Environment=KLIPPER_DIR=" + self.box.dir + "/klipper", unit)


if __name__ == "__main__":
    unittest.main()

"""Plugin manifests carry the same version as the Python package."""
import json
import os
import unittest

import helpers  # noqa: F401  (puts python/ on sys.path)
from lanetag import __version__

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(name):
    with open(os.path.join(REPO, name)) as f:
        return json.load(f)


class ManifestTest(unittest.TestCase):
    def test_kiln_manifest_version(self):
        self.assertEqual(_load("plugin.json")["version"], __version__)

    def test_kiln_manifest_has_no_name(self):
        # Kiln refuses a plugin.json name other than the folder's, and the
        # folder is ff_nfc until the plugin moves it to lanetag_klipper.
        self.assertNotIn("name", _load("plugin.json"))

    def test_opencreator_manifest(self):
        m = _load("opencreator-plugin.json")
        self.assertEqual(m["version"], __version__)
        self.assertRegex(m["id"], r"^[a-z0-9_-]{2,41}$")
        for path in m["klippy_extras"] + [m["klipper_config"]]:
            self.assertTrue(os.path.isfile(os.path.join(REPO, path)), path)
        # oc-plugin loads a module by the [section] of the same name.
        self.assertEqual(os.path.basename(m["klippy_extras"][0]), "lanetag_klipper.py")


if __name__ == "__main__":
    unittest.main()

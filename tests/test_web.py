"""The scale page's Moonraker part: moonraker/components/lanetag_web.py and
moonraker/link.sh."""

import asyncio
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COMPONENT = os.path.join(ROOT, "moonraker", "components", "lanetag_web.py")
LINK = os.path.join(ROOT, "moonraker", "link.sh")


def load_component():
    spec = importlib.util.spec_from_file_location("lanetag_web", COMPONENT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


web = load_component()


class FakeFileManager(object):
    def __init__(self, config_dir):
        self.config_dir = config_dir

    def get_directory(self, name):
        return self.config_dir if name == "config" else None


class FakeServer(object):
    def __init__(self, config_dir, old=False, config_file=None):
        self.endpoints = {}
        self.files = FakeFileManager(config_dir)
        self.old = old
        self.config_file = config_file

    def get_app_args(self):
        return {"config_file": self.config_file}

    def register_endpoint(self, path, methods, callback, **kw):
        if self.old and "content_type" in kw:
            raise TypeError("unexpected keyword argument 'content_type'")
        self.endpoints[path] = (methods, callback, kw)

    def lookup_component(self, name):
        assert name == "file_manager"
        return self.files


class FakeConfig(object):
    def __init__(self, server, **options):
        self.server = server
        self.options = options

    def get_server(self):
        return self.server

    def getboolean(self, key, default):
        return self.options.get(key, default)


class ComponentTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        # A SIGINT handler of our own, instead of this process's
        self.sigint = [self.previous_handler]
        self.previous_calls = 0

        def set_handler(signum, handler):
            self.assertEqual(signum, web.signal.SIGINT)
            old = self.sigint[-1]
            self.sigint.append(handler)
            return old
        for name, fake in (("signal", set_handler),
                           ("getsignal", lambda signum: self.sigint[-1])):
            patcher = mock.patch.object(web.signal, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def previous_handler(self, signum, frame):
        self.previous_calls += 1

    def navi(self):
        with open(os.path.join(self.dir, ".theme", "navi.json")) as f:
            return json.load(f)

    def test_page_and_sidebar(self):
        server = FakeServer(self.dir)
        web.load_component(FakeConfig(server))
        methods, callback, kw = server.endpoints["/server/lanetag/scale"]
        self.assertEqual(methods, ["GET"])
        self.assertFalse(kw["auth_required"])
        self.assertFalse(kw["wrap_result"])
        self.assertTrue(kw["content_type"].startswith("text/html"))
        page = asyncio.run(callback(None))
        self.assertIn("/printer/lanetag_klipper/scale", page)
        self.assertEqual([e["href"] for e in self.navi()], ["/server/lanetag/scale"])

    def test_sidebar_keeps_others_and_goes(self):
        os.makedirs(os.path.join(self.dir, ".theme"))
        other = {"title": "Pushraker", "href": "/server/pushraker/", "target": "_blank"}
        with open(os.path.join(self.dir, ".theme", "navi.json"), "w") as f:
            json.dump([other], f)
        web.load_component(FakeConfig(FakeServer(self.dir)))
        web.load_component(FakeConfig(FakeServer(self.dir)))
        self.assertEqual([e["title"] for e in self.navi()], ["Pushraker", "LaneTag scale"])
        web.load_component(FakeConfig(FakeServer(self.dir), sidebar_link=False))
        self.assertEqual(self.navi(), [other])

    def test_sidebar_removed_when_alone(self):
        web.load_component(FakeConfig(FakeServer(self.dir)))
        self.assertEqual(web.sidebar_entry(self.dir, False).split()[3], "removed")
        self.assertFalse(os.path.exists(os.path.join(self.dir, ".theme", "navi.json")))
        self.assertEqual(web.sidebar_entry(self.dir, False), "")

    def test_old_moonraker(self):
        server = FakeServer(self.dir, old=True)
        web.load_component(FakeConfig(server))
        self.assertEqual(server.endpoints, {})
        self.assertFalse(os.path.exists(os.path.join(self.dir, ".theme")))

    def write(self, name, text):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return path

    def kiln_config(self, plugins):
        """Moonraker's config as Kiln OS starts it: a top file that includes
        moonraker-plugins.conf, which includes the enabled plugins' files."""
        self.write("plugin/moonraker.conf",
                   "[update_manager lanetag-klipper]\ntype: git_repo\n\n"
                   "[lanetag_web]\nsidebar_link: True\n")
        self.write("moonraker.conf", "[server]\nhost: 0.0.0.0\n")
        self.write("moonraker-plugins.conf", plugins)
        return self.write("run/moonraker.conf",
                          "[include %s/moonraker.conf]\n"
                          "[include ../moonraker-plugins.conf]\n" % self.dir)

    def test_close_keeps_the_link_while_loaded(self):
        top = self.kiln_config("[include %s/plugin/moonraker.conf]\n" % self.dir)
        self.assertIs(web.section_configured(top), True)
        comp = web.load_component(FakeConfig(FakeServer(self.dir, config_file=top)))
        comp.close()
        self.assertEqual([e["href"] for e in self.navi()], ["/server/lanetag/scale"])

    def test_close_removes_the_link_when_no_longer_loaded(self):
        # Issue #6: disabled or removed on Kiln OS. Kiln rewrites
        # moonraker-plugins.conf without the plugin, then restarts Moonraker.
        top = self.kiln_config("[include %s/plugin/moonraker.conf]\n" % self.dir)
        comp = web.load_component(FakeConfig(FakeServer(self.dir, config_file=top)))
        self.write("moonraker-plugins.conf",
                   "# %s/plugin/moonraker.conf\n[lanetag_web_other]\n" % self.dir)
        self.assertIs(web.section_configured(top), False)
        comp.close()
        self.assertFalse(os.path.exists(os.path.join(self.dir, ".theme", "navi.json")))
        # close() puts the previous SIGINT handler back
        self.assertEqual(self.sigint[-1], self.previous_handler)

    def test_sigint_removes_the_link_then_calls_the_previous_handler(self):
        # Kiln OS stops Moonraker with SIGINT, and Moonraker doesn't call
        # close() then
        top = self.kiln_config("[include %s/plugin/moonraker.conf]\n" % self.dir)
        comp = web.load_component(FakeConfig(FakeServer(self.dir, config_file=top)))
        self.assertEqual(self.sigint[-1], comp._on_sigint)
        self.sigint[-1](web.signal.SIGINT, None)
        self.assertEqual(self.previous_calls, 1)
        self.assertEqual([e["href"] for e in self.navi()], ["/server/lanetag/scale"])
        self.write("moonraker-plugins.conf", "")
        self.sigint[-1](web.signal.SIGINT, None)
        self.assertEqual(self.previous_calls, 2)
        self.assertFalse(os.path.exists(os.path.join(self.dir, ".theme", "navi.json")))

    def test_close_follows_wildcards_and_pinned_copies(self):
        self.write(".kiln-pinned/lanetag_klipper.conf", "[lanetag_web]\n")
        top = self.kiln_config("[include .kiln-pinned/*.conf]\n")
        self.assertIs(web.section_configured(top), True)

    def test_close_leaves_the_link_when_unsure(self):
        top = self.kiln_config("[include %s/plugin/moonraker.conf]\n" % self.dir)
        comp = web.load_component(FakeConfig(FakeServer(self.dir, config_file=top)))
        os.remove(os.path.join(self.dir, "moonraker-plugins.conf"))
        self.assertIsNone(web.section_configured(top))
        comp.close()
        comp.server.config_file = None
        comp.close()
        self.assertEqual([e["href"] for e in self.navi()], ["/server/lanetag/scale"])

    def test_close_recursive_include(self):
        a = self.write("a.conf", "[include b.conf]\n")
        self.write("b.conf", "[include a.conf]\n")
        self.assertIs(web.section_configured(a), False)


@unittest.skipIf(os.name == "nt" or shutil.which("sh") is None, "needs a POSIX shell")
class LinkTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.moon = os.path.join(self.dir, "moonraker")
        os.makedirs(os.path.join(self.moon, "moonraker", "components"))
        os.makedirs(os.path.join(self.moon, ".git", "info"))
        self.config = os.path.join(self.dir, "config")
        os.makedirs(self.config)
        self.conf = os.path.join(self.config, "moonraker.conf")
        with open(self.conf, "w") as f:
            f.write("[server]\nhost: 0.0.0.0")   # no newline at the end

    def link(self, *args):
        return subprocess.run(["sh", LINK] + list(args), stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True)

    def read(self, path):
        with open(path) as f:
            return f.read()

    def test_install_twice_and_remove(self):
        target = os.path.join(self.moon, "moonraker", "components", "lanetag_web.py")
        exclude = os.path.join(self.moon, ".git", "info", "exclude")
        for _ in range(2):
            out = self.link("install", self.moon, self.conf, "lanetag-web.conf")
            self.assertEqual(out.returncode, 0, out.stdout)
        self.assertEqual(os.path.realpath(target), os.path.realpath(COMPONENT))
        self.assertEqual(self.read(self.conf), "[server]\nhost: 0.0.0.0\n[include lanetag-web.conf]\n")
        self.assertEqual(self.read(exclude), "/moonraker/components/lanetag_web.py\n")
        web.sidebar_entry(self.config, True)
        out = self.link("remove", self.moon, self.conf, "lanetag-web.conf", self.config)
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertFalse(os.path.lexists(target))
        self.assertEqual(self.read(self.conf), "[server]\nhost: 0.0.0.0\n")
        self.assertEqual(self.read(exclude), "")
        self.assertFalse(os.path.exists(os.path.join(self.config, ".theme", "navi.json")))

    def test_refuses_a_file(self):
        target = os.path.join(self.moon, "moonraker", "components", "lanetag_web.py")
        with open(target, "w") as f:
            f.write("# someone else's\n")
        out = self.link("install", self.moon, self.conf, "lanetag-web.conf")
        self.assertNotEqual(out.returncode, 0)
        self.assertEqual(self.read(target), "# someone else's\n")

    def test_no_moonraker(self):
        out = self.link("install", os.path.join(self.dir, "nowhere"), self.conf, "lanetag-web.conf")
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("no Moonraker components folder", out.stdout)


if __name__ == "__main__":
    unittest.main()

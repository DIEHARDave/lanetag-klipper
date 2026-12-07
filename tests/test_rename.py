"""The move from the old names (ff_nfc, flsun_nfc) to lanetag_klipper:
the file helpers and each platform's migration, on a fake printer tree."""

import configparser
import importlib.util
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from lanetag import rename  # noqa: E402
from lanetag.klipper_plugin import merge_legacy_sections  # noqa: E402
from lanetag.platforms.kiln import migrate_kiln  # noqa: E402
from lanetag.platforms.klipper import migrate_files  # noqa: E402
from lanetag.platforms.zmod import migrate_zmod, plugin_include  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

MOONRAKER = """[update_manager zmod]
type: git_repo
path: /root/printer_data/config/mod_data/plugins/zmod

[update_manager ff_nfc]
type: git_repo
channel: stable
path: /root/printer_data/config/mod_data/plugins/ff_nfc
origin: https://github.com/DIEHARDave/lanetag-klipper.git

[update_manager printwarden]
path: /root/printer_data/config/mod_data/plugins/printwarden
"""


def write(path, text=""):
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    with open(str(path), "w", encoding="utf-8") as f:
        f.write(text)
    return str(path)


def read(path):
    with open(str(path), encoding="utf-8") as f:
        return f.read()


# --- text helpers -----------------------------------------------------------

def test_rename_sections():
    text = "[ff_nfc]\nreader: pn532\n[ff_nfc]  # mine\n#[ff_nfc]\n[ff_nfc_x]\n[gcode_macro ff_nfc]\n"
    new, count = rename.rename_sections(text, "ff_nfc")
    assert count == 2
    assert new == ("[lanetag_klipper]\nreader: pn532\n[lanetag_klipper]  # mine\n#[ff_nfc]\n"
                   "[ff_nfc_x]\n[gcode_macro ff_nfc]\n")
    assert rename.rename_sections(new, "ff_nfc") == (new, 0)


def test_replace_include():
    text = "[include ff_nfc.cfg]\n#[include ff_nfc.cfg]\n[include other/ff_nfc.cfg]\n"
    new, count = rename.replace_include(text, "ff_nfc.cfg", "lanetag_klipper.cfg")
    assert count == 1
    assert new.splitlines()[0] == "[include lanetag_klipper.cfg]"
    assert new.splitlines()[1:] == text.splitlines()[1:]


def test_plugin_include():
    text = "[include plugins/zmod/zmod.cfg]\n[include plugins/ff_nfc/ff_nfc.cfg]\n" \
           "[include plugins/ff_nfc/en/ff_nfc.cfg]\n"
    new, count = plugin_include(text)
    assert count == 2
    assert new == ("[include plugins/zmod/zmod.cfg]\n"
                   "[include plugins/lanetag_klipper/lanetag_klipper.cfg]\n"
                   "[include plugins/lanetag_klipper/en/lanetag_klipper.cfg]\n")


def test_update_entry_renamed_with_path():
    new, count = rename.rename_update_entry(MOONRAKER, ("ff_nfc", "lanetag-klipper"),
                                            "ff_nfc", "lanetag_klipper")
    assert count == 2
    assert new == MOONRAKER.replace("[update_manager ff_nfc]", "[update_manager lanetag_klipper]") \
        .replace("plugins/ff_nfc\n", "plugins/lanetag_klipper\n")
    # Again: nothing left
    assert rename.rename_update_entry(new, ("ff_nfc", "lanetag-klipper"), "ff_nfc",
                                      "lanetag_klipper") == (new, 0)


def test_update_entry_v0_10_name():
    text = MOONRAKER.replace("[update_manager ff_nfc]", "[update_manager lanetag-klipper]")
    new, count = rename.rename_update_entry(text, ("ff_nfc", "lanetag-klipper"), "ff_nfc",
                                            "lanetag_klipper")
    assert "[update_manager lanetag_klipper]" in new and "lanetag-klipper]" not in new
    assert "plugins/lanetag_klipper\n" in new


def test_update_entry_left_alone():
    # Another folder: someone's own entry
    other = MOONRAKER.replace("plugins/ff_nfc", "plugins/elsewhere")
    assert rename.rename_update_entry(other, ("ff_nfc",), "ff_nfc", "lanetag_klipper") == (other, 0)
    # The new name taken by another entry: nothing changes
    taken = MOONRAKER + "\n[update_manager lanetag_klipper]\npath: /somewhere/else\n"
    assert rename.rename_update_entry(taken, ("ff_nfc",), "ff_nfc", "lanetag_klipper") == (taken, 0)


def test_update_entry_two_old_entries_one_name():
    text = MOONRAKER + "\n[update_manager lanetag-klipper]\npath: /x/plugins/ff_nfc\n"
    once, _ = rename.rename_update_entry(text, ("ff_nfc", "lanetag-klipper"), "ff_nfc",
                                         "lanetag_klipper")
    twice, _ = rename.rename_update_entry(once, ("ff_nfc", "lanetag-klipper"), "ff_nfc",
                                          "lanetag_klipper")
    assert twice.count("[update_manager lanetag_klipper]") == 1


def test_rewrite_file_backup(tmp_path):
    path = write(tmp_path / "user.cfg", "[ff_nfc]\nbeep: False\n")
    assert rename.rewrite_file(path, lambda t: rename.rename_sections(t, "ff_nfc"))
    assert read(path) == "[lanetag_klipper]\nbeep: False\n"
    assert read(path + rename.BACKUP_SUFFIX) == "[ff_nfc]\nbeep: False\n"
    assert not rename.rewrite_file(path, lambda t: rename.rename_sections(t, "ff_nfc"))
    assert not rename.rewrite_file(str(tmp_path / "missing.cfg"),
                                   lambda t: rename.rename_sections(t, "ff_nfc"))


def test_link_refuses_foreign(tmp_path):
    other = write(tmp_path / "other" / "x.py")
    mine = write(tmp_path / "clone" / "lanetag_klipper.py")
    path = str(tmp_path / "extras" / "lanetag_klipper.py")
    os.makedirs(os.path.dirname(path))
    os.symlink(other, path)
    try:
        rename.link(mine, path)
        assert False, "replaced a working link elsewhere"
    except OSError:
        pass
    os.remove(path)
    os.symlink(str(tmp_path / "gone.py"), path)       # dead: replaced
    assert rename.link(mine, path) and os.readlink(path) == mine
    assert not rename.link(mine, path)


# --- Zmod -------------------------------------------------------------------

def zmod_tree(tmp_path):
    config = tmp_path / "config"
    mod_data = config / "mod_data"
    old = mod_data / "plugins" / "ff_nfc"
    write(old / "lanetag_klipper.py")
    write(old / "ff_nfc.py")
    write(mod_data / "plugins.cfg", "[include plugins/zmod/zmod.cfg]\n"
                                    "[include plugins/ff_nfc/ff_nfc.cfg]\n")
    write(mod_data / "user.moonraker.conf", MOONRAKER)
    write(mod_data / "user.cfg", "[ff_nfc]\nreader: pn532\n")
    extras = tmp_path / "klipper" / "klippy" / "extras"
    os.makedirs(str(extras))
    os.symlink(str(old / "ff_nfc.py"), str(extras / "ff_nfc.py"))
    return mod_data, old, extras


def test_migrate_zmod(tmp_path):
    mod_data, old, extras = zmod_tree(tmp_path)
    new = mod_data / "plugins" / "lanetag_klipper"
    result = migrate_zmod(str(old), [str(extras), str(tmp_path / "missing")])
    assert result["restart"] and result["moonraker"]
    assert not os.path.exists(str(old)) and os.path.isfile(str(new / "lanetag_klipper.py"))
    assert "[include plugins/lanetag_klipper/lanetag_klipper.cfg]" in read(mod_data / "plugins.cfg")
    conf = read(mod_data / "user.moonraker.conf")
    assert "[update_manager lanetag_klipper]" in conf and "plugins/lanetag_klipper\n" in conf
    assert read(mod_data / "user.cfg") == "[lanetag_klipper]\nreader: pn532\n"
    assert os.readlink(str(extras / "lanetag_klipper.py")) == str(new / "lanetag_klipper.py")
    assert not os.path.lexists(str(extras / "ff_nfc.py"))
    # Once moved, the next start finds nothing to do
    assert migrate_zmod(str(new), [str(extras)]) is None


def test_migrate_zmod_both_folders(tmp_path):
    mod_data, old, extras = zmod_tree(tmp_path)
    os.makedirs(str(mod_data / "plugins" / "lanetag_klipper"))
    result = migrate_zmod(str(old), [str(extras)])
    assert not result.get("restart") and "both exist" in result["notes"][0]
    assert os.path.isdir(str(old))


def test_migrate_zmod_own_folder(tmp_path):
    assert migrate_zmod(str(tmp_path / "plugins" / "my_nfc"), []) is None


# --- Kiln OS ----------------------------------------------------------------

def test_migrate_kiln(tmp_path):
    plugins = tmp_path / "plugins"
    config = tmp_path / "config"
    mark = str(tmp_path / "mark")
    old = plugins / "ff_nfc"
    write(old / "plugin.cfg")
    write(config / "plugins.cfg", "[include %s/plugi[n].cfg]\n[include %s/x/plugi[n].cfg]\n"
          % (old, plugins))
    write(config / "local.cfg", "[ff_nfc]\nset_temperature: False\n")
    result = migrate_kiln(str(old), str(plugins), str(config), mark)
    new = plugins / "lanetag_klipper"
    assert result["restart"] and not result["moonraker"]
    assert "ENABLE_PLUGIN NAME=lanetag_klipper ROOT=1" in result["notes"][0]
    assert os.path.isfile(str(new / "plugin.cfg")) and not os.path.exists(str(old))
    assert read(config / "plugins.cfg") == ("[include %s/plugi[n].cfg]\n[include %s/x/plugi[n].cfg]\n"
                                            % (new, plugins))
    assert read(config / "local.cfg").startswith("[lanetag_klipper]\n")
    # Next start: Moonraker restarts once for its include
    assert migrate_kiln(str(new), str(plugins), str(config), mark) == {"moonraker": True, "notes": []}
    assert migrate_kiln(str(new), str(plugins), str(config), mark) is None


# --- klipper/, flsun/ -------------------------------------------------------

def klipper_tree(tmp_path, entry="klipper", old="ff_nfc", cfg_old="ff_nfc.cfg",
                 cfg_source="ff_nfc.cfg"):
    clone = tmp_path / "lanetag-klipper"
    write(clone / "python" / "lanetag" / "__init__.py")
    write(clone / entry / "lanetag_klipper.py")
    write(clone / entry / (old + ".py"))
    write(clone / cfg_source)
    write(clone / (os.path.dirname(cfg_source) or ".") / "lanetag_klipper.cfg")
    klipper = tmp_path / "klipper"
    extras = klipper / "klippy" / "extras"
    os.makedirs(str(extras))
    os.makedirs(str(klipper / ".git" / "info"))
    os.symlink(str(clone / entry / (old + ".py")), str(extras / (old + ".py")))
    config = tmp_path / "printer_data" / "config"
    write(config / "printer.cfg", "[include mainsail.cfg]\n[include %s]\n\n[%s]\nreader: pn532\n"
          "\n#*# <---------------------- SAVE_CONFIG ---------------------->\n" % (cfg_old, old))
    os.symlink(str(clone / cfg_source), str(config / cfg_old))
    return clone, extras, config


def test_migrate_files_klipper(tmp_path):
    clone, extras, config = klipper_tree(tmp_path)
    result = migrate_files(str(clone), "klipper", [str(extras), None], str(config), "ff_nfc",
                           "ff_nfc.cfg", "lanetag_klipper.cfg", "lanetag_klipper.cfg")
    assert result["restart"]
    printer = read(config / "printer.cfg")
    assert "[include lanetag_klipper.cfg]\n\n[lanetag_klipper]\nreader: pn532\n" in printer
    assert os.readlink(str(config / "lanetag_klipper.cfg")) == str(clone / "lanetag_klipper.cfg")
    assert not os.path.lexists(str(config / "ff_nfc.cfg"))
    assert os.readlink(str(extras / "lanetag_klipper.py")) == str(clone / "klipper" /
                                                                  "lanetag_klipper.py")
    assert not os.path.lexists(str(extras / "ff_nfc.py"))
    exclude = read(tmp_path / "klipper" / ".git" / "info" / "exclude")
    assert "klippy/extras/lanetag_klipper.py\n" in exclude
    assert migrate_files(str(clone), "klipper", [str(extras)], str(config), "ff_nfc",
                         "ff_nfc.cfg", "lanetag_klipper.cfg", "lanetag_klipper.cfg") is None


def test_migrate_files_flsun(tmp_path):
    clone, extras, config = klipper_tree(tmp_path, "flsun", "flsun_nfc", "flsun_nfc.cfg",
                                         "flsun/flsun_nfc.cfg")
    write(config / "flsun_nfc_user.cfg", "[flsun_nfc]\ndevice: /dev/ttyUSB0\n")
    result = migrate_files(str(clone), "flsun", [str(extras)], str(config), "flsun_nfc",
                           "flsun_nfc.cfg", "lanetag_klipper.cfg", "flsun/lanetag_klipper.cfg",
                           "flsun_nfc_user", "lanetag_klipper_user")
    assert result["restart"]
    assert read(config / "lanetag_klipper_user.cfg") == "[lanetag_klipper]\ndevice: /dev/ttyUSB0\n"
    assert not os.path.exists(str(config / "flsun_nfc_user.cfg"))
    assert os.readlink(str(config / "lanetag_klipper.cfg")) == str(clone / "flsun" /
                                                                   "lanetag_klipper.cfg")
    assert "[include lanetag_klipper.cfg]" in read(config / "printer.cfg")


# --- settings in an old section -----------------------------------------------

class WrapperConfig(object):
    """Klipper's ConfigWrapper, as far as merge_legacy_sections uses it."""

    def __init__(self, fileconfig, section, accessed):
        self.fileconfig, self.section, self.accessed = fileconfig, section, accessed

    def get_name(self):
        return self.section

    def has_section(self, section):
        return self.fileconfig.has_section(section)

    def getsection(self, section):
        return WrapperConfig(self.fileconfig, section, self.accessed)

    def get_prefix_options(self, prefix):
        return [o for o in self.fileconfig.options(self.section) if o.startswith(prefix)]

    def get(self, option, default=None):
        self.accessed.add((self.section, option))
        if self.fileconfig.has_option(self.section, option):
            return self.fileconfig.get(self.section, option)
        return default


def test_merge_legacy_sections():
    fileconfig = configparser.RawConfigParser()
    fileconfig.read_string("[lanetag_klipper]\nbeep: True\n[ff_nfc]\nbeep: False\nreader: pn532\n")
    accessed = set()
    config = WrapperConfig(fileconfig, "lanetag_klipper", accessed)
    assert merge_legacy_sections(config) == ["reader"]
    assert config.get("reader") == "pn532" and config.get("beep") == "True"
    assert ("ff_nfc", "beep") in accessed and ("ff_nfc", "reader") in accessed


def load_entry(path):
    spec = importlib.util.spec_from_file_location("entry_" + path.replace("/", "_")[:-3],
                                                  os.path.join(REPO, path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_legacy_entry_beside_new_section():
    fileconfig = configparser.RawConfigParser()
    fileconfig.read_string("[lanetag_klipper]\n[ff_nfc]\nreader: pn532\n")
    accessed = set()
    for path in ("ff_nfc.py", "extras/ff_nfc.py", "klipper/ff_nfc.py", "snapmaker_u1/ff_nfc.py"):
        obj = load_entry(path).load_config(WrapperConfig(fileconfig, "ff_nfc", accessed))
        assert not hasattr(obj, "get_status"), path    # not a Moonraker object
    assert ("ff_nfc", "reader") in accessed
    fileconfig.read_string("[flsun_nfc]\nbeep: False\n")
    obj = load_entry("flsun/flsun_nfc.py").load_config(WrapperConfig(fileconfig, "flsun_nfc",
                                                                     accessed))
    assert not hasattr(obj, "get_status")


def test_every_entry_has_its_platform():
    for path, platform in (("lanetag_klipper.py", "zmod"), ("ff_nfc.py", "zmod"),
                           ("extras/lanetag_klipper.py", "kiln"), ("extras/ff_nfc.py", "kiln"),
                           ("klipper/lanetag_klipper.py", "klipper"),
                           ("klipper/ff_nfc.py", "klipper"),
                           ("snapmaker_u1/lanetag_klipper.py", "snapmaker_u1"),
                           ("snapmaker_u1/ff_nfc.py", "snapmaker_u1"),
                           ("flsun/lanetag_klipper.py", "flsun"), ("flsun/flsun_nfc.py", "flsun")):
        assert 'load_config(config, "%s")' % platform in read(os.path.join(REPO, path)), path


def test_legacy_cfgs_keep_old_sections():
    # Old includes load these until the plugin moves the install.
    assert "\n[ff_nfc]\n" in read(os.path.join(REPO, "ff_nfc.cfg"))
    assert "\n[flsun_nfc]\n" in read(os.path.join(REPO, "flsun", "flsun_nfc.cfg"))
    for path in ("lanetag_klipper.cfg", "flsun/lanetag_klipper.cfg",
                 "snapmaker_u1/lanetag_klipper.cfg"):
        assert "\n[lanetag_klipper]\n" in read(os.path.join(REPO, path)), path


# --- the plugin's migration step -------------------------------------------------

class Stub(object):
    pass


def migrate_core(result=None, printing=False, error=None, reboot=None):
    from lanetag.klipper_plugin import LaneTagKlipper
    core = Stub()
    core.calls = []
    core.messages = []

    def migrate():
        core.calls.append("migrate")
        if error:
            raise error
        return result
    core.platform = Stub()
    core.platform.migrate_name = migrate
    core._printing = lambda: printing
    core.gcode = Stub()
    core.gcode.respond_info = core.messages.append
    core.reactor = Stub()
    core.reactor.NEVER = 9e99
    core.reactor.monotonic = lambda: 0.
    core.reactor.register_callback = lambda cb, waketime=0.: core.calls.append("restart")
    core._restart_moonraker = lambda: core.calls.append("moonraker")
    if reboot is not None:
        core.platform.migration_reboot = lambda: reboot
        core.gcode.run_script = lambda script: core.calls.append("run " + script)

        def callback(cb, waketime=0.):
            core.calls.append("callback")
            cb(waketime)
        core.reactor.register_callback = callback
    return core, lambda t=100.: LaneTagKlipper._migrate_name(core, t)


def test_migrate_restarts_once():
    core, run = migrate_core({"restart": True, "moonraker": True, "notes": ["note"]})
    assert run() == core.reactor.NEVER
    assert core.calls == ["migrate", "moonraker", "restart"]
    assert core.migration == ["note"] and "NFC: note" in core.messages


def test_migrate_waits_while_printing_or_busy():
    core, run = migrate_core({"restart": True}, printing=True)
    assert run(100.) == 160. and core.calls == []
    core, run = migrate_core({"retry": 10.})
    assert run(100.) == 110. and core.calls == ["migrate"]


def test_migrate_nothing_to_do_or_failed():
    core, run = migrate_core(None)
    assert run() == core.reactor.NEVER and core.calls == ["migrate"]
    core, run = migrate_core(error=OSError("read-only"))
    assert run() == core.reactor.NEVER and "read-only" in core.migration[0]
    assert "restart" not in core.calls


def test_migrate_reboots_where_the_platform_asks():
    core, run = migrate_core({"restart": True, "moonraker": True}, reboot="REBOOT")
    assert run() == core.reactor.NEVER
    # The reboot restarts Moonraker as well: no separate restart.
    assert core.calls == ["migrate", "callback", "run REBOOT"]
    assert any("rebooting the printer" in m for m in core.messages)


def test_migrate_restarts_when_the_platform_names_no_reboot():
    core, run = migrate_core({"restart": True}, reboot="")
    core.reactor.register_callback = lambda cb, waketime=0.: core.calls.append("restart")
    run()
    assert core.calls == ["migrate", "restart"]


def test_migrate_no_reboot_without_a_restart():
    core, run = migrate_core({"moonraker": True}, reboot="REBOOT")
    run()
    assert core.calls == ["migrate", "moonraker"]


def test_zmod_reboots_only_with_wakeup_level(monkeypatch):
    from lanetag.platforms import zmod
    platform = zmod.ZmodPlatform.__new__(zmod.ZmodPlatform)
    platform.core = Stub()
    platform.core.gcode = Stub()
    platform.core.gcode.ready_gcode_handlers = {"REBOOT": None}
    monkeypatch.setattr(zmod.os.path, "exists", lambda path: path == zmod.WAKEUP_LEVEL)
    assert platform.migration_reboot() == "REBOOT"
    platform.core.gcode.ready_gcode_handlers = {}
    assert platform.migration_reboot() is None
    platform.core.gcode.ready_gcode_handlers = {"REBOOT": None}
    monkeypatch.setattr(zmod.os.path, "exists", lambda path: False)
    assert platform.migration_reboot() is None


# --- the object's old name -------------------------------------------------------

def alias_core(name="lanetag_klipper", taken=None):
    from lanetag.klipper_plugin import LaneTagKlipper
    core = Stub()
    core.name = name
    core.objects = {} if taken is None else {"ff_nfc": taken}
    core.printer = Stub()
    core.printer.lookup_object = lambda n, default=None: core.objects.get(n, default)

    def add_object(n, obj):
        assert n not in core.objects, "Printer object '%s' already created" % n
        core.objects[n] = obj
    core.printer.add_object = add_object
    return core, lambda: LaneTagKlipper._add_old_object_name(core)


def test_object_also_answers_as_ff_nfc():
    core, run = alias_core()
    run()
    assert core.objects["ff_nfc"] is core


def test_old_name_left_to_an_ff_nfc_section():
    settings = object()
    core, run = alias_core(taken=settings)
    run()
    assert core.objects["ff_nfc"] is settings


def test_no_alias_while_running_under_the_old_name():
    core, run = alias_core(name="ff_nfc")
    run()
    assert core.objects == {}

"""Zmod (Flashforge AD5X, Creator 5 Pro): slots come from Zmod's zmod_color
object and are set with CHANGE_ZCOLOR, or through the AFC panel's
SET_SPOOL_ID when the spool is in Spoolman: Zmod's own (zmod_afc, Zmod
1.7.5 and later) while it is on, or the older zmod_afclite plugin.

After a filament insert Zmod runs RUN_ZCOLOR SLOT=<n> HIDE=1, a popup to
pick the slot's color and material; it is wrapped so slots just set from a
tag skip it, and so an insert while the tag's prompt is open answers it."""

import json
import logging
import os
import re
import urllib.request

from .. import rename
from ..camera import DEFAULT_CHROOT
from ..lane_data import LaneData
from ..names import NAME
from ..print_options import AUTO_PA, file_print_options, parse_tool_map
from ..spoolman import card_uids, is_bound
from ..tag import normalize_color

LOGGER = logging.getLogger("lanetag_klipper")
SLOTS_PER_IFS = 4
UNSET_MATERIALS = ("NONE", "N/A", "?", "")
SPOOL_VARIABLE = "lanetag_slot%d_spool"
# Its name up to v0.11 (names.py), still read.
LEGACY_SPOOL_VARIABLE = "ff_nfc_slot%d_spool"
# Both camera streamers Zmod uses (ustreamer on the AD5X, mjpg-streamer on
# the Creator 5) answer mjpg-streamer's snapshot URL.
QR_URL = "http://127.0.0.1:8080/?action=snapshot"
QR_WIDTH = 1024
# The [lanetag_klipper] options only this platform reads.
OPTIONS = ("skip_zmod_color_prompt", "skip_zmod_color_window", "qr_chroot")


def resolve_material(material, valid_types):
    """Zmod material type for a tag's or Spoolman's material: exact match,
    then the base without filler or modifiers, then the same fallbacks
    zmod_afclite and SpoolSync use (ASA -> ABS, PLA blends -> PLA)."""
    material = str(material or "").strip().upper()
    valid = [str(t).upper() for t in valid_types if str(t).upper() not in UNSET_MATERIALS]
    if not valid:
        return material or None
    candidates = [material, material.split("-")[0], material.split(" ")[0]]
    for candidate in candidates:
        if candidate in valid:
            return candidate
    if material.startswith("ASA"):
        fallback = "ABS"
    elif material in ("COPE", "CPE") or "PLA" in material:
        fallback = "PLA"
    elif material.startswith(("PCTG", "PET")):
        fallback = "PETG"
    else:
        return None
    return fallback if fallback in valid else None


def nearest_palette_color(color, palette):
    """Closest palette entry by the "redmean" weighted RGB distance."""
    def rgb(value):
        return [int(value[i:i + 2], 16) for i in (0, 2, 4)]

    def distance(entry):
        (r1, g1, b1), (r2, g2, b2) = rgb(color), rgb(entry)
        mean = (r1 + r2) / 2
        return ((2 + mean / 256) * (r1 - r2) ** 2 + 4 * (g1 - g2) ** 2
                + (2 + (255 - mean) / 256) * (b1 - b2) ** 2)

    return min(palette, key=distance)


ZMOD_EXTRAS = ("/usr/prog/klipper/klippy/extras", "/usr/data/zmod/klipper/klippy/extras")
# The Creator 5's stock klippy.py runs this after every Klipper restart, and
# there it blocks on /dev/ttyS7, leaving Klipper disconnected until it is
# killed. The AD5X's klippy.py doesn't run it (and has no such file).
WAKEUP_LEVEL = "/usr/prog/bin/wakeup_level"
OLD_FOLDER = "ff_nfc"
# Update entry names before: ff_nfc up to v0.9.0 and in v0.11, lanetag-klipper
# in v0.9.1 to v0.10.x.
OLD_ENTRIES = ("ff_nfc", "lanetag-klipper")


def plugin_include(text):
    """plugins.cfg: Zmod's include of the old folder's ff_nfc.cfg becomes
    the new folder's lanetag_klipper.cfg. Returns (text, count)."""
    return re.subn(r"^(\s*\[include\s+plugins/)" + OLD_FOLDER + r"/((?:[^/\]\s]+/)?)"
                   + OLD_FOLDER + r"\.cfg(\s*\])",
                   lambda m: m.group(1) + NAME + "/" + m.group(2) + NAME + ".cfg" + m.group(3),
                   text, flags=re.M)


def migrate_zmod(plugin_dir, extras_dirs):
    """Moves a Zmod install from plugins/ff_nfc to plugins/lanetag_klipper:
    Zmod names the folder, the update entry and the included <name>.cfg
    alike (plugins.sh), so all three move, with the extras links and
    [ff_nfc] in user.cfg. Run as root by Klipper; returns rename.result."""
    plugins = os.path.dirname(plugin_dir)
    mod_data = os.path.dirname(plugins)
    old_dir = os.path.join(plugins, OLD_FOLDER)
    new_dir = os.path.join(plugins, NAME)
    changed = []
    if os.path.basename(plugin_dir) == OLD_FOLDER:
        if os.path.exists(new_dir):
            return rename.result([], ["%s and %s both exist: delete the one not in use"
                                      " (DISABLE_PLUGIN name=ff_nfc)" % (old_dir, new_dir)])
        os.rename(plugin_dir, new_dir)
        LOGGER.info("lanetag_klipper: moved %s to %s", old_dir, new_dir)
        changed.append(new_dir)
    elif os.path.basename(plugin_dir) != NAME:
        return None     # a clone with a folder name of its own: left alone
    if rename.rewrite_file(os.path.join(mod_data, "plugins.cfg"), plugin_include):
        changed.append("plugins.cfg")
    moonraker = False
    for conf in (os.path.join(mod_data, "user.moonraker.conf"),
                 os.path.join(mod_data, "extra_plugins.moonraker.conf"),
                 os.path.join(os.path.dirname(mod_data), "moonraker.conf")):
        if rename.rewrite_file(conf, lambda t: rename.rename_update_entry(
                t, OLD_ENTRIES, OLD_FOLDER, NAME)):
            moonraker = True
            changed.append(conf)
    if rename.rewrite_file(os.path.join(mod_data, "user.cfg"),
                           lambda t: rename.rename_sections(t, OLD_FOLDER)):
        changed.append("user.cfg")
    for extras in extras_dirs:
        if not extras or not os.path.isdir(extras):
            continue
        if rename.link(os.path.join(new_dir, NAME + ".py"), os.path.join(extras, NAME + ".py"),
                       (old_dir,)):
            changed.append(extras)
        if rename.unlink_into(os.path.join(extras, OLD_FOLDER + ".py"), (old_dir, new_dir)):
            changed.append(extras)
    return rename.result(changed, moonraker=moonraker)


class ZmodPlatform(object):
    name = "zmod"
    lane_data_class = LaneData
    qr_url = QR_URL
    qr_width = QR_WIDTH

    def __init__(self, core, config):
        self.core = core
        self.printer = core.printer
        self.skip_zmod_prompt = config.getboolean("skip_zmod_color_prompt", True)
        self.skip_window = config.getfloat("skip_zmod_color_window", 300., minval=0.)
        self.qr_chroot = config.get("qr_chroot", DEFAULT_CHROOT)
        self.zmod_color = None
        self._assigned = {}          # slot -> reactor time of the NFC assignment
        self._zmod_run_zcolor = None
        self._pa = None              # pressure advance recorder (pa_hooks)
        self._set_pa_advance = None
        self._zsdcard_print_file = None
        self._t_test_pa = None
        self._passing = False        # our own rebuilt print start runs the original
        self._calibrating = False    # NFC_PA_CALIBRATE runs _T_TEST_PA
        self._testing = False        # inside _T_TEST_PA: its sweep sets test values
        self._auto_pa = None         # "missing": this print's Auto PA skips stored heads
        self._t_prepare = None
        self._purge_heads = []       # heads whose Auto PA was skipped, purged before the start head
        self.print_setup = False

    def migrate_name(self):
        from ..klipper_plugin import PLUGIN_DIR
        return migrate_zmod(PLUGIN_DIR, ZMOD_EXTRAS + (rename.running_extras_dir(),))

    def migration_reboot(self):
        """After the move: on a Creator 5 a Klipper restart hangs on
        wakeup_level, so Zmod's REBOOT macro reboots the printer instead.
        None (a Klipper restart) elsewhere."""
        if os.path.exists(WAKEUP_LEVEL) and "REBOOT" in self.core.gcode.ready_gcode_handlers:
            return "REBOOT"
        return None

    def connect(self):
        gcode = self.core.gcode
        if self.skip_zmod_prompt and "RUN_ZCOLOR" in gcode.ready_gcode_handlers:
            self._zmod_run_zcolor = gcode.register_command("RUN_ZCOLOR", None)
            gcode.register_command(
                "RUN_ZCOLOR", self.cmd_RUN_ZCOLOR,
                desc="Zmod slot color popup (skipped for slots set by a tag)")

    def cmd_RUN_ZCOLOR(self, gcmd):
        core = self.core
        if gcmd.get_int("HIDE", 0) == 1:
            slot = gcmd.get_int("SLOT", 0)
            # The tag's prompt is still open: the inserted slot is its answer.
            if core.pending is not None and slot in self.slots()["slots"]:
                scan = core.pending
                core._close_prompt()
                core._assign(scan, slot, gcmd.respond_info)
                self._assigned.pop(slot, None)   # this was the popup to skip
                return
            assigned = self._assigned.pop(slot, None)
            if assigned is not None and core.reactor.monotonic() - assigned <= self.skip_window:
                gcmd.respond_info("NFC: slot %d was set from its tag; skipping the color selection" % slot)
                return
        self._zmod_run_zcolor(gcmd)

    def ready(self):
        self.zmod_color = self.printer.lookup_object("zmod_color", None)

    def slots(self):
        """{"toolchanger", "current", "valid_types", "palette", "presence",
        "slots": {n: {"material", "color", "loaded"}}} from zmod_color."""
        info = {"toolchanger": False, "current": 0, "valid_types": [], "palette": [],
                "presence": False, "slots": {}}
        if self.zmod_color is None:
            info["slots"] = {1: {"material": "", "color": "", "loaded": False}}
            return info
        status = self.zmod_color.get_status(self.core.reactor.monotonic())
        info["toolchanger"] = int(status.get("total_tools", 1) or 1) > 1
        count = max(1, int(status.get("color_limit", SLOTS_PER_IFS) or SLOTS_PER_IFS))
        if not self._multi_ifs():
            count = min(count, SLOTS_PER_IFS)
        if info["toolchanger"]:
            info["current"] = max(int(status.get("active_tool_id", -1)), -1) + 1
        else:
            info["current"] = int(status.get("channel", 0) or 0)
        info["valid_types"] = list(status.get("valid_types") or [])
        info["palette"] = [str(p).replace("#", "").upper() for p in status.get("palette") or []
                           if len(str(p).replace("#", "")) == 6]
        presence = info["toolchanger"] or not status.get("display")
        if "filament_known" in status:
            presence = info["toolchanger"] or bool(status["filament_known"])
        info["presence"] = presence
        by_id = {}
        for slot in status.get("slots") or []:
            try:
                by_id[int(slot.get("ID"))] = slot
            except (TypeError, ValueError):
                continue
        for n in range(1, count + 1):
            slot = by_id.get(n, {})
            info["slots"][n] = {
                "material": str(slot.get("Material", "") or ""),
                "color": str(slot.get("HEX", "") or "").replace("#", "").upper()[:6],
                "loaded": bool(slot.get("hasFilament")),
            }
        return info

    def _multi_ifs(self):
        """More than one IFS behind the printer's IFS link: an IFS Jacker
        (ninjamida's ifs_jacker plugin) or a LaneTag Hub (zmod_afc_full with
        ifs_port set). Then color_limit can go past 4 slots."""
        if self.printer.lookup_object("ifs_jacker", None) is not None:
            return True
        afc_full = self.printer.lookup_object("zmod_afc_full", None)
        if afc_full is None:
            return False
        try:
            status = afc_full.get_status(self.core.reactor.monotonic())
        except Exception:
            return False
        return bool(status.get("ifs_port"))

    def slot_label(self, slots, n):
        return ("T%d" % (n - 1)) if slots["toolchanger"] else ("Slot %d" % n)

    def slot_word(self, slots):
        return "toolhead" if slots["toolchanger"] else "IFS slot"

    def lane_name(self, slots, n):
        """zmod_afclite names its lanes E0..; Zmod's AFC panel, full AFC and
        zmod_color lane1.."""
        if self.printer.lookup_object("zmod_afclite", None) is not None:
            return "E%d" % (n - 1)
        return "lane%d" % n

    def assign(self, scan, slot_number, slots, label, respond, run_gcode):
        core = self.core
        # Zmod's own color popup for this slot's next insert is skipped.
        self._assigned[slot_number] = core.reactor.monotonic()
        spool = scan.spool
        afclite = self.printer.lookup_object("zmod_afclite", None)
        # Zmod's own AFC panel (zmod_afc, Zmod 1.7.5 and later), while it is
        # turned on (SAVE_ZMOD_DATA AFC=1).
        afc = self.printer.lookup_object("zmod_afc", None)
        builtin_afc = afclite is None and getattr(afc, "enabled", False) is True
        if spool is not None and (afclite is not None or builtin_afc):
            # The AFC panel tracks per-lane spools, writes the spool's color
            # and material into Zmod and keeps Moonraker's active spool on
            # the loaded lane.
            if afclite is not None:
                cmd = "SET_SPOOL_ID LANE=E%d SPOOL_ID=%d" % (slot_number - 1, spool["id"])
                if core.bind_card_uid and scan.uid and scan.uid not in card_uids(spool):
                    cmd += " CARD_UID=%s" % scan.uid
                run_gcode(cmd)
                # zmod_afclite only writes card_uids; Spoolman's own tag list
                # is linked here.
                if core.bind_card_uid and scan.uid and core.spoolman is not None:
                    core._in_background(core.spoolman.link_tag, spool, scan.uid, scan.tag_format)
            else:
                run_gcode("SET_SPOOL_ID LANE=lane%d SPOOL_ID=%d" % (slot_number, spool["id"]))
                # zmod_afc's CARD_UID only looks a tag up, so the tag is
                # bound to the spool here.
                if core.bind_card_uid and scan.uid and not is_bound(spool, scan.uid):
                    core._in_background(core.spoolman.bind_uid, spool, scan.uid, scan.tag_format)
            respond("NFC: %s is now Spoolman spool %d (%s)" % (label, spool["id"], scan.title()))
            self.write_lane_data(scan, slot_number,
                                 resolve_material(scan.material(), slots["valid_types"]),
                                 normalize_color(scan.color()), slots["palette"])
            return

        material = resolve_material(scan.material(), slots["valid_types"])
        current = slots["slots"][slot_number]
        if material is None:
            material = current["material"] if current["material"].upper() not in UNSET_MATERIALS else None
            respond("NFC: %r is not a material this printer knows; %s keeps %s"
                    % (scan.material(), label, material or "its material"))
        color = normalize_color(scan.color()) or current["color"] or "FFFFFF"
        # Zmod only stores its palette colors; lane_data (OrcaSlicer,
        # HelixScreen) gets the spool's own color.
        zmod_color = color
        if slots["palette"] and color not in slots["palette"]:
            zmod_color = nearest_palette_color(color, slots["palette"])
            respond("NFC: #%s is stored as the closest palette color #%s" % (color, zmod_color))
        if self.zmod_color is not None and material:
            # SILENT=1 keeps Zmod from opening its color picker.
            run_gcode("CHANGE_ZCOLOR SLOT=%d HEX=%s TYPE=%s SILENT=1"
                      % (slot_number, zmod_color, material))
        self.write_lane_data(scan, slot_number, material, color, slots["palette"])
        if spool is not None:
            if self.printer.lookup_object("save_variables", None) is not None:
                run_gcode("SAVE_VARIABLE VARIABLE=%s VALUE=%d"
                          % (SPOOL_VARIABLE % slot_number, spool["id"]))
            if slots["current"] in (0, slot_number) or len(slots["slots"]) == 1:
                core._set_active_spool(spool["id"])
            if core.bind_card_uid and scan.uid and not is_bound(spool, scan.uid):
                core._in_background(core.spoolman.bind_uid, spool, scan.uid, scan.tag_format)
            respond("NFC: %s is now %s (Spoolman spool %d)" % (label, scan.title(), spool["id"]))
        else:
            respond("NFC: %s is now %s #%s" % (label, material or "?", zmod_color))

    def pa_slot_head(self, slot_number):
        """The head a slot feeds: its own head on the Creator 5, the one head on an AD5X."""
        return slot_number - 1 if self._toolchanger() else 0

    def lane_data_producer(self):
        """Who writes lane_data here: AFC (full AFC); zmod_afcplus while
        HelixScreen runs (helix = 1); else Zmod's own slot mirror
        (zmod_color, [zmod_color] orca_lanes). With HelixScreen and no
        zmod_afcplus nothing does, and LaneTag for Klipper fills the gap."""
        # Zmod's AFC panel (zmod_afc) registers an AFC object of its own; it
        # is the real AFC only with full AFC ([AFC] in the config).
        zmod_afc = self.printer.lookup_object("zmod_afc", None)
        if (self.printer.lookup_object("AFC", None) is not None
                and (zmod_afc is None or getattr(zmod_afc, "full", False) is True)):
            return "AFC"
        save_variables = self.printer.lookup_object("save_variables", None)
        variables = getattr(save_variables, "allVariables", None) or {}
        if variables.get("helix", 0) == 1:
            afcplus = self.printer.lookup_object("zmod_afcplus", None)
            if getattr(afcplus, "lane_data", None) is not None:
                return "zmod_afcplus"
            return None
        if getattr(self.zmod_color, "orca_lanes", False):
            return "Zmod"
        return None

    def write_lane_data(self, scan, slot_number, material, color, palette=None):
        info = self.core._lane_info(scan, material, color)
        if color and palette:
            # The palette color Zmod gets for this one (zmod_afclite snaps
            # the same way), so its lane_data mirror keeps the exact color.
            info["zmod_color"] = color if color in palette else nearest_palette_color(color, palette)
        self.core._write_lane_data(slot_number, info)

    def status_lines(self):
        return []

    def qr_args(self):
        return ["--chroot", self.qr_chroot]

    # Pressure advance -------------------------------------------------------
    #
    # With Auto PA on, the Creator 5's firmware measures the heads before a
    # print and sends SET_PA_ADVANCE ENABLE=1 T0=<pa> ... T3=<pa> (99: head
    # not measured). The values stay inside its virtual_sdcard; this wrapper
    # passes the command on and records each measured head.

    def _toolchanger(self):
        if self.zmod_color is None:
            return False
        try:
            status = self.zmod_color.get_status(self.core.reactor.monotonic())
            return int(status.get("total_tools", 1) or 1) > 1
        except Exception:
            return False

    def pa_default_key(self):
        return "c5" if self._toolchanger() else "ad5x"

    def pa_default_name(self):
        return "Creator 5" if self._toolchanger() else "AD5X"

    def pa_hooks(self, recorder):
        self._pa = recorder
        gcode = self.core.gcode
        # Wrapped whatever pa_record is: record() checks it, so NFC_PA_SETUP can turn it on.
        if "SET_PA_ADVANCE" not in gcode.ready_gcode_handlers:
            return
        self._set_pa_advance = gcode.register_command("SET_PA_ADVANCE", None)
        gcode.register_command("SET_PA_ADVANCE", self.cmd_SET_PA_ADVANCE,
                               desc="Auto PA results; LaneTag for Klipper keeps them in Spoolman")

    def pa_heads(self):
        return list(range(SLOTS_PER_IFS)) if self._toolchanger() else [0]

    def pa_measures(self):
        """The Creator 5 measures pressure advance (Auto PA); the AD5X doesn't."""
        return self._toolchanger()

    def pa_head_spool(self, head):
        """The spool feeding head: on the Creator 5 the one in its lane, on
        an AD5X the IFS slot loaded now. Zmod's AFC panel (afc_spool_lane<n>)
        first, else the one LaneTag for Klipper assigned (lanetag_slot<n>_spool, ff_nfc_slot<n>_spool before v0.12)."""
        if self._toolchanger():
            slot = head + 1
        else:
            try:
                slot = int(self.slots().get("current") or 0)
            except (TypeError, ValueError):
                slot = 0
            if slot < 1:
                return None
        save_variables = self.printer.lookup_object("save_variables", None)
        variables = getattr(save_variables, "allVariables", None) or {}
        for name in ("afc_spool_lane%d", SPOOL_VARIABLE, LEGACY_SPOOL_VARIABLE):
            try:
                spool = int(variables.get(name % slot) or 0)
            except (TypeError, ValueError):
                spool = 0
            if spool > 0:
                return spool
        return None

    def pa_active_head(self):
        """Creator 5: the head picked now (Zmod's zmod_color.active_tool_id). Klipper's toolhead
        keeps [extruder] for every head, so a SET_PRESSURE_ADVANCE without EXTRUDER (the
        firmware's Auto PA rewrite, a slicer line) is for this head. None: no head picked, or
        an AD5X (one head)."""
        if not self._toolchanger():
            return None
        try:
            status = self.zmod_color.get_status(self.core.reactor.monotonic())
            head = int(status.get("active_tool_id", -1))
        except Exception:
            return None
        return head if 0 <= head < SLOTS_PER_IFS else None

    def pa_extruder_name(self, head):
        """The Klipper extruder that sets head's pressure advance now: on the Creator 5
        [extruder], and only while head is the picked one (None: not now)."""
        if not self._toolchanger():
            return "extruder" if head == 0 else "extruder%d" % head
        return "extruder" if self.pa_active_head() == head else None

    def pa_auto_value(self, head):
        """The value Auto PA measured for head in this print (the firmware
        then rewrites every SET_PRESSURE_ADVANCE line to it), else None."""
        sdcard = self.printer.lookup_object("virtual_sdcard", None)
        if getattr(sdcard, "pa_enable", 0) != 1:
            return None
        value = getattr(sdcard, "pa_value_t%d" % head, None)
        if isinstance(value, (int, float)) and 0. < value <= 10.:
            return float(value)
        return None

    def pa_calibrate_head(self, gcmd, head):
        """NFC_PA_CALIBRATE on the Creator 5: Zmod's own Auto PA test (_T_TEST_PA, the one a
        print start runs) loads the head and measures it over the purge bin, nothing on the
        bed. Its result goes to zmod_color.physical_pa, which a print's Auto PA also uses:
        the value from before is put back afterwards."""
        zmod_color = self.zmod_color
        if not self._toolchanger() or zmod_color is None or not hasattr(zmod_color, "physical_pa")                 or "_T_TEST_PA" not in self.core.gcode.ready_gcode_handlers:
            raise gcmd.error("NFC: PA calibration needs a Creator 5 with Zmod's _T_TEST_PA")
        gcode = self.core.gcode
        toolhead = self.printer.lookup_object("toolhead")
        homed = str(toolhead.get_status(self.core.reactor.monotonic()).get("homed_axes", "")).lower()
        if not all(axis in homed for axis in "xyz"):
            gcode.run_script_from_command("G28")
        before = zmod_color.physical_pa[head]
        zmod_color.physical_pa[head] = 99.0   # 99: not measured, so SAVE=1 measures
        self._calibrating = True
        try:
            gcode.run_script_from_command("_T_TEST_PA T_FIZ=%d SAVE=1" % head)
            value = zmod_color.physical_pa[head]
        finally:
            self._calibrating = False
            zmod_color.physical_pa[head] = before
            try:
                gcode.run_script_from_command("M104 T%d S0" % head)
            except Exception as exc:
                LOGGER.info("lanetag_klipper: T%d heater not turned off: %s", head, exc)
        return float(value) if isinstance(value, (int, float)) and 0. < value < 10. else None

    def pa_calibrate_done(self, heads):
        """After NFC_PA_CALIBRATE: put the last head back in its dock (as Zmod's TEST_PA does)."""
        try:
            self.core.gcode.run_script_from_command("_T_OUT")
        except Exception as exc:
            LOGGER.info("lanetag_klipper: _T_OUT after PA calibration: %s", exc)

    # Print start: the file's "; lanetag_*" options ----------------------------
    #
    # Every print start on Zmod without the stock screen reaches Klipper as
    # _ZSDCARD_PRINT_FILE FILENAME=... [PLATE=n] [SILENT=1 AUTO_ASSIGN=0 T0=<slot> ...]:
    # from Moonraker (OrcaSlicer's Moonraker host type, Fluidd, Mainsail) and from
    # Zmod's orca_ff service (OrcaSlicer's Flashforge host type uploads through it).
    # It saves print_leveling / print_autopa and runs SET_ZCOLOR, then PRINT_ZCOLOR,
    # which runs _T_TEST_PA for each used head when Auto PA is on. With Auto PA off and
    # the Zmod variable purge_all_extruders set, PRINT_ZCOLOR purges every used head but
    # the start head instead (_T_PREPARE T=<head> FULL=1); then always _T_PREPARE
    # T=<start head> FULL=0. A head whose test LaneTag skips ("missing") would get neither.

    def print_hooks(self, recorder):
        """klippy:ready (Creator 5, AD5X): wrap _ZSDCARD_PRINT_FILE to apply the file's tool
        map, bed leveling, timelapse and Auto PA choice; on the Creator 5 also _T_TEST_PA so a
        print's Auto PA skips heads whose spool already has a value (lanetag_auto_pa /
        pa_auto_calibrate "missing")."""
        self._pa = recorder
        gcode = self.core.gcode
        if self.zmod_color is None:
            return
        if "_ZSDCARD_PRINT_FILE" in gcode.ready_gcode_handlers:
            self._zsdcard_print_file = gcode.register_command("_ZSDCARD_PRINT_FILE", None)
            gcode.register_command("_ZSDCARD_PRINT_FILE", self.cmd_ZSDCARD_PRINT_FILE,
                                   desc="Start a print; LaneTag for Klipper first applies the file's"
                                        " tool map and print options")
            self.print_setup = True
        if self._toolchanger() and "_T_TEST_PA" in gcode.ready_gcode_handlers \
                and hasattr(self.zmod_color, "physical_pa"):
            self._t_test_pa = gcode.register_command("_T_TEST_PA", None)
            gcode.register_command("_T_TEST_PA", self.cmd_T_TEST_PA,
                                   desc="Zmod Auto PA for a head; LaneTag for Klipper uses the"
                                        " spool's stored value instead when asked to")
            if "_T_PREPARE" in gcode.ready_gcode_handlers:
                self._t_prepare = gcode.register_command("_T_PREPARE", None)
                gcode.register_command("_T_PREPARE", self.cmd_T_PREPARE,
                                       desc="Zmod head preparation; LaneTag for Klipper first purges"
                                            " the heads whose Auto PA it skipped")

    def cmd_ZSDCARD_PRINT_FILE(self, gcmd):
        """Nothing here may stop the print: a failed setup starts it as Zmod would."""
        if self._passing:
            self._zsdcard_print_file(gcmd)
            return
        line = None
        try:
            line = self._print_setup(gcmd)
        except Exception:
            LOGGER.exception("lanetag_klipper: print setup skipped")
        if line is None:
            self._zsdcard_print_file(gcmd)
            return
        self._passing = True
        try:
            self.core.gcode.run_script_from_command(line)
        finally:
            self._passing = False

    def _print_setup(self, gcmd):
        """Apply the file's options; returns the print start to run instead (with the
        file's tool map), else None."""
        self._auto_pa = None
        self._purge_heads = []
        params = gcmd.get_command_parameters()
        name = str(params.get("FILENAME", "")).strip().strip('"').lstrip("/")
        sdcard = self.printer.lookup_object("virtual_sdcard", None)
        if not name or sdcard is None:
            return None
        try:
            plate = int(params.get("PLATE", 1) or 1)
        except ValueError:
            plate = 1
        self.print_plate = plate  # for runout.py: the plate whose "; lanetag_runout" applies
        # print_setup off: the file's "; lanetag_*" lines are ignored (pa_auto_calibrate still counts)
        options = file_print_options(os.path.join(sdcard.sdcard_dirname, name), plate) \
            if self._pa is None or self._pa.print_setup else {}
        gcode = self.core.gcode
        # A sender that passes its own slots (OrcaSlicer's Flashforge send dialog through Zmod's
        # orca_ff, or any print start with T<n>=) made its choices in its own window: its slots,
        # bed leveling and Auto PA on/off stand. The file still adds timelapse and "missing".
        sender_chose = any(key[:1] == "T" and key[1:].isdigit() for key in params)
        if sender_chose and options:
            gcode.respond_info("Print setup: slots, bed leveling and Auto PA as the sender chose")
        if self._pa is not None:
            self._pa.set_print(os.path.join(sdcard.sdcard_dirname, name), plate,
                               self._tool_heads(params, options, sender_chose), guess=False)
        if not sender_chose and options.get("bed_level") in ("0", "1"):
            gcode.run_script_from_command("SAVE_VARIABLE VARIABLE=print_leveling VALUE=%s" % options["bed_level"])
            gcode.respond_info("Print setup: bed leveling %s" % ("on" if options["bed_level"] == "1" else "off"))
        mode = options.get("auto_pa")
        if mode in AUTO_PA and not sender_chose:
            gcode.run_script_from_command("SAVE_VARIABLE VARIABLE=print_autopa VALUE=%d" % (mode != "off"))
            gcode.respond_info("Print setup: Auto PA %s" % mode)
        elif mode not in AUTO_PA and self._pa is not None and self._pa.auto_calibrate != "off":
            mode = self._pa.auto_calibrate
        if options.get("timelapse") in ("0", "1"):
            self._set_timelapse(options["timelapse"] == "1", gcode)
        if mode == "missing" and self._pa is not None and self._t_test_pa is not None \
                and self._variable("print_autopa") == 1:
            self._auto_pa = "missing"
            self._pa.refresh_heads(self.pa_heads())
        tool_map = parse_tool_map(options.get("map"), SLOTS_PER_IFS)
        if not tool_map or sender_chose:
            return None
        # The map's lane n-1 is Zmod's slot n: a head on the Creator 5, an IFS slot on the AD5X.
        where = "head" if self._toolchanger() else "slot"
        slots = {}
        for tool, head in sorted(tool_map.items()):
            slots[tool] = str(head + 1)
            gcode.respond_info("Print setup: T%d prints from %s %d" % (tool, where, head + 1))
        line = '_ZSDCARD_PRINT_FILE FILENAME="%s"' % name.replace('"', '\\"')
        if "PLATE" in params:
            line += " PLATE=%d" % plate
        line += " SILENT=1 AUTO_ASSIGN=0"
        line += "".join(" T%d=%s" % (tool, slots[tool]) for tool in sorted(slots))
        return line

    # Zmod may pick the slots itself: a print's tool n is not known to print on head n.
    pa_guess_tools = False

    def _tool_heads(self, params, options, sender_chose):
        """{slicer tool: head} of a Creator 5 print: the sender's T<n>=<slot>, else the file's
        tool map; None when Zmod picks the slots itself (or on an AD5X: one head)."""
        if not self._toolchanger():
            return None
        if sender_chose:
            found = {}
            for key, value in params.items():
                if key[:1] == "T" and key[1:].isdigit():
                    try:
                        slot = int(str(value).strip().strip('"'))
                    except ValueError:
                        continue
                    if 1 <= slot <= SLOTS_PER_IFS:
                        found[int(key[1:])] = slot - 1
            return found or None
        return parse_tool_map(options.get("map"), SLOTS_PER_IFS) or None

    def _variable(self, name):
        save_variables = self.printer.lookup_object("save_variables", None)
        variables = getattr(save_variables, "allVariables", None) or {}
        try:
            return int(variables.get(name, 0) or 0)
        except (TypeError, ValueError):
            return 0

    def _set_timelapse(self, enable, gcode):
        """Moonraker's timelapse setting decides whether frames are taken: set it there (it
        stays set, as in Fluidd's or Mainsail's timelapse settings)."""
        if self.printer.lookup_object("gcode_macro _SET_TIMELAPSE_SETUP", None) is None:
            gcode.respond_info("Print setup: no timelapse plugin, timelapse choice skipped")
            return
        url = getattr(self.core, "moonraker_url", "http://127.0.0.1:7125").rstrip("/")
        body = json.dumps({"enabled": bool(enable)}).encode("utf-8")

        def run():
            request = urllib.request.Request(url + "/machine/timelapse/settings", data=body,
                                             headers={"Content-Type": "application/json"})
            try:
                urllib.request.urlopen(request, timeout=10).read()
            except Exception as exc:
                LOGGER.warning("lanetag_klipper: timelapse setting not changed: %s", exc)
        self.core._in_background(run)
        gcode.respond_info("Print setup: timelapse %s" % ("on" if enable else "off"))

    def cmd_T_TEST_PA(self, gcmd):
        """In a print start with Auto PA "missing": a head whose spool has a stored value
        gets it as its measured value (Zmod then skips the test and uses it)."""
        zmod_color = self.zmod_color
        head = gcmd.get_int("T_FIZ", -1)
        if self._auto_pa == "missing" and not self._calibrating and gcmd.get_int("SAVE", 1) == 1 \
                and 0 <= head < len(zmod_color.physical_pa) and zmod_color.physical_pa[head] == 99.0:
            measure, skip = self._pa.calibration_plan([head], "missing")
            if head in skip:
                zmod_color.physical_pa[head] = float(self._pa.head_value(head))
                gcmd.respond_info("PA T%d: no auto PA, %s" % (head, skip[head]))
                if self._t_prepare is not None and self._variable("purge_all_extruders") != 0 \
                        and head not in self._purge_heads:
                    self._purge_heads.append(head)  # the purge Zmod does with Auto PA off
                return
            gcmd.respond_info("PA T%d: auto PA runs (%s)" % (head, measure.get(head, "")))
        self._testing = True
        try:
            self._t_test_pa(gcmd)
        finally:
            self._testing = False

    def pa_testing(self):
        """True while Zmod's Auto PA test (_T_TEST_PA) runs: its SET_PRESSURE_ADVANCE lines are
        test values for the head being measured, before any head is picked, so they go through
        unchanged (no override, no "PA T0" line, not the slicer value)."""
        return self._testing

    def cmd_T_PREPARE(self, gcmd):
        """The start head's preparation (FULL=0) of a print whose Auto PA LaneTag skipped for
        some heads: purge those first (all but the start head), as Zmod does with Auto PA off
        and purge_all_extruders set."""
        heads, self._purge_heads = self._purge_heads, []
        if heads and gcmd.get_int("FULL", 1) == 0:
            start = gcmd.get_int("T", 0)
            bed = gcmd.get("BED_TEMP", None)
            for head in heads:
                if head != start:
                    gcmd.respond_info("PA T%d: no auto PA, purging the head as Zmod would" % head)
                    self.core.gcode.run_script_from_command(
                        "_T_PREPARE T=%d%s FULL=1" % (head, " BED_TEMP=%s" % bed if bed else ""))
        self._t_prepare(gcmd)

    def cmd_SET_PA_ADVANCE(self, gcmd):
        self._set_pa_advance(gcmd)
        if gcmd.get_int("ENABLE", 0) != 1:
            return
        for head in range(SLOTS_PER_IFS):
            try:
                value = float(gcmd.get("T%d" % head, ""))
            except ValueError:
                continue
            if 0. < value < 10.:
                self._pa.record(head, value, self.pa_head_spool(head))

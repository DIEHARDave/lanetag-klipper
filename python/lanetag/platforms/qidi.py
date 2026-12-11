"""Qidi printers on Valve Oil (Max 3, Max 4, Plus4, ...): the klipper
platform (one toolhead) whose on-printer spool is slot 16 of the QIDI Box.

A scan writes slot 16's filament ID and color (SAVE_VARIABLE
filament_slot16 / color_slot16), which the stock touchscreen's Load flow
follows, and binds the Spoolman spool: through Valve Oil's vo_spoolman
(VO_SPOOLMAN_SLOT) when the printer has it, else Moonraker's active
spool. The QIDI filament ID comes from the spool's qidi_filament_id extra
field in Spoolman, else from QIDI's filament catalog (the entry for the
spool's vendor and material, else the catalog's Generic entry for the
material); when nothing matches, the scan warns and slot 16 keeps its
filament.

USB readers: like the klipper platform, the reader search never probes a
Klipper MCU."""

import json
import logging
import re

from ..spoolman import is_bound
from ..tag import normalize_color
from .klipper import KlipperPlatform

# The [lanetag_klipper] options only this platform reads.
OPTIONS = ("filament_db",)
SLOT = 16
# QIDI's catalog of loadable filaments: display name -> entry with type,
# filament_id and filament_vendor ("QIDI" | "Generic").
FILAMENT_DB = "/home/qidi/QIDI_Client/resource/filament_config/filament-0.4.json"

LOGGER = logging.getLogger("lanetag_klipper")


def generic_materials(material):
    """Catalog materials to try for a decorated one, longest first
    ("PLA SILK" -> PLA SILK, PLA)."""
    words = [w for w in re.split(r"[\s+]+", (material or "").upper()) if w]
    while words:
        yield " ".join(words)
        words = words[:-1]


class QidiPlatform(KlipperPlatform):
    name = "qidi"

    def __init__(self, core, config):
        KlipperPlatform.__init__(self, core, config)
        self.sensor_name = config.get("filament_sensor", "filament_switch_sensor")
        self.filament_db = config.get("filament_db", FILAMENT_DB)
        self._catalog = None
        self.filament_id = None      # last ID written to slot 16

    def catalog(self):
        """QIDI's filament catalog, {} when it cannot be read."""
        if self._catalog is None:
            try:
                with open(self.filament_db) as handle:
                    self._catalog = json.load(handle)
            except (OSError, ValueError) as exc:
                LOGGER.warning("lanetag_klipper: filament catalog %s: %s", self.filament_db, exc)
                self._catalog = {}
        return self._catalog

    def qidi_id(self, scan):
        """The QIDI filament ID for a scan, or None: the spool's
        qidi_filament_id extra field, else the catalog entry for the
        spool's vendor and material, else the Generic entry for the
        material."""
        spool = scan.spool or {}
        extra = str((spool.get("extra") or {}).get("qidi_filament_id") or "").strip()
        if extra:
            return extra
        catalog = self.catalog()
        vendor = ((spool.get("filament") or {}).get("vendor") or {}).get("name") or ""
        vendor = vendor.upper()
        material = (scan.material() or "").upper()
        for entry in catalog.values():
            if (vendor and entry.get("type", "").upper() == material
                    and entry.get("filament_vendor", "").upper() == vendor):
                return entry.get("filament_id")
        for candidate in generic_materials(material):
            for entry in catalog.values():
                if (entry.get("type", "").upper() == candidate
                        and entry.get("filament_vendor") == "Generic"):
                    return entry.get("filament_id")
        return None

    def vo_spoolman(self):
        return self.printer.lookup_object("vo_spoolman", None) is not None

    def state_event(self, assigned):
        """Also flag an out-of-band preset edit: the saved slot 16 catalog ID
        moved to something this plugin did not write (the QIDI UI's own
        filament change), so the bound spool no longer matches. A scan that
        resolved no QIDI ID wrote no preset, so it judges nothing."""
        event = KlipperPlatform.state_event(self, assigned)
        if event or not assigned:
            return event
        variables = getattr(self.printer.lookup_object("save_variables", None),
                            "allVariables", None) or {}
        saved = variables.get("filament_slot16")
        if saved is None or self.filament_id is None:
            return None
        return "edited" if str(saved).strip("'\"") != self.filament_id else None

    def clear_assignment(self, label, respond, run_gcode):
        if self.vo_spoolman():
            run_gcode("VO_SPOOLMAN_SLOT SLOT=%d SPOOL=0" % SLOT)
            # VO's sync goes dormant when its last binding clears and leaves
            # the previously active spool in place; null it so nothing books
            # usage against it.
            self.core._set_active_spool(None)
            self._active_spool = None
            respond("NFC: %s de-registered; slot %d has no spool" % (label, SLOT))
            return
        KlipperPlatform.clear_assignment(self, label, respond, run_gcode)

    def slot_label(self, slots, n):
        return "The external spool"

    def slot_word(self, slots):
        return "external spool"

    def status_lines(self):
        lines = KlipperPlatform.status_lines(self)
        if self.filament_id is not None:
            lines.append("External spool (slot %d): QIDI %s" % (SLOT, self.filament_id))
        return lines

    def assign(self, scan, slot_number, slots, label, respond, run_gcode):
        core = self.core
        spool = scan.spool
        material = scan.material() or ""
        color = normalize_color(scan.color()) or ""
        self.current = {"material": material, "color": color}
        core._write_lane_data(1, core._lane_info(scan, material or None, color or None))
        self.filament_id = self.qidi_id(scan)
        if self.filament_id is None:
            respond("NFC: no QIDI filament ID for %s; slot %d keeps its filament"
                    % (scan.title(), SLOT))
        else:
            run_gcode('SAVE_VARIABLE VARIABLE=filament_slot16 VALUE=\'"%s"\'' % self.filament_id)
            if color:
                run_gcode('SAVE_VARIABLE VARIABLE=color_slot16 VALUE="[\'%s\']"' % color)
        if spool is not None:
            if self.vo_spoolman():
                run_gcode("VO_SPOOLMAN_SLOT SLOT=%d SPOOL=%d" % (SLOT, spool["id"]))
            else:
                core._set_active_spool(spool["id"])
                self._active_spool = spool["id"]
            if core.bind_card_uid and scan.uid and core.spoolman is not None \
                    and not is_bound(spool, scan.uid):
                core._in_background(core.spoolman.bind_uid, spool, scan.uid, scan.tag_format)
            respond("NFC: %s now has %s (Spoolman spool %d)"
                    % (label, scan.title(), spool["id"]))
            return
        if self.vo_spoolman():
            run_gcode("VO_SPOOLMAN_SLOT SLOT=%d SPOOL=0" % SLOT)
            respond("NFC: %s now has %s; not in Spoolman, so slot %d has no spool"
                    % (label, scan.title(), SLOT))
        elif self.clear_active_spool:
            core._set_active_spool(None)
            self._active_spool = None
            text = " ".join(p for p in (material, "#" + color if color else "") if p) \
                or scan.title()
            respond("NFC: %s now has %s; not in Spoolman, so no spool is active"
                    % (label, text))
        else:
            respond("NFC: %s now has %s (not in Spoolman)" % (label, scan.title()))

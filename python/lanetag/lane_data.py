"""Moonraker lane_data: what OrcaSlicer (and HelixScreen) read per slot.

Zmod (LaneData): zmod_afclite mirrors each slot's color and material into
lane_data, but not which spool is in it. After a tag assignment LaneTag for Klipper
adds the spool's details to the slot's entry - Spoolman spool ID, vendor,
temperatures - keeping every other key, so afclite's and other writers'
fields survive.

Kiln OS (KilnLaneData): Kiln's kiln_lanes component mirrors the IFS slots
into lane_data, but its records carry a "vendor" key, which HelixScreen
takes for one of its own legacy records. HelixScreen then ignores them and
keeps a color the user once picked on its screen over the newly scanned
spool's. So after an assignment the slot's record is written once more,
as a record of another tool: no helix_ keys, the shared spellings ("name",
"vendor_name"), and scan_time set to now. HelixScreen re-reads lane_data
2 s after it sees the slot change and takes a newer record of another
tool as the slot's latest edit. The write waits until kiln_lanes has
written the new color (or KILN_WAIT_MAX), so that it lands between the two.

Entries are found by their "lane" field ("0" for the first slot), because
the key differs between printers (AD5X: lane1..lane4, Creator 5: T0..T3)."""

import datetime
import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

LOGGER = logging.getLogger("lanetag_klipper")

NAMESPACE = "lane_data"
TIMEOUT = 10.0
# Written at once, for HelixScreen, which re-reads lane_data 2 s after the
# slot's firmware color changes, and again a little after the assignment,
# once zmod_afclite has mirrored the slot's new color.
DELAY = 5.0
# Kiln: before HelixScreen's re-read, 2 s after it sees the change.
KILN_TIMEOUT = 5.0
KILN_POLL = 0.2
KILN_WAIT_MAX = 1.4
# The keys earlier plugin versions wrote (zmod_nfc, KILN_NFC); dropped
# when the entry is written again.
# The tag keys before: ff_nfc_ up to v0.11 (names.py), zmod_nfc_ and
# kiln_nfc_ before that. Read, and replaced when the slot is written.
UID_KEY, NAME_KEY = "lanetag_uid", "lanetag_name"
LEGACY_UID_KEYS = ("ff_nfc_uid", "zmod_nfc_uid", "kiln_nfc_uid")
LEGACY_KEYS = LEGACY_UID_KEYS + ("ff_nfc_name", "zmod_nfc_name")


def entry_key(entries, slot):
    """Key of the lane_data entry for a 1-based slot."""
    lane = str(slot - 1)
    for key, value in sorted(entries.items()):
        if isinstance(value, dict) and str(value.get("lane")) == lane:
            return key
    return "lane%d" % slot


# Keys other writers (HelixScreen) keep about the spool in a slot. They
# describe the previous spool once a different one is assigned; HelixScreen
# prefers its own (spool_name, helix_material) over the shared ones.
# HelixScreen takes an entry holding "vendor", "spool_name" or a helix_ key
# for its own and ignores it when it re-reads lane_data, so this module
# writes only the shared spellings (vendor_name, name).
# lane-status-spec REFERENCE section 7: the pressure advance the lane's spool gets, published
# while LaneTag for Klipper sets pressure advance itself (pa_override).
PA_KEYS = ("pressure_advance", "pressure_advance_source", "pressure_advance_nozzle_mm",
           "pressure_advance_nozzle_high_flow")
# apply_pa: the key goes (pa_override turned off); None writes null (no stored K)
REMOVE = "remove"
SPOOL_KEYS = ("name", "spool_name", "vendor", "color_name", "spoolman_vendor_id",
              "scan_time", "remaining_weight_g", "total_weight_g", "filament_id") + PA_KEYS


def apply_pa(value, info):
    """Set the PA_KEYS info has (None: null, REMOVE: the key goes); keys info lacks stay
    as they are."""
    for key in PA_KEYS:
        if key in info:
            if info[key] == REMOVE:
                value.pop(key, None)
            else:
                value[key] = info[key]
    return value


def same_spool(existing, info):
    if existing.get("spool_id") and info.get("spool_id"):
        return existing["spool_id"] == info["spool_id"]
    if not info.get("uid"):
        return False
    return any(existing.get(key) == info["uid"] for key in (UID_KEY,) + LEGACY_UID_KEYS)


def lane_value(existing, slot, info):
    """The new entry: existing keys kept, the spool's details set. info has
    material, color (RRGGBB), and optionally spool_id, vendor, name,
    nozzle_temp, bed_temp, uid, filament_id. For a different spool than
    before, other writers' details about the old one are dropped; the same
    spool keeps another writer's filament_id when info has none."""
    value = dict(existing) if isinstance(existing, dict) else {}
    if not same_spool(value, info):
        for key in list(value):
            if key in SPOOL_KEYS or key.startswith("helix_"):
                del value[key]
        if info.get("name"):
            value["name"] = info["name"]
    elif "spool_name" not in value and not any(k.startswith("helix_") for k in value):
        value.pop("vendor", None)     # written by older versions of this module
    value["lane"] = str(slot - 1)
    if info.get("material"):
        value["material"] = info["material"]
    if info.get("color"):
        value["color"] = "#" + info["color"].lstrip("#").upper()
    if info.get("spool_id"):
        value["spool_id"] = info["spool_id"]
    else:
        value.pop("spool_id", None)       # the previous spool's
    for key in ("nozzle_temp", "bed_temp"):
        if info.get(key):
            value[key] = info[key]
        else:
            value.pop(key, None)
    if info.get("vendor"):
        value["vendor_name"] = info["vendor"]
    else:
        value.pop("vendor_name", None)
    if info.get("filament_id"):
        # OrcaSlicer's preset match key, from the Spoolman filament.
        value["filament_id"] = info["filament_id"]
    for key in LEGACY_KEYS:
        value.pop(key, None)
    value[NAME_KEY] = info.get("name") or ""
    value[UID_KEY] = info.get("uid") or ""
    if info.get("zmod_color"):
        # zmod_afclite's note of the Zmod color it mirrored: with Zmod's new
        # color already noted, it keeps this entry's exact color.
        value["zmod_afclite_color"] = "#" + info["zmod_color"].lstrip("#").upper()
    if info.get("scan_time"):
        # When the spool was set, so HelixScreen can order this record
        # against an edit made on its screen.
        value["scan_time"] = info["scan_time"]
    return apply_pa(value, info)


# Kiln: what describes the spool rather than the slot; another spool's goes.
KILN_SPOOL_KEYS = ("name", "spool_name", "vendor", "vendor_name", "color_name",
                   "spoolman_vendor_id", "spool_id", "remaining_weight_g", "total_weight_g",
                   "filament_id")


def kiln_lane_value(existing, slot, info):
    """The new Kiln entry: other keys of the existing one kept, HelixScreen's
    and the previous spool's dropped, the scanned spool's set. info has
    material, color (RRGGBB), scan_time and optionally spool_id, vendor,
    name, nozzle_temp, bed_temp, filament_id (uid is not written)."""
    value = dict(existing) if isinstance(existing, dict) else {}
    for key in list(value):
        if key.startswith("helix_") or key in KILN_SPOOL_KEYS or key in LEGACY_KEYS:
            del value[key]
    value["lane"] = str(slot - 1)
    if info.get("material"):
        value["material"] = info["material"]
    if info.get("color"):
        value["color"] = "#" + info["color"].lstrip("#").upper()
    for key in ("nozzle_temp", "bed_temp"):
        if info.get(key):
            value[key] = int(info[key])
    if info.get("spool_id"):
        value["spool_id"] = info["spool_id"]
    if info.get("name"):
        value["name"] = info["name"]
    if info.get("vendor"):
        value["vendor_name"] = info["vendor"]
    if info.get("filament_id"):
        value["filament_id"] = info["filament_id"]
    # Kiln keeps only the keys it writes, so no tag UID here; Spoolman
    # holds the tag's binding to the spool.
    value.pop(UID_KEY, None)
    value["scan_time"] = info["scan_time"]
    return value


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class LaneData(object):
    timeout = TIMEOUT

    def __init__(self, moonraker_url):
        self.url = moonraker_url.rstrip("/") + "/server/database/item"

    def _request(self, method, query=None, body=None):
        url = self.url + ("?" + urllib.parse.urlencode(query) if query else "")
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(url, data=data, method=method,
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            return json.load(response)

    def entries(self):
        try:
            reply = self._request("GET", {"namespace": NAMESPACE})
        except urllib.error.HTTPError as exc:
            if exc.code == 404:            # the namespace does not exist yet
                return {}
            raise
        return (reply.get("result") or {}).get("value") or {}

    def write(self, slot, info):
        entries = self.entries()
        key = entry_key(entries, slot)
        value = lane_value(entries.get(key), slot, info)
        if value != entries.get(key):
            self._request("POST", body={"namespace": NAMESPACE, "key": key, "value": value})
        return key

    def write_pa(self, slot, spool_id, fields):
        """Set the slot's PA_KEYS when its entry still holds spool_id; returns the key
        written, else None."""
        entries = self.entries()
        key = entry_key(entries, slot)
        current = entries.get(key)
        if not isinstance(current, dict) or not spool_id or current.get("spool_id") != spool_id:
            return None
        value = apply_pa(dict(current), fields)
        if value == current:
            return None
        self._request("POST", body={"namespace": NAMESPACE, "key": key, "value": value})
        return key

    def write_pa_later(self, slot, spool_id, fields):
        """write_pa() on a thread; failures are only logged."""
        def run():
            try:
                key = self.write_pa(slot, spool_id, fields)
                if key:
                    LOGGER.info("lanetag_klipper: lane_data %s pressure advance %s", key,
                                fields.get("pressure_advance"))
            except (urllib.error.URLError, OSError, ValueError) as exc:
                LOGGER.warning("lanetag_klipper: could not write lane_data for slot %d: %s", slot, exc)
        thread = threading.Thread(target=run, name="lanetag_klipper lane_data")
        thread.daemon = True
        thread.start()
        return thread

    def write_later(self, slot, info, delay=DELAY, pa=None):
        """write() at once and again after delay, on timer threads; failures
        are only logged. pa: called at each write for the PA_KEYS to set (None:
        none), so a value looked up after the assignment is not written over."""
        info = dict(info, scan_time=info.get("scan_time") or utc_now())

        def run():
            try:
                key = self.write(slot, info if pa is None else dict(info, **(pa() or {})))
                LOGGER.info("lanetag_klipper: lane_data %s set for slot %d", key, slot)
            except (urllib.error.URLError, OSError, ValueError) as exc:
                LOGGER.warning("lanetag_klipper: could not write lane_data for slot %d: %s", slot, exc)
        timers = [threading.Timer(0, run), threading.Timer(delay, run)]
        for timer in timers:
            timer.daemon = True
            timer.start()
        return timers


class KilnLaneData(LaneData):
    timeout = KILN_TIMEOUT

    def write(self, slot, info, wait=KILN_WAIT_MAX, sleep=time.sleep):
        """Write the slot's entry once kiln_lanes shows the new color, or
        after wait seconds. Blocking; returns the key."""
        want = "#" + info["color"].lstrip("#").upper() if info.get("color") else None
        deadline = time.monotonic() + wait
        while True:
            entries = self.entries()
            key = entry_key(entries, slot)
            current = entries.get(key) or {}
            if want is None or str(current.get("color", "")).upper() == want \
                    or time.monotonic() >= deadline:
                break
            sleep(KILN_POLL)
        self._request("POST", body={"namespace": NAMESPACE, "key": key,
                                    "value": kiln_lane_value(current, slot, info)})
        return key

    def write_later(self, slot, info):
        """write() on a thread; failures are only logged."""
        info = dict(info, scan_time=info.get("scan_time") or utc_now())

        def run():
            try:
                key = self.write(slot, info)
                LOGGER.info("lanetag_klipper: lane_data %s set for slot %d", key, slot)
            except (urllib.error.URLError, OSError, ValueError) as exc:
                LOGGER.warning("lanetag_klipper: could not write lane_data for slot %d: %s", slot, exc)
        thread = threading.Thread(target=run, name="lanetag_klipper lane_data")
        thread.daemon = True
        thread.start()
        return thread

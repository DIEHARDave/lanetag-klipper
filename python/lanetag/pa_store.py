"""Pressure advance values in Moonraker's database, for printers without Spoolman.

With Spoolman, pressure_advance.py keeps each value on the spool's filament
(extra field pa_<key>_<nozzle>). Without it there is no spool to hang a value
on, so the value belongs to the OrcaSlicer filament preset the print used,
read from the file (print_options.file_filament_presets). The database is
the printer's own, so the printer part of the key is implicit; values are
still kept per nozzle.

Namespace lanetag_pa:

    filaments: {"<preset name>": {"04": {"value": 0.032, "source": "measured",
                                         "time": "2026-12-13T10:00:00Z"},
                                  "06_hf": {...}}}
    heads:     {"0": "<preset name>", "1": ...}   the last print's preset per head

source is "measured" (the printer's own calibration), "preset" (LaneTag
OrcaSync pushed the preset's value) or "migrated" (moved from Spoolman).
LaneTag OrcaSync also keeps "preset_value" in an entry: the preset's value
when it last went to or came from the printer.
LaneTag OrcaSync reads and writes the same keys through Moonraker's
/server/database/item. Preset names can hold dots, which Moonraker takes as
a key path, so each key is written whole.
"""

import datetime
import json
import threading
import urllib.error
import urllib.parse
import urllib.request

NAMESPACE = "lanetag_pa"
FILAMENTS = "filaments"
HEADS = "heads"
SOURCES = ("measured", "preset", "migrated")
TIMEOUT = 5.


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def entry_value(entry):
    """The float in a filaments entry ({"value": x} or a bare number), else None."""
    raw = entry.get("value") if isinstance(entry, dict) else entry
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return float(raw)


class MoonrakerPaStore(object):
    timeout = TIMEOUT

    def __init__(self, moonraker_url):
        self.url = moonraker_url.rstrip("/") + "/server/database/item"
        self._lock = threading.Lock()

    def _request(self, method, query=None, body=None):
        url = self.url + ("?" + urllib.parse.urlencode(query) if query else "")
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(url, data=data, method=method,
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            return json.load(response)

    def read(self):
        """The whole namespace ({} when it does not exist yet)."""
        try:
            reply = self._request("GET", {"namespace": NAMESPACE})
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {}
            raise
        value = (reply.get("result") or {}).get("value")
        return value if isinstance(value, dict) else {}

    def _put(self, key, value):
        self._request("POST", body={"namespace": NAMESPACE, "key": key, "value": value})

    def filaments(self):
        found = self.read().get(FILAMENTS)
        return found if isinstance(found, dict) else {}

    def heads(self):
        """{head: preset} of the last print (heads as numbers)."""
        found = self.read().get(HEADS)
        result = {}
        for head, preset in (found.items() if isinstance(found, dict) else []):
            if str(head).isdigit() and isinstance(preset, str) and preset:
                result[int(head)] = preset
        return result

    def set_value(self, preset, nozzle, value, source="measured"):
        """Thread: preset's value for nozzle ("04", "06_hf"); returns the new filaments."""
        with self._lock:
            filaments = self.filaments()
            values = filaments.get(preset)
            values = dict(values) if isinstance(values, dict) else {}
            # other keys (LaneTag OrcaSync's preset_value) stay with the entry
            entry = values.get(nozzle) if isinstance(values.get(nozzle), dict) else {}
            values[nozzle] = dict(entry, value=value, source=source, time=utc_now())
            filaments[preset] = values
            self._put(FILAMENTS, filaments)
            return filaments

    def wipe(self):
        """Thread: deletes every key of the namespace (filaments, heads, anything else there);
        returns the keys deleted."""
        with self._lock:
            keys = sorted(self.read())
            for key in keys:
                try:
                    self._request("DELETE", {"namespace": NAMESPACE, "key": key})
                except urllib.error.HTTPError as exc:
                    if exc.code != 404:
                        raise
            return keys

    def set_heads(self, heads):
        """Thread: {head: preset} of the print now starting."""
        with self._lock:
            self._put(HEADS, dict((str(h), p) for h, p in heads.items()))

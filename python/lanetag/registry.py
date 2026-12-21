"""Local spools, for printers without Spoolman: lanetag-klipper's own spool
tracker (tracker name "local"), kept in Moonraker's database.

The records follow the lane status spec (SPEC.md section 6.1, "Local spool
records"): Spoolman's spool object with a string id, a plain
filament.orca_filament_id, and last_lane and updated added. REFERENCE.md
Part D section 1.5 sets the storage:

    namespace local_spools
      spool_<id>: one record
      meta:       {"format": "1.0", "owner": "lanetag-klipper",
                   "next_id": int, "revision": int}

revision changes with every record written and is published as the status
key registry_revision; ids are never reused. meta.owner names the one
program that writes the namespace (SPEC.md 6.2): lanetag-klipper adds
format and owner on its first write, takes a registry with no owner (0.15.0
stored none) and leaves one another program owns alone. It writes nothing
to a registry whose format major version it does not know. A new spool's
meta (next_id) is written before its record, so a crash between the two
can't hand the id out again. A 4-byte UID that starts with 08 is random on
every read (ISO/IEC 14443-3) and is never stored. With Spoolman configured
the registry is not used.

Remaining filament is never stored: it is initial_weight (else
filament.weight) less used_weight, not below 0, as in Spoolman.
"""

import datetime
import json
import threading
import urllib.error
import urllib.parse
import urllib.request

from .spoolman import DENSITY, normalize_uid

NAMESPACE = "local_spools"
TRACKER = "local"
META = "meta"
FORMAT = "1.0"
OWNER = "lanetag-klipper"
FORMAT_MAJOR = FORMAT.split(".")[0]
TIMEOUT = 5.


class RegistryError(IOError):
    pass


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _grams(value):
    """A weight from a record as a float, None when not set (None or 0)."""
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def remaining_weight(record):
    """Filament left on the spool (SPEC.md 6.1), or None when unknown."""
    full = _grams(record.get("initial_weight"))
    if full is None:
        full = _grams((record.get("filament") or {}).get("weight"))
    if full is None:
        return None
    return max(0., full - float(record.get("used_weight") or 0))


def random_uid(uid):
    """A 4-byte UID that starts with 08: a random ID, new on every read
    (ISO/IEC 14443-3), so it names no tag (SPEC.md 6.2)."""
    uid = normalize_uid(uid)
    return bool(uid) and len(uid) == 8 and uid.startswith("08")


def view(record):
    """A record as the scale and its page use it: a copy with
    remaining_weight worked out (never stored)."""
    if record is None:
        return None
    out = json.loads(json.dumps(record))
    out["remaining_weight"] = remaining_weight(record)
    return out


def new_record(spool_id, filament, uid, fmt, now):
    """The record for a decoded tag's filament (tag.Filament)."""
    name = filament.name or " ".join([filament.material or ""] + list(filament.modifiers)).strip()
    colors = [c for c in [filament.color] + list(filament.extra_colors or []) if c]
    record_filament = {
        "name": name or None,
        "material": filament.material or None,
        "density": DENSITY.get((filament.material or "").split("-")[0], 1.24),
        "diameter": filament.diameter or 1.75,
        "weight": filament.weight or None,
        "spool_weight": None,
        "color_hex": colors[0].replace("#", "").upper() if colors else None,
        "multi_color_hexes": None,
        "multi_color_direction": None,
        "settings_extruder_temp": int(filament.nozzle_temp) if filament.nozzle_temp else None,
        "settings_bed_temp": int(filament.bed_temp) if filament.bed_temp else None,
        "orca_filament_id": None,
        "vendor": {"name": filament.brand, "empty_spool_weight": None} if filament.brand else None,
    }
    if len(colors) > 1:
        record_filament["multi_color_hexes"] = ",".join(c.replace("#", "").upper() for c in colors)
        record_filament["multi_color_direction"] = "coaxial"
    uid = normalize_uid(uid)
    if random_uid(uid):
        uid = None
    return {
        "id": str(spool_id),
        "registered": now,
        "first_used": None,
        "last_used": None,
        "initial_weight": filament.weight or None,
        "spool_weight": None,
        "used_weight": 0,
        "location": None,
        "lot_nr": None,
        "comment": None,
        "archived": False,
        "tags": [{"uid": uid, "format": fmt}] if uid else [],
        "last_lane": None,
        "updated": now,
        "filament": record_filament,
    }


def plan_measure(grams, record):
    """The spool fields to write for a spool that weighs grams with its
    empty spool on (Spoolman's PUT /spool/{id}/measure): used_weight, and
    when the full weight is not known yet, or the filament on it is more
    than the full weight (a refill), the filament on it becomes the full
    weight with nothing used (SPEC.md 6.2). Raises ValueError when the
    empty spool weight is not known."""
    filament = record.get("filament") or {}
    empty = (_grams(record.get("spool_weight")) or _grams(filament.get("spool_weight"))
             or _grams((filament.get("vendor") or {}).get("empty_spool_weight")))
    if empty is None:
        raise ValueError("the empty spool weight is not known: weigh the empty spool (Empty) first")
    left = max(0., grams - empty)
    full = _grams(record.get("initial_weight"))
    if full is None:
        full = _grams(filament.get("weight"))
    if full is None or left > full:
        return {"initial_weight": int(round(left)), "used_weight": 0}
    return {"used_weight": max(0, int(round(full - left)))}


class LocalRegistry(object):
    """The local_spools namespace through Moonraker's /server/database/item.
    Called from worker threads; one lock keeps id and revision counting
    straight."""
    timeout = TIMEOUT

    def __init__(self, moonraker_url):
        self.url = moonraker_url.rstrip("/") + "/server/database/item"
        self._lock = threading.Lock()
        self.revision = None          # meta.revision as last read or written
        self.owner = None             # meta.owner as last read (None: no owner yet)

    def _request(self, method, query=None, body=None):
        url = self.url + ("?" + urllib.parse.urlencode(query) if query else "")
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(url, data=data, method=method,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and method == "GET":
                return {}
            raise RegistryError("Moonraker's database answered HTTP %d" % exc.code)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise RegistryError("Moonraker unreachable: %s" % exc)

    def read(self):
        """The whole namespace ({} before the first spool)."""
        value = (self._request("GET", {"namespace": NAMESPACE}).get("result") or {}).get("value")
        found = value if isinstance(value, dict) else {}
        meta = found.get(META) if isinstance(found.get(META), dict) else {}
        self.revision = int(meta.get("revision") or 0)
        self.owner = meta.get("owner") or None
        return found

    @staticmethod
    def _check_owner(found):
        """Before any write: refused when another program owns the registry,
        or when it is in a format major version this one does not know (a
        registry with no format is 0.15.0's, format 1.0)."""
        meta = found.get(META) if isinstance(found.get(META), dict) else {}
        owner = meta.get("owner")
        if owner and owner != OWNER:
            raise RegistryError("the local spools belong to %s; lanetag-klipper leaves them alone"
                                % owner)
        fmt = meta.get("format")
        if fmt is not None and str(fmt).split(".")[0] != FORMAT_MAJOR:
            raise RegistryError("the local spools are in format %s, which this lanetag-klipper"
                                " does not know; update it" % fmt)

    @property
    def other_owner(self):
        """Another program owns the registry (as last read)."""
        return bool(self.owner) and self.owner != OWNER

    def _put(self, key, value):
        self._request("POST", body={"namespace": NAMESPACE, "key": key, "value": value})

    @staticmethod
    def _records(found):
        return [r for k, r in sorted(found.items())
                if k.startswith("spool_") and isinstance(r, dict)]

    def find_by_uid(self, uid):
        """The spool (not archived) that holds tag uid, or None."""
        uid = normalize_uid(uid)
        if not uid:
            return None
        for record in self._records(self.read()):
            if record.get("archived"):
                continue
            if any(normalize_uid(t.get("uid")) == uid for t in record.get("tags") or []
                   if isinstance(t, dict)):
                return record
        return None

    def get(self, spool_id):
        record = self.read().get("spool_%s" % spool_id)
        if not isinstance(record, dict):
            raise RegistryError("no local spool %s" % spool_id)
        return record

    @staticmethod
    def _meta(found):
        """found's meta as this program writes it back: format and owner set."""
        meta = dict(found.get(META) if isinstance(found.get(META), dict) else {})
        meta["format"] = FORMAT
        meta["owner"] = OWNER
        meta["revision"] = int(meta.get("revision") or 0)
        meta.setdefault("next_id", 1)
        return meta

    def _write(self, found, record):
        """Under the lock: record, then meta with revision raised by one (a
        changed record goes before meta.revision, SPEC.md 6.2). Returns
        record."""
        self._check_owner(found)
        meta = self._meta(found)
        meta["revision"] += 1
        self._put("spool_%s" % record["id"], record)
        self._put(META, meta)
        self.revision = meta["revision"]
        return record

    def create(self, filament, uid, fmt=None):
        """A new spool for a decoded tag. Refused while a live spool holds the
        tag (archive that one first); an archived spool gives its tag up.
        Refused for a random UID: it would make a new spool on every read."""
        with self._lock:
            found = self.read()
            self._check_owner(found)
            norm = normalize_uid(uid)
            if random_uid(norm):
                raise RegistryError("tag %s has a random UID (new on every read), so it can't"
                                    " name a spool" % norm)
            for other in self._records(found):
                if norm and not other.get("archived") and any(
                        isinstance(t, dict) and normalize_uid(t.get("uid")) == norm
                        for t in other.get("tags") or []):
                    raise RegistryError("tag %s belongs to local spool %s: archive that spool first"
                                        % (norm, other.get("id")))
            meta = found.get(META) if isinstance(found.get(META), dict) else {}
            used = [int(k[6:]) for k in found if k.startswith("spool_") and k[6:].isdigit()]
            spool_id = max([int(meta.get("next_id") or 1)] + [i + 1 for i in used])
            # meta with the new next_id first: a crash before the record is
            # written then leaves a gap, never an id handed out twice
            meta = dict(self._meta(found), next_id=spool_id + 1)
            self._put(META, meta)
            found = dict(found, **{META: meta})
            now = utc_now()
            record = new_record(spool_id, filament, uid, fmt, now)
            uid = normalize_uid(uid)
            for other in self._records(found):
                tags = [t for t in other.get("tags") or []
                        if not (isinstance(t, dict) and normalize_uid(t.get("uid")) == uid)]
                if uid and other.get("archived") and len(tags) != len(other.get("tags") or []):
                    self._put("spool_%s" % other["id"], dict(other, tags=tags, updated=now))
            return self._write(found, record)

    def update(self, spool_id, spool_patch=None, filament_patch=None):
        """Change fields of a spool and its filament; returns the record."""
        with self._lock:
            found = self.read()
            record = found.get("spool_%s" % spool_id)
            if not isinstance(record, dict):
                raise RegistryError("no local spool %s" % spool_id)
            record = json.loads(json.dumps(record))
            record.update(spool_patch or {})
            if filament_patch:
                record["filament"] = dict(record.get("filament") or {}, **filament_patch)
            record["updated"] = utc_now()
            return self._write(found, record)

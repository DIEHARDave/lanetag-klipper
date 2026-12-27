"""The Klipper object `lane_tags lanetag_klipper` (lane-status-spec, SPEC.md section
2.4): what LaneTag for Klipper's reader sees, for a UI that shows tag readers beside the
lanes. LaneTag for Klipper is a tag reader, not the producer of the lanes, so it
publishes the spec's `tags` object in an object of its own.

    {"spec_version": "0.1", "contract": "1.0", "version": "<LaneTag for Klipper>",
     "tags": {"readers": {"lanetag_klipper": {"type", "alive", "lanes", "port"}},
              "lanes": {},
              "pending": {"uid", "spool"} or None},
     "assign": "NFC_ASSIGN", "cancel": "NFC_CANCEL", "switches_active_spool": bool}

LaneTag for Klipper has one shared reader that tags are held up to, so it serves no
lane (`lanes` []) and `tags.lanes` stays empty: the tag of a spool that
went to a lane is that lane's record's business (section 6). `pending` is
a scan still waiting for a lane: the tag's UID (None for a QR label) and
its Spoolman spool ({"tracker": "spoolman", "id": "<id>"}, section 6) or
None. `assign` takes LANE= (the producer's lane name) and `cancel` dismisses
the scan. `switches_active_spool` (section 6.3) is true when switching
Moonraker's active spool at every feed change is this module's job on the
printer (the platform's switches_active_spool()), also while no lane has a
spool, so a screen leaves the switching to it. Every key is there from the first
status (section 2.2).

`contract` is the version of what a printer screen may rely on: this object,
the lanetag_klipper object's `choices`, `screen` and `pa_override`,
the RPC endpoints and the screen lease (docs/contract.md). A change that breaks
a client bumps the major number; additions bump the minor one."""

from . import __version__
from .names import NAME

OBJECT_NAME = "lane_tags " + NAME
SPEC_VERSION = "0.1"
CONTRACT_VERSION = "1.0"
READER_NAME = NAME


def reader_port(reader):
    """Where the reader is attached (a serial or USB path, a bridge), or None."""
    if reader is None:
        return None
    path = getattr(reader, "path", None)
    if path:
        return str(path)
    transport = getattr(reader, "transport", None)
    path = getattr(transport, "path", None)
    if path:
        return str(path)
    if transport is not None:
        return "bridge"
    device = getattr(reader, "device", None)
    ident = getattr(device, "ident", None)
    return str(ident) if ident else None


def reader_details(reader):
    """{"type", "port"} of an open reader."""
    return {"type": getattr(reader, "chip_type", None), "port": reader_port(reader)}


def switches_active_spool(core):
    """The platform's answer, False on a platform that never switches it."""
    switches = getattr(core.platform, "switches_active_spool", None)
    return bool(switches()) if switches is not None else False


def pending_status(scan):
    if scan is None:
        return None
    spool = getattr(scan, "spool", None)
    spool_id = spool.get("id") if isinstance(spool, dict) else None
    uid = getattr(scan, "uid", None) if not scan.is_qr else None
    return {"uid": uid or None,
            "spool": {"tracker": "spoolman", "id": str(spool_id)} if spool_id else None}


class LaneTags(object):
    def __init__(self, core):
        self.core = core

    def get_status(self, eventtime):
        core = self.core
        details = core.reader_details or {}
        reader = {
            "type": details.get("type"),
            "alive": core.reader_state == "connected",
            "lanes": [],
            "port": details.get("port"),
        }
        # New dicts on every call: Klipper sends a field when it differs
        # from the one it sent last.
        return {
            "spec_version": SPEC_VERSION,
            "contract": CONTRACT_VERSION,
            "version": __version__,
            "tags": {"readers": {READER_NAME: reader},
                     "lanes": {},
                     "pending": pending_status(core.pending)},
            "assign": "NFC_ASSIGN",
            "cancel": "NFC_CANCEL",
            "switches_active_spool": switches_active_spool(core),
        }

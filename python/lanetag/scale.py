"""A scale on the reader: a LaneTag Bridge with a load cell (HX711) or a
Bluetooth kitchen scale reports the weight on its pan. When a spool is
scanned and then set on the scale, its weight goes to Spoolman, which takes
the empty spool's weight off and keeps the rest as the filament left
(PUT /spool/{id}/measure).

The rules match LaneTag (the Wi-Fi reader): the first settled weight after
a scan is sent, and again when it changes; a spool still on the pan from
the last send is not taken for the next scanned one."""

import time


class ScaleSync(object):
    """Decides when the weight on the pan belongs to the last scan. Plain
    logic (no I/O): the reader thread feeds it the bridge's scale status."""

    def __init__(self, auto_send=True, min_weight=50, window=120., min_change=2):
        self.auto_send = auto_send
        # Less than this on the pan is a hand, not a spool.
        self.min_weight = min_weight
        # A weight is sent on its own for this long after a scan.
        self.window = window
        # A settled weight this much off the last one sent is sent again
        # (the spool was put down again, or swapped for another).
        self.min_change = min_change
        self.status = None      # the bridge's last scale status, or None
        self.sent = None        # the last weight sent (dict), or None
        self._sent_scan = None

    def update(self, status):
        self.status = status if isinstance(status, dict) else None

    def connected(self):
        return self.status is not None and self.status.get("state") == "connected"

    def weight(self):
        """(grams, settled, moves) on the pan, or None when not known."""
        status = self.status
        if not self.connected() or "grams" not in status:
            return None
        return int(status["grams"]), bool(status.get("settled")), int(status.get("moves", 0))

    def due(self, scan, now=None):
        """The grams to send for scan now, or None."""
        if not self.auto_send or scan is None or not getattr(scan, "spool", None):
            return None
        now = time.time() if now is None else now
        if now - scan.time > self.window:
            return None
        weight = self.weight()
        if weight is None:
            return None
        grams, settled, moves = weight
        if not settled or grams < self.min_weight:
            return None
        if self._sent_scan is scan and abs(self.sent["grams"] - grams) < self.min_change:
            return None
        # A spool still on the pan from the last send is not the newly
        # scanned one: the pan has to move first.
        if self._sent_scan is not None and self._sent_scan is not scan and self.sent["moves"] == moves:
            return None
        return grams

    def manual(self, scan):
        """NFC_WEIGH: (grams, "") to send for scan now, or (None, why not)."""
        if scan is None:
            return None, "scan a spool's tag first"
        if not getattr(scan, "spool", None):
            return None, "the last tag has no Spoolman spool (%s)" % (scan.spoolman_note or "not in Spoolman")
        if self.status is None:
            return None, "the reader has no scale"
        if not self.connected():
            return None, "the scale is %s" % self.status.get("state", "not connected")
        if self.status.get("needs_zero"):
            return None, "the scale's zero is not known yet: empty the pan and run NFC_SCALE_TARE"
        weight = self.weight()
        if weight is None:
            if self.status.get("calibrated") is False:
                return None, "the load cell is not calibrated (NFC_SCALE_CALIBRATE)"
            return None, "no weight from the scale yet"
        grams, settled, moves = weight
        if not settled:
            return None, "the weight has not settled yet"
        if grams <= 0:
            return None, "nothing on the scale"
        return grams, ""

    def record(self, scan, grams, ok, message, spool_id=None, now=None):
        weight = self.weight()
        self._sent_scan = scan
        self.sent = {
            "grams": grams,
            "moves": weight[2] if weight else 0,
            "ok": ok,
            "message": message,
            "spool_id": spool_id,
            "time": time.time() if now is None else now,
        }

    def summary(self):
        """For get_status: None without a scale on the reader."""
        status = self.status
        if status is None or status.get("state") == "off":
            return None
        out = {
            "source": status.get("source"),
            "state": status.get("state"),
            "device": status.get("device"),
            "grams": None,
            "settled": False,
        }
        weight = self.weight()
        if weight is not None:
            out["grams"], out["settled"] = weight[0], weight[1]
        if status.get("needs_zero"):
            out["needs_zero"] = True
        if status.get("calibrated") is False:
            out["calibrated"] = False
        if status.get("error"):
            out["error"] = status["error"]
        if self.sent is not None:
            out["sent"] = dict((k, v) for k, v in self.sent.items() if k != "moves")
        return out

    def describe(self):
        """One line for NFC_STATUS, or None without a scale."""
        summary = self.summary()
        if summary is None:
            return None
        text = "Scale: %s %s" % (summary.get("device") or summary.get("source"), summary.get("state"))
        if summary["grams"] is not None:
            text += ", %d g%s" % (summary["grams"], "" if summary["settled"] else " (moving)")
        elif summary.get("needs_zero"):
            text += ", empty the pan and run NFC_SCALE_TARE"
        elif summary.get("calibrated") is False:
            text += ", not calibrated (NFC_SCALE_TARE, then NFC_SCALE_CALIBRATE GRAMS=)"
        if summary.get("error"):
            text += " (%s)" % summary["error"]
        if self.sent is not None:
            text += "\n  Last weight: %s" % self.sent["message"]
        return text

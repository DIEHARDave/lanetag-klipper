"""The weight frames Bluetooth kitchen scales notify, one notification each,
and how a scale is told apart from other Bluetooth devices nearby. The same
decoders as LaneTag's (src/scale_frames.cpp) and the LaneTag Bridge's.

Formats, as SpoolKid (github.com/marko-p/SpoolKid) documents them from
captures, and Renpho's from ha-renpho-food-scale's PROTOCOL.md:

  Renpho ES-SNG01   55 AA | cmd | len hi | len lo | payload | sum8
                    cmd 14 live / 10 settled, payload int32 BE grams.
                    sum8: low byte of the sum of every byte before it.
  Etekcity ESN00    FE EF C0 A2 | D0 | 05 | sign | hi | lo | unit | stable | sum
                    tenths of a gram BE; sum: low byte of the sum from D0 on;
                    only sign 00 and unit 00 (grams) are read.
  "CA" scales       CA 00 flag lo hi 00 00 00 unit motion xor (11 bytes):
                    grams LE, xor of the 10 bytes before, motion 00 settled,
                    frames with flag set are not read (meaning unknown).
                    CA 00 00 01 hi lo + 10 x 00 (16 bytes, AccuWeight
                    CK780BLE): grams BE, always settled.
  AiLink / Elink    A7 | type(2) | len | payload | sum | 7A, sum: low byte of
                    the sum from type to the end of the payload. Weight
                    payload (len 9): EB seq unit hi lo 6D EA 42 motion, unit
                    03 grams, motion 01 settled. hi/lo are the grams XORed
                    with a per-scale mask: what the scale sends with an
                    empty pan."""

RENPHO = "Renpho"
ETEKCITY = "Etekcity"
CA = "CA"
AILINK = "AiLink"

# Renpho ES-SNG01: weights notified on 1A12, commands (tare) written to
# 1A11, both in service 1A10; its Bluetooth company id (in its
# advertisements) is 0x1A10 too.
RENPHO_SERVICE = 0x1A10
RENPHO_COMMANDS = 0x1A11
RENPHO_TARE = bytes(bytearray([0x55, 0xAA, 0x97, 0x00, 0x01, 0x01, 0x98]))
RENPHO_COMPANY = 0x1A10
RENPHO_POWER_OFF = 0x1B
# The name a Renpho ES-SNG01 gives itself: the default scale to look for.
DEFAULT_NAME = "ES-SNG01"
# TI's firmware update service (Renpho): never subscribed to.
TI_OAD = "f000ffc0-0451-4000-b000-000000000000"


class Frame(object):
    """A weight: grams, or for AiLink the masked value (grams = value ^
    mask); settled: the scale says the weight has settled."""
    __slots__ = ("family", "value", "settled", "masked")

    def __init__(self, family, value, settled, masked=False):
        self.family = family
        self.value = value
        self.settled = settled
        self.masked = masked

    def __repr__(self):
        return "Frame(%s, %d, settled=%s%s)" % (self.family, self.value, self.settled,
                                                ", masked" if self.masked else "")


def _renpho(d):
    if len(d) != 10 or d[0] != 0x55 or d[1] != 0xAA:
        return None
    if d[2] not in (0x10, 0x14):            # settled / live weight
        return None
    if d[3] != 0x00 or d[4] != 0x04:
        return None
    if sum(d[:9]) & 0xFF != d[9]:
        return None
    value = d[5] << 24 | d[6] << 16 | d[7] << 8 | d[8]
    if value & 0x80000000:
        value -= 1 << 32                    # signed: a negative after tare
    return Frame(RENPHO, value, d[2] == 0x10)


def _etekcity(d):
    if len(d) != 12 or d[0] != 0xFE or d[1] != 0xEF or d[2] != 0xC0 or d[3] != 0xA2:
        return None
    if d[4] != 0xD0 or d[5] != 0x05:
        return None
    if sum(d[4:11]) & 0xFF != d[11]:
        return None
    if d[6] != 0x00 or d[9] != 0x00:        # negative, or not grams
        return None
    tenths = d[7] << 8 | d[8]
    return Frame(ETEKCITY, (tenths + 5) // 10, d[10] == 0x01)


def _ca(d):
    if len(d) == 16:
        if d[0] != 0xCA or d[1] != 0 or d[2] != 0 or d[3] != 0x01:
            return None
        if any(d[6:16]):
            return None
        return Frame(CA, d[4] << 8 | d[5], True)
    if len(d) != 11 or d[0] != 0xCA or d[2] != 0:
        return None
    check = 0
    for b in d[:10]:
        check ^= b
    if check != d[10]:
        return None
    # The number does not change with the display unit: always grams.
    return Frame(CA, d[4] << 8 | d[3], d[9] == 0x00)


def _ailink(d):
    n = len(d)
    if n < 6 or d[0] != 0xA7 or d[n - 1] != 0x7A:
        return None
    length = d[3]
    if n != length + 6:
        return None
    if sum(d[1:4 + length]) & 0xFF != d[4 + length]:
        return None
    p = d[4:4 + length]
    if length != 9 or p[0] != 0xEB or p[2] != 0x03:   # weight frame, grams
        return None
    return Frame(AILINK, p[3] << 8 | p[4], p[8] == 0x01, masked=True)


_DECODERS = {0x55: _renpho, 0xFE: _etekcity, 0xCA: _ca, 0xA7: _ailink}


def decode(data):
    """The weight in one notification, or None for anything that is not a
    weight frame in grams of a known family (truncated, bad checksum, other
    commands or units, a negative sign)."""
    if not data:
        return None
    d = bytearray(data)
    decoder = _DECODERS.get(d[0])
    return decoder(d) if decoder is not None else None


def renpho_power_off(data):
    """A Renpho scale saying it turns itself off: its pan is gone."""
    return data is not None and len(data) >= 3 and bytearray(data)[0] == 0x55 \
        and bytearray(data)[2] == RENPHO_POWER_OFF


# Telling a scale apart from other devices nearby, for the list of scales
# the scale page shows. Most likely first.
WHY_WEIGHING = 1        # advertises a weighing service (181D, 181B, FFB0)
WHY_AILINK = 2          # the AiLink module's services
WHY_RENPHO = 3          # Renpho's company id
WHY_NAME = 4            # its name looks like a scale's
WHY_SERIAL = 5          # a serial-bridge service cheap scales use (maybe)
WHY_TEXT = {
    WHY_WEIGHING: "advertises a weighing service",
    WHY_AILINK: "looks like an AiLink scale",
    WHY_RENPHO: "a Renpho device",
    WHY_NAME: "its name looks like a scale",
    WHY_SERIAL: "maybe: a serial service cheap scales use",
}
_SCALE_WORDS = ("scale", "weight", "waage", "balance", "ailink", "etekcity", "chipsea", "renpho",
                "eufy", "kitchen", "es-sng", "esn")
_BLUETOOTH_BASE = "-0000-1000-8000-00805f9b34fb"


def short_uuid(uuid):
    """The 16-bit number of a Bluetooth SIG UUID ("0000181d-0000-1000-8000-
    00805f9b34fb" -> 0x181D), or None for any other UUID."""
    text = str(uuid).lower()
    if len(text) == 36 and text.startswith("0000") and text.endswith(_BLUETOOTH_BASE):
        try:
            return int(text[4:8], 16)
        except ValueError:
            return None
    return None


def rank(name, uuids, companies):
    """Why a device looks like a scale (WHY_*), or 0. name: its name ("" if
    none), uuids: the service UUIDs it advertises, companies: the company
    ids of its manufacturer data."""
    short = set(s for s in (short_uuid(u) for u in uuids or ()) if s is not None)
    if short & set((0x181D, 0x181B, 0xFFB0)):
        return WHY_WEIGHING
    if len(short & set((0xFFE0, 0xFEE0, 0xF0A0))) >= 2:
        return WHY_AILINK
    if RENPHO_COMPANY in set(companies or ()):
        return WHY_RENPHO
    low = (name or "").lower()
    if any(word in low for word in _SCALE_WORDS):
        return WHY_NAME
    if short & set((0xFFE0, 0xFFF0, 0xFEE0, 0xAE00)):
        return WHY_SERIAL
    return 0


def likely(why):
    """A device that is most likely a scale (not only maybe)."""
    return bool(why) and why != WHY_SERIAL


def matches(wanted, name, address, companies):
    """The device is the scale asked for: wanted is a name's start or an
    address (any case). A Renpho scale that has not sent its name yet
    (Renpho puts it in the scan response) counts for the default name."""
    wanted = (wanted or "").strip().lower()
    if not wanted:
        return False
    low = (name or "").lower()
    if low and low.startswith(wanted):
        return True
    if (address or "").lower() == wanted:
        return True
    return not low and wanted == DEFAULT_NAME.lower() and RENPHO_COMPANY in set(companies or ())

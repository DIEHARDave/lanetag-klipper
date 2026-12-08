"""Print options a sliced file carries for LaneTag for Klipper.

LaneTag OrcaSync's export window (Snapmaker U1, Creator 5) writes lines like

    ; lanetag_map = 0:2,1:0
    ; lanetag_bed_level = 1
    ; lanetag_timelapse = 0
    ; lanetag_auto_pa = missing
    ; lanetag_runout = lane1:lane3,lane2:none    (AFC backup lanes, runout.py)

near the top of the G-code. The printer platform reads them when the print
starts. In a .3mf (OrcaSlicer's "Use 3MF instead of G-code") the G-code is
Metadata/plate_<n>.gcode inside the zip.
"""

import re
import zipfile

PRINT_OPTION_RE = re.compile(rb"^;\s*lanetag_([a-z_]+)\s*=\s*(.*?)\s*$")
FILE_HEAD = 64 * 1024
AUTO_PA = ("off", "missing", "always")


def parse_print_options(head):
    """{option: value} from the "; lanetag_<option> = <value>" lines in head (bytes)."""
    options = {}
    for line in head.splitlines():
        match = PRINT_OPTION_RE.match(line.strip())
        if match:
            options[match.group(1).decode("ascii")] = match.group(2).decode("utf-8", "replace").strip().lower()
    return options


def _3mf_head(path, plate):
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        wanted = "Metadata/plate_%d.gcode" % plate
        if wanted not in names:
            gcodes = sorted(n for n in names if n.startswith("Metadata/plate_") and n.endswith(".gcode"))
            if len(gcodes) != 1:
                return b""
            wanted = gcodes[0]
        with archive.open(wanted) as handle:
            return handle.read(FILE_HEAD)


def file_print_options(path, plate=1):
    """The file's print options, from its first 64 KB of G-code (for a .3mf: plate's G-code)."""
    try:
        if str(path).lower().endswith(".3mf"):
            head = _3mf_head(path, plate)
        else:
            with open(path, "rb") as handle:
                head = handle.read(FILE_HEAD)
    except (OSError, zipfile.BadZipFile, KeyError, ValueError):
        return {}
    return parse_print_options(head)


def parse_tool_map(text, heads=4):
    """'0:2,1:0' -> {0: 2, 1: 0} (slicer tool -> toolhead, 0-based); bad pairs are dropped."""
    result = {}
    for pair in str(text or "").split(","):
        tool, _, head = pair.partition(":")
        try:
            tool, head = int(tool), int(head)
        except ValueError:
            continue
        if 0 <= tool < 32 and 0 <= head < heads:
            result[tool] = head
    return result

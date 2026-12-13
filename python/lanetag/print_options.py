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


# OrcaSlicer's config block at the end of the G-code names each tool's filament preset:
#   ; filament_settings_id = "Sunlu PLA+ @C5";"Generic PETG"
# (pressure_advance.py keeps values per preset in the Moonraker DB when Spoolman is off).
PRESETS_RE = re.compile(rb"^;\s*filament_settings_id\s*=\s*(.*?)\s*$")
QUOTED_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')
# A preset kept inside a project is named "<preset>(<project>.3mf)" in the file: the plain name
# is the one OrcaSlicer saves, so values for it match.
PROJECT_SUFFIX_RE = re.compile(r"\s*\([^()]*\.3mf\)\s*$", re.IGNORECASE)


def plain_preset(name):
    """'Bambu PLA Basic @BBL A1(ball.3mf)' -> 'Bambu PLA Basic @BBL A1'."""
    return PROJECT_SUFFIX_RE.sub("", name or "").strip()
FILE_TAIL = 512 * 1024
PROJECT_SETTINGS = "Metadata/project_settings.config"


def parse_presets(text):
    """'"A";"B"' (or A;B) -> ['A', 'B']; empty names stay '' so tool numbers line up."""
    text = text.strip()
    if '"' in text:
        names = [n.replace('\\"', '"') for n in QUOTED_RE.findall(text)]
    else:
        names = [n.strip() for n in text.split(";")]
    return [plain_preset(n) for n in names]


def _gcode_presets(data):
    found = None
    for line in data.splitlines():
        match = PRESETS_RE.match(line.strip())
        if match:
            found = parse_presets(match.group(1).decode("utf-8", "replace"))
    return found


def _tail(handle, size=FILE_TAIL):
    handle.seek(0, 2)
    handle.seek(max(0, handle.tell() - size))
    return handle.read()


def file_filament_presets(path, plate=1):
    """The filament preset name of each slicer tool (index = tool), else []. A .gcode file:
    its config block near the end; a .3mf: project_settings.config, else the plate's G-code."""
    try:
        if str(path).lower().endswith(".3mf"):
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
                if PROJECT_SETTINGS in names:
                    import json
                    with archive.open(PROJECT_SETTINGS) as handle:
                        found = json.load(handle).get("filament_settings_id")
                    if isinstance(found, list):
                        return [plain_preset(str(n or "")) for n in found]
                wanted = "Metadata/plate_%d.gcode" % plate
                if wanted not in names:
                    return []
                with archive.open(wanted) as handle:
                    return _gcode_presets(handle.read()) or []
        with open(path, "rb") as handle:
            return _gcode_presets(_tail(handle)) or []
    except (OSError, zipfile.BadZipFile, KeyError, ValueError, AttributeError):
        return []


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

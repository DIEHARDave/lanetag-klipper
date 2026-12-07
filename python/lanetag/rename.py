"""File helpers for the move from the old names (ff_nfc, flsun_nfc) to
lanetag_klipper (names.py). The platforms' migrate_name uses them on the
printer's own config files; every helper does nothing when there is
nothing left to change, so a migration can run at every start.

Each changed file keeps its first version as <file>.before-lanetag_klipper."""

import logging
import os
import re
import shutil
import sys

from .names import NAME

LOGGER = logging.getLogger(NAME)
BACKUP_SUFFIX = ".before-" + NAME


def rename_sections(text, old, new=NAME):
    """Config section headers [old] become [new] (a comment after the
    header stays). Returns (text, count)."""
    pattern = re.compile(r"^(\s*)\[" + re.escape(old) + r"\](?=\s*(?:[#;].*)?$)", re.M)
    return pattern.subn(r"\1[" + new + "]", text)


def replace_include(text, old, new):
    """[include old] lines become [include new]. Returns (text, count)."""
    pattern = re.compile(r"^(\s*)\[include\s+" + re.escape(old) + r"\s*\]", re.M)
    return pattern.subn(lambda m: m.group(1) + "[include " + new + "]", text)


def replace_in_includes(text, old, new):
    """Within [include ...] lines, the text old becomes new (a folder in
    the included path). Returns (text, count)."""
    count = [0]

    def sub(m):
        if old not in m.group(0):
            return m.group(0)
        count[0] += 1
        return m.group(0).replace(old, new)
    text = re.sub(r"^\s*\[include\s+[^\]\n]*\]", sub, text, flags=re.M)
    return text, count[0]


def rename_update_entry(text, old_names, folder_old, folder_new, new=NAME):
    """Moonraker [update_manager <old>] sections whose path is in the plugin
    folder (folder_old or folder_new, as a path part) become
    [update_manager new], with the path moved to folder_new. A section
    already named new only gets its path moved. Returns (text, count);
    nothing changes when the new name is already taken by another section."""
    lines = text.splitlines(True)
    headers = [i for i, line in enumerate(lines) if re.match(r"\s*\[", line)] + [len(lines)]
    sections = []   # (start, end, name)
    for n, i in enumerate(headers[:-1]):
        m = re.match(r"\s*\[update_manager\s+([^\]\s]+)\s*\]", lines[i])
        if m:
            sections.append((i, headers[n + 1], m.group(1)))
    folder_re = re.compile(r"(/)(" + re.escape(folder_old) + r"|" + re.escape(folder_new)
                           + r")(/?\s*)$")
    count = 0
    ours = []
    for start, end, name in sections:
        if name not in tuple(old_names) + (new,):
            continue
        for i in range(start + 1, end):
            m = re.match(r"(\s*path\s*[:=]\s*)(.*?)(\s*)$", lines[i])
            if m and folder_re.search(m.group(2)):
                ours.append((start, end, name, i))
                break
    taken = [s for s in sections if s[2] == new and s[0] not in [o[0] for o in ours]]
    if taken:
        return text, 0
    # One entry takes the name: the one that has it, else the first
    for start, end, name, path_line in [o for o in ours if o[2] == new] or ours[:1]:
        if name != new:
            lines[start] = re.sub(r"\[update_manager\s+[^\]\s]+\s*\]",
                                  "[update_manager " + new + "]", lines[start], count=1)
            count += 1
        m = re.match(r"(\s*path\s*[:=]\s*)(.*?)(\s*)$", lines[path_line])
        value = folder_re.sub(lambda f: f.group(1) + folder_new + f.group(3), m.group(2))
        if value != m.group(2):
            lines[path_line] = m.group(1) + value + m.group(3)
            count += 1
    return "".join(lines), count


def rewrite_file(path, change):
    """Run change(text) -> (text, count) on the file; write it back when
    something changed, keeping the first version as a backup. Returns
    whether the file changed. A missing file is left alone."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return False
    new, count = change(text)
    if not count or new == text:
        return False
    backup = path + BACKUP_SUFFIX
    if not os.path.exists(backup):
        shutil.copy2(path, backup)
    tmp = path + "." + NAME + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(new)
    shutil.copymode(path, tmp)
    os.replace(tmp, path)
    LOGGER.info("%s: %s updated for the new name (backup %s)", NAME, path, backup)
    return True


def link(target, path, folders=()):
    """Make path a symlink to target. A dead link, or one into target's own
    folder or one of folders (the plugin's old place), is replaced; a
    working link elsewhere or a real file is not (OSError). Returns whether
    the link changed."""
    if os.path.islink(path):
        current = os.readlink(path)
        if current == target:
            return False
        if os.path.exists(path):
            real = os.path.realpath(path)
            if real == os.path.realpath(target):
                return False
            mine = (os.path.dirname(os.path.realpath(target)),) + tuple(folders)
            if not _inside(real, mine):
                raise OSError("%s links to %s, not this plugin" % (path, current))
        os.remove(path)
    elif os.path.exists(path):
        raise OSError("%s exists and is not a link" % path)
    os.symlink(target, path)
    LOGGER.info("%s: linked %s -> %s", NAME, path, target)
    return True


def unlink_into(path, folders):
    """Remove the symlink path if it is dead or points into one of the
    folders. Returns whether it was removed."""
    if not os.path.islink(path):
        return False
    target = os.readlink(path)
    if not os.path.isabs(target):
        target = os.path.join(os.path.dirname(path), target)
    if not os.path.exists(path) or _inside(os.path.normpath(target), folders):
        os.remove(path)
        LOGGER.info("%s: removed the old link %s", NAME, path)
        return True
    return False


def _inside(path, folders):
    for folder in folders:
        folder = os.path.normpath(folder)
        if path == folder or path.startswith(folder.rstrip("/") + "/"):
            return True
    return False


def add_line(path, line):
    """Append line to a file (git's info/exclude) unless it is there.
    Returns whether it was added."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        if not os.path.isdir(os.path.dirname(path)):
            return False
        text = ""
    if line in text.splitlines():
        return False
    with open(path, "a", encoding="utf-8") as f:
        if text and not text.endswith("\n"):
            f.write("\n")
        f.write(line + "\n")
    return True


def running_extras_dir():
    """The klippy/extras folder of the Klipper that runs this, or None."""
    extras = sys.modules.get("extras")
    path = getattr(extras, "__path__", None)
    return list(path)[0] if path else None


def result(changed, notes=(), moonraker=False):
    """What a platform's migrate_name returns: None when nothing changed,
    else a Klipper restart (and Moonraker's when its config changed)."""
    if not changed:
        return {"notes": list(notes)} if notes else None
    return {"restart": True, "moonraker": moonraker, "notes": list(notes)}

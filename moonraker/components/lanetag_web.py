# LaneTag for Klipper's web page: the scale page (web/scale.html) at
# /server/lanetag/scale, and a "LaneTag scale" entry in Mainsail's sidebar
# (config/.theme/navi.json).
#
# The page itself talks to Klipper: Moonraker passes /printer/lanetag_klipper/scale
# to LaneTag for Klipper's scale endpoint. This component only serves the
# page, so it needs no update when the page changes (it reads the file for
# each request).
#
# [lanetag_web]
# sidebar_link: True
#   False: no entry in Mainsail's sidebar (and an existing one is removed).
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import json
import logging
import os
import subprocess

LOG = "lanetag_web:"
PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
PAGE = os.path.join(PLUGIN_DIR, "web", "scale.html")
PAGE_PATH = "/server/lanetag/scale"
NAVI_TITLE = "LaneTag scale"
# mdi-scale-balance
NAVI_ICON = ("M12,3C10.73,3 9.6,3.8 9.18,5H3V7H4.95L2,14C1.53,16 3,17 5.5,17C8,17 9.56,16 "
             "9,14L6.05,7H9.17C9.5,7.85 10.15,8.5 11,8.83V20H2V22H22V20H13V8.82C13.85,8.5 "
             "14.5,7.85 14.82,7H17.95L15,14C14.53,16 16,17 18.5,17C21,17 22.56,16 22,14L19.05,"
             "7H21V5H14.83C14.4,3.8 13.27,3 12,3M12,5A1,1 0 0,1 13,6A1,1 0 0,1 12,7A1,1 0 0,1 "
             "11,6A1,1 0 0,1 12,5M5.5,10.25L7,14H4L5.5,10.25M18.5,10.25L20,14H17L18.5,10.25Z")
MISSING = ("<!doctype html><meta charset=\"utf-8\"><title>LaneTag scale</title>"
           "<p>The scale page (%s) is missing: reinstall LaneTag for Klipper.</p>")


def sidebar_entry(config_dir, want):
    """Adds (or, want False, removes) the entry in Mainsail's
    config/.theme/navi.json, keeping the others. .theme may be a theme
    plugin's folder (FF_Themes): navi.json then stays out of that repo's
    git status (.git/info/exclude), unless the theme tracks its own
    navi.json, which is left alone. Returns what it did, "" if nothing."""
    theme = os.path.join(config_dir, ".theme")
    if not os.path.isdir(theme):
        if not want:
            return ""
        os.makedirs(theme, exist_ok=True)
    real = os.path.realpath(theme)
    navi = os.path.join(real, "navi.json")
    repo, d = "", real
    while d and d != os.path.dirname(d):
        if os.path.isdir(os.path.join(d, ".git")):
            repo = d
            break
        d = os.path.dirname(d)
    rel = os.path.relpath(navi, repo).replace(os.sep, "/") if repo else ""
    if repo:
        try:
            tracked = subprocess.run(["git", "-C", repo, "ls-files", "--error-unmatch", rel],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        except OSError:
            tracked = False
        if tracked:
            return "%s belongs to the theme in %s; sidebar link not added" % (rel, repo)
    entries = []
    if os.path.exists(navi):
        try:
            with open(navi, encoding="utf-8") as f:
                entries = json.load(f)
        except (OSError, ValueError) as e:
            return "navi.json unreadable (%s); sidebar link not added" % e
        if not isinstance(entries, list):
            return "navi.json isn't a list; sidebar link not added"
    others = [e for e in entries
              if not (isinstance(e, dict) and str(e.get("href", "")).startswith(PAGE_PATH))]
    new = others + ([{"title": NAVI_TITLE, "href": PAGE_PATH, "target": "_blank",
                      "position": 86, "icon": NAVI_ICON}] if want else [])
    if new == entries or (not new and not os.path.exists(navi)):
        return ""
    if new:
        tmp = navi + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(new, f, indent=2)
            f.write("\n")
        os.replace(tmp, navi)
    else:
        os.remove(navi)
    if repo and want:
        exclude = os.path.join(repo, ".git", "info", "exclude")
        os.makedirs(os.path.dirname(exclude), exist_ok=True)
        lines = open(exclude).read().splitlines() if os.path.exists(exclude) else []
        if "/" + rel not in lines:
            with open(exclude, "a") as f:
                f.write(("" if not lines or lines[-1] == "" else "\n") + "/" + rel + "\n")
    return "Mainsail sidebar link %s %s" % ("added to" if want else "removed from", navi)


class LanetagWeb:
    def __init__(self, config):
        self.server = config.get_server()
        self.sidebar_link = config.getboolean("sidebar_link", True)
        try:
            self.server.register_endpoint(
                PAGE_PATH, ["GET"], self._ep_page, transports=["http"], wrap_result=False,
                content_type="text/html; charset=UTF-8", auth_required=False)
        except TypeError:
            # Moonraker before 0.9 can't serve a page from a component.
            logging.info("%s this Moonraker can't serve the scale page", LOG)
            self.sidebar_link = False
        try:
            config_dir = self.server.lookup_component("file_manager").get_directory("config")
            done = sidebar_entry(config_dir, self.sidebar_link) if config_dir else ""
            if done:
                logging.info("%s %s", LOG, done)
        except Exception as e:
            logging.info("%s sidebar link: %s", LOG, e)

    async def _ep_page(self, web_request):
        try:
            with open(PAGE, encoding="utf-8") as f:
                return f.read()
        except OSError:
            return MISSING % PAGE


def load_component(config):
    return LanetagWeb(config)


if __name__ == "__main__":
    # The uninstallers (moonraker/link.sh): python3 lanetag_web.py
    # remove-sidebar CONFIG_DIR
    import sys
    if len(sys.argv) != 3 or sys.argv[1] != "remove-sidebar":
        sys.exit("usage: lanetag_web.py remove-sidebar CONFIG_DIR")
    done = sidebar_entry(sys.argv[2], False)
    if done:
        print("lanetag_klipper: %s" % done)

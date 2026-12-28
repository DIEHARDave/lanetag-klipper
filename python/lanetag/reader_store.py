"""Where the reader is: the port a user picked (NFC_FIND_READER, the ports
endpoint, the web page or the screen), kept in Moonraker's database:

    namespace lanetag_klipper
      reader: {"device": str, "scale_device": str,
               "search": "done", "scale_search": "done"}

device / scale_device: the tag reader's and the scale bridge's ports, by
their /dev/serial/by-id name where there is one. search / scale_search:
the one-time search is over. Until version 0.15 the search probed every
port on a known USB-serial chip; an install that ran that way gets that
search once more, and keeps the port it finds, so it goes on working
without a pick. After that only CCID readers and LaneTag Bridges that name
themselves are found by themselves. A device: in the config wins over a
saved port.
"""

import json
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request

NAMESPACE = "lanetag_klipper"
KEY = "reader"
TIMEOUT = 5.

# Signs of an install that ran before 0.15 (and so may rely on the old
# search): save_variables keys and the Moonraker database namespace only
# lanetag-klipper writes (local_spools is new in 0.15).
OLD_VARIABLE_PREFIXES = ("lanetag_", "ff_nfc_", "flsun_nfc_")
OLD_NAMESPACES = ("lanetag_pa",)
# A default install may have written neither. Its git clone still knows which
# versions it had checked out: one without this commit (the strict search,
# in 0.15.0) ran the old search.
STRICT_COMMIT = "cd5f0deb970f1708358afe283233ecdd6cae8ce3"
# The clone's oldest checkouts to look at. The first can be newer than the
# version that ran: Kiln OS clones main, then checks out its listed version.
OLDEST_CHECKOUTS = 5


class StoreError(IOError):
    pass


def old_install(variables, namespaces):
    """True when save_variables keys or Moonraker namespaces show the
    plugin ran here before 0.15."""
    for name in variables or ():
        if str(name).lower().startswith(OLD_VARIABLE_PREFIXES):
            return True
    return any(name in OLD_NAMESPACES for name in namespaces or ())


def old_checkout(folder):
    """True when the plugin's git clone had a version from before 0.15
    checked out (its HEAD log). False when that can't be told: no clone, no
    git, no log."""
    commits = []
    try:
        with open(os.path.join(folder, ".git", "logs", "HEAD"), encoding="utf-8",
                  errors="replace") as log:
            for line in log:
                for commit in line.split(" ", 2)[:2]:
                    if commit.strip("0") and commit not in commits:
                        commits.append(commit)
                if len(commits) >= OLDEST_CHECKOUTS:
                    break
    except OSError:
        return False
    for commit in commits[:OLDEST_CHECKOUTS]:
        try:
            # safe.directory: the clone may belong to another user.
            code = subprocess.run(
                ["git", "-c", "safe.directory=*", "-C", folder, "merge-base",
                 "--is-ancestor", STRICT_COMMIT, commit],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=TIMEOUT).returncode
        except (OSError, subprocess.SubprocessError):
            return False
        if code == 1:       # 0: has the strict search; others: git can't tell
            return True
    return False


class ReaderStore(object):
    """Reads and writes the reader record (reader thread)."""

    timeout = TIMEOUT

    def __init__(self, moonraker_url):
        self.base = moonraker_url.rstrip("/") + "/server/database"

    def _request(self, method, path, query=None, body=None):
        url = self.base + path + ("?" + urllib.parse.urlencode(query) if query else "")
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(url, data=data, method=method,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.load(response)
        except urllib.error.HTTPError:
            raise
        except Exception as exc:
            raise StoreError(str(exc))

    def load(self):
        """The record ({} when none was saved). Raises StoreError when
        Moonraker does not answer."""
        try:
            reply = self._request("GET", "/item", {"namespace": NAMESPACE, "key": KEY})
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {}
            raise StoreError(str(exc))
        value = (reply.get("result") or {}).get("value")
        return dict(value) if isinstance(value, dict) else {}

    def save(self, record):
        try:
            self._request("POST", "/item", body={"namespace": NAMESPACE, "key": KEY,
                                                 "value": record})
        except urllib.error.HTTPError as exc:
            raise StoreError(str(exc))

    def namespaces(self):
        try:
            reply = self._request("GET", "/list")
        except urllib.error.HTTPError as exc:
            raise StoreError(str(exc))
        return list((reply.get("result") or {}).get("namespaces") or [])

"""Zmod's update entry must be named after the plugin's folder (ff_nfc)."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from ffnfc.platforms.zmod import fix_update_entry  # noqa: E402

RENAMED = """[update_manager zmod]
type: git_repo
path: /root/printer_data/config/mod_data/plugins/zmod

[update_manager lanetag-klipper]
type: git_repo
channel: stable
path: /root/printer_data/config/mod_data/plugins/ff_nfc
origin: https://github.com/DIEHARDave/lanetag-klipper.git

[update_manager printwarden]
path: /root/printer_data/config/mod_data/plugins/printwarden
"""


def test_renames_back_once(tmp_path):
    conf = tmp_path / "user.moonraker.conf"
    conf.write_text(RENAMED, encoding="utf-8")
    assert fix_update_entry(str(conf)) is True
    text = conf.read_text(encoding="utf-8")
    assert "[update_manager ff_nfc]" in text and "lanetag-klipper]" not in text
    assert text == RENAMED.replace("[update_manager lanetag-klipper]", "[update_manager ff_nfc]")
    assert (tmp_path / "user.moonraker.conf.before-ff_nfc-entry").read_text(encoding="utf-8") == RENAMED
    assert fix_update_entry(str(conf)) is False


def test_leaves_other_entries(tmp_path):
    conf = tmp_path / "user.moonraker.conf"
    # A lanetag-klipper entry for another folder is someone's own: left alone
    other = RENAMED.replace("plugins/ff_nfc", "plugins/elsewhere")
    conf.write_text(other, encoding="utf-8")
    assert fix_update_entry(str(conf)) is False and conf.read_text(encoding="utf-8") == other
    # Both names present: nothing to do
    both = RENAMED + "\n[update_manager ff_nfc]\npath: x\n"
    conf.write_text(both, encoding="utf-8")
    assert fix_update_entry(str(conf)) is False
    assert fix_update_entry(str(tmp_path / "missing.conf")) is False

"""The plugin's names.

Up to v0.11 the Klipper section, module, object and endpoints were ff_nfc
([flsun_nfc] on the FLSUN T1), and the Zmod and Kiln OS plugin folder was
ff_nfc. v0.12.0 renamed all of them lanetag_klipper. The old names are still
read where an older install left them (sections, endpoints, lane_data keys,
save_variables), and each platform moves its own install over once
(migrate_name in platforms/)."""

NAME = "lanetag_klipper"
LEGACY_NAMES = ("ff_nfc", "flsun_nfc")
# The plugin's webhooks endpoints answer under both prefixes: LaneTag
# Station Wi-Fi firmware before the rename calls /printer/ff_nfc/<name>.
ENDPOINT_PREFIXES = (NAME, "ff_nfc")

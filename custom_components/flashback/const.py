"""Constants for the Flashback camera integration."""

DOMAIN = "flashback"
COMPANY_ID = 0x0C16
MODELS = {309: "ONE35", 310: "ONE35 V2", 373: "ONE75"}

CONF_SSID = "ssid"
CONF_TOKEN = "token"  # noqa: S105

# Entry options, changed by the entities.
OPT_AUTOMATIC = "automatic"
OPT_PRESET = "preset"
# Photos left on the roll after the last fetch, to notice new photos.
OPT_PHOTOS_LEFT = "photos_left"
# Originals that still need a preset version.
OPT_TO_DEVELOP = "to_develop"

NO_PRESET = "none"
DEFAULT_PRESET = "disposable"
PRESETS = [
    NO_PRESET,
    "disposable",
    "point_shoot",
    "rangefinder",
    "monochrome",
    "flashback_classic",
]

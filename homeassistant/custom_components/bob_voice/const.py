"""Constants for Bob voice."""

DOMAIN = "bob_voice"
CONF_DEVICE = "device"
DEFAULT_URL = "http://omi-ingest-main.omi-ingest.svc.cluster.local:8080"
DEFAULT_DEVICE = "voice-pe"
PATH = "/v1/voice/text-turn"
HEARING_PATH = "/v1/voice/hearing"
TIMEOUT_S = 35  # omi-ingest answers within OMI_ROOM_WAIT_S (20 s) by itself
QUIET_END_S = 1.0

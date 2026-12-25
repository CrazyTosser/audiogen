import os
from pathlib import Path

from . import store


ROOT = Path(os.getenv("DATA_DIR", "."))
OUT = ROOT / "output" / "studio"
WINDOWS = os.name == "nt"


def load_voices(*, readonly=False):
    global VOICE_LABELS, VOICES
    VOICE_LABELS = store.catalog("windows" if WINDOWS else "qwen", readonly=readonly)
    VOICES = list(VOICE_LABELS)


load_voices(readonly=True)

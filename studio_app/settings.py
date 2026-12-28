import os
from pathlib import Path
from threading import RLock

from . import store


ROOT = Path(os.getenv("DATA_DIR", "."))
OUT = ROOT / "output" / "studio"
WINDOWS = os.name == "nt"
_catalog_lock = RLock()


def load_voices(*, readonly=False):
    global VOICE_LABELS, VOICES, VOICE_KINDS
    with _catalog_lock:
        labels = store.catalog("windows" if WINDOWS else "qwen", readonly=readonly)
        kinds = dict.fromkeys(labels, "builtin")
        if not WINDOWS:
            designed = store.designed_catalog(readonly=readonly)
            labels.update(designed)
            kinds.update(dict.fromkeys(designed, "designed"))
        VOICE_LABELS, VOICES, VOICE_KINDS = labels, list(labels), kinds


def voice_catalog():
    with _catalog_lock:
        return dict(voices=VOICES, voiceLabels=VOICE_LABELS, voiceKinds=VOICE_KINDS)


load_voices(readonly=True)

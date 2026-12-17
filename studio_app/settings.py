import os
from pathlib import Path


ROOT = Path(os.getenv("DATA_DIR", "."))
OUT = ROOT / "output" / "studio"
WINDOWS = os.name == "nt"
VOICES = ["Irina", "Pavel"] if WINDOWS else ["Ryan", "Vivian", "Aiden", "Serena"]

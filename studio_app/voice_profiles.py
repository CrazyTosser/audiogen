"""Immutable reference recordings for voices created in the studio."""

import hashlib
import logging
import re
import shutil
import unicodedata
import uuid
import wave
from datetime import datetime, timezone
from pathlib import Path

from . import settings, store

log = logging.getLogger("audiogen")


def is_designed(voice):
    return voice.startswith("design_")


def _variant_key(draft_id, variant_id):
    if not all(isinstance(s, str) and s and "\0" not in s for s in (draft_id, variant_id)):
        raise ValueError("Неизвестный вариант голоса.")
    return hashlib.sha256(f"{draft_id}\0{variant_id}".encode()).hexdigest()


def saved(draft_id, variant_id):
    result = store.saved_profile(_variant_key(draft_id, variant_id))
    if result and result["id"] not in settings.VOICES:
        settings.load_voices()
    return result


def _checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _validate_wav(path):
    try:
        with wave.open(str(path), "rb") as wav:
            size = wav.getnframes() * wav.getnchannels() * wav.getsampwidth()
            if size and len(wav.readframes(wav.getnframes())) == size:
                return
    except (wave.Error, EOFError):
        pass
    raise ValueError("Образец пуст или повреждён. Выберите другой вариант.")


def save(draft_id, variant_id, name, description, ref_text, wav_path,
         design_revision, base_revision):
    existing = saved(draft_id, variant_id)
    if existing:
        return existing
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
        raise ValueError("Название голоса должно содержать от 1 до 60 символов.")
    name = unicodedata.normalize("NFC", name.strip())
    name_key = name.casefold()
    builtins = store.catalog("qwen")
    if name_key in {s.casefold() for s in (*builtins, *builtins.values())}:
        raise ValueError("Такое название голоса уже занято.")

    voice = "design_" + uuid.uuid4().hex
    relative = Path("voices") / voice / "reference.wav"
    target = settings.OUT / relative
    target.parent.mkdir(parents=True)
    staged = target.with_name(".reference.tmp")
    try:
        shutil.copyfile(wav_path, staged)
        _validate_wav(staged)
        profile = dict(
            id=voice,
            name=name,
            name_key=name_key,
            description=description,
            ref_text=ref_text,
            wav_path=relative.as_posix(),
            sha256=_checksum(staged),
            design_revision=design_revision,
            base_revision=base_revision,
            created_at=datetime.now(timezone.utc).isoformat(),
            variant_id=_variant_key(draft_id, variant_id),
        )
        result = store.register_profile(profile, lambda: staged.replace(target))
    finally:
        staged.unlink(missing_ok=True)
        if not target.exists():
            target.parent.rmdir()
    settings.load_voices()
    return result


def resolve(voice):
    profile = store.profile(voice)
    if not profile:
        raise ValueError("Созданный голос не найден.")
    path = settings.OUT / "voices" / voice / "reference.wav"
    try:
        if (
            not re.fullmatch(r"design_[0-9a-f]{32}", voice)
            or profile["wav_path"] != path.relative_to(settings.OUT).as_posix()
            or _checksum(path) != profile["sha256"]
        ):
            raise ValueError("Контрольная сумма или путь не совпадают.")
    except (ValueError, OSError) as exc:
        raise ValueError(
            f"Эталон голоса «{profile['name']}» отсутствует или повреждён. "
            "Восстановите его из резервной копии."
        ) from exc
    return path, profile["ref_text"]


def cleanup():
    """Only before accepting work. Preserve unpublished WAVs for manual recovery."""
    known = store.designed_catalog()
    for folder in (settings.OUT / "voices").glob("design_*"):
        if not re.fullmatch(r"design_[0-9a-f]{32}", folder.name) or folder.is_symlink():
            continue
        try:
            (folder / ".reference.tmp").unlink(missing_ok=True)
            if folder.name not in known and (folder / "reference.wav").is_file():
                log.warning("Эталон вне каталога оставлен для восстановления: %s", folder)
        except OSError:
            log.warning("Не удалось очистить временный файл эталона: %s", folder)

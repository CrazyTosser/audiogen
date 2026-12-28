"""Механизмы диагностики границ глав без записи."""

import re
from collections import Counter
from hashlib import sha256

from . import projects, store, settings
from .library import books


def check_boundaries_without_writing(book_name, voice, chapters_info):
    """
    Проверить границы глав без записи в файлы.
    
    Args:
        book_name: название книги
        voice: голос для проверки
        chapters_info: информация о главах
        
    Returns:
        dict: результат проверки границ
        
    Raises:
        ValueError: если границы не подтверждены
    """
    book = books()[book_name]
    raw = book.read_bytes()
    rules = {}
    
    # Получаем информацию о проекте без фактической записи
    digest = sha256(raw)
    
    error = "Границы глав не подтверждены. Нельзя безопасно привязать записи."
    
    # Проверяем, нет ли других глав с тем же ключом в проектах
    for key, n in store.chapters_after(book_name, voice, len(chapters_info)):
        project_key = projects.project_key(book, voice, n, rules, digest, readonly=True)
        if key.split("/")[0] == project_key:
            raise ValueError(error)
    
    # Проверяем уникальные фрагменты (anchors) для подтверждения границ
    counts = Counter(text for item in chapters_info.values()
                     for text in {row["text"] for row in item["fresh"]})
    
    for item in chapters_info.values():
        state = item.get("state")
        if not state:
            continue
            
        base = state.get("normalization") or {}
        if base.get("source"):
            # Если у проекта есть источник, проверяем его соответствие
            if base["source"] != item["meta"]["source"]:
                raise ValueError(error)
            continue
            
        anchors = {row["text"] for row in item["fresh"] if counts[row["text"]] == 1}
        if not any(row["text"] in anchors for row in state["rows"]):
            raise ValueError(error)
    
    return {"valid": True, "message": "Границы глав подтверждены"}


def diagnose_boundary_conflicts(book_name, voice, chapters_info):
    """
    Диагностика конфликтов границ без записи.
    
    Args:
        book_name: название книги
        voice: голос для проверки
        chapters_info: информация о главах
        
    Returns:
        dict: информация о возможных конфликтах
    """
    conflicts = []
    
    # Проверяем, есть ли конфликтующие ключи проектов
    book = books()[book_name]
    raw = book.read_bytes()
    rules = {}
    digest = sha256(raw)
    
    for key, n in store.chapters_after(book_name, voice, len(chapters_info)):
        project_key = projects.project_key(book, voice, n, rules, digest, readonly=True)
        if key.split("/")[0] == project_key:
            conflicts.append({
                "type": "project_conflict",
                "chapter": n,
                "message": f"Конфликт с проектом главы {n}"
            })
    
    # Проверяем уникальность фрагментов
    counts = Counter(text for item in chapters_info.values()
                     for text in {row["text"] for row in item["fresh"]})
    
    for chapter_num, item in chapters_info.items():
        state = item.get("state")
        if not state:
            continue
            
        base = state.get("normalization") or {}
        if base.get("source"):
            # Если у проекта есть источник, это не конфликт
            continue
            
        anchors = {row["text"] for row in item["fresh"] if counts[row["text"]] == 1}
        if not any(row["text"] in anchors for row in state["rows"]):
            conflicts.append({
                "type": "boundary_conflict",
                "chapter": chapter_num,
                "message": f"Границы главы {chapter_num} не подтверждены"
            })
    
    return {"conflicts": conflicts, "has_conflicts": bool(conflicts)}


def validate_boundary_consistency(book_name, voice, chapters_info):
    """
    Проверить согласованность границ глав.
    
    Args:
        book_name: название книги
        voice: голос для проверки
        chapters_info: информация о главах
        
    Returns:
        dict: результаты проверки согласованности
    """
    try:
        result = check_boundaries_without_writing(book_name, voice, chapters_info)
        conflicts = diagnose_boundary_conflicts(book_name, voice, chapters_info)
        
        return {
            "valid": True,
            "consistency": True,
            "boundary_check": result,
            "conflicts": conflicts["conflicts"]
        }
    except ValueError as e:
        return {
            "valid": False,
            "consistency": False,
            "error": str(e),
            "boundary_check": {"valid": False, "message": str(e)},
            "conflicts": []
        }
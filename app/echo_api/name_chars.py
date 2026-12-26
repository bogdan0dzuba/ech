"""Невидимые символы форматирования в публичных названиях и именах."""
import unicodedata


def has_format_char(text: str) -> bool:
    return any(unicodedata.category(char) == "Cf" for char in text)

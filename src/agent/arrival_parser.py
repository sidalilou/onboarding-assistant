"""Lecture d'une déclaration d'arrivée écrite en langage naturel par le technicien.

L'extraction est déterministe (expressions régulières) ; le modèle peut compléter les champs manquants,
mais chaque valeur est revalidée ici et le technicien confirme toujours un aperçu avant la création.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, timedelta
from typing import Any

MONTHS = ('janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet', 'août', 'septembre', 'octobre',
          'novembre', 'décembre')
DAYS = ('lundi', 'mardi', 'mercredi', 'jeudi', 'vendredi', 'samedi', 'dimanche')
NAME = r"[A-ZÀ-Ý][\w'’-]+(?:\s+(?:de\s+|du\s+|le\s+|la\s+)?[A-ZÀ-Ý][\w'’-]+){0,3}"
STOP = r"(?=\s*(?:,|;|\.(?:\s|$)|$|\s+(?:le|au|à|site|lieu|bureau|manager|responsable|service|direction|équipe|pour)\b))"
ARRIVAL_INTENT = re.compile(r"d[ée]clar|nouvel(?:le)?\s+arriv|nouveau\s+dossier|nouvelle\s+arriv|arriv[ée]e\s+(?:de|d['’])"
                            r"|onboard", re.I)
FIELD_LIMIT = 80


def _fold(text: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFD', text) if unicodedata.category(c) != 'Mn').lower()


def long_date(value: str | date | None) -> str:
    """`2027-01-05` → « mardi 5 janvier 2027 »."""
    if not value:
        return 'date à confirmer'
    day = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
    return f"{DAYS[day.weekday()]} {'1er' if day.day == 1 else day.day} {MONTHS[day.month - 1]} {day.year}"


def _date(text: str, today: date) -> date | None:
    folded = _fold(text)
    if re.search(r"\bdemain\b", folded):
        return today + timedelta(days=1)
    months = [_fold(m) for m in MONTHS]
    m = re.search(r"\b(\d{1,2})(?:er)?\s+(" + '|'.join(months) + r")(?:\s+(\d{4}))?", folded)
    if m:
        day, month, year = int(m.group(1)), months.index(m.group(2)) + 1, m.group(3)
    else:
        m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", folded)
        if m:
            year, month, day = m.group(1), int(m.group(2)), int(m.group(3))
        else:
            m = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", folded)
            if not m:
                return None
            day, month, year = int(m.group(1)), int(m.group(2)), m.group(3)
    try:
        if year:
            value = int(year)
            return date(value + 2000 if value < 100 else value, month, day)
        candidate = date(today.year, month, day)
        return candidate if candidate >= today else date(today.year + 1, month, day)
    except ValueError:
        return None


def _field(pattern: str, text: str, flags: int = re.I) -> str | None:
    m = re.search(pattern, text, flags)
    if not m:
        return None
    value = re.sub(r"\s+", ' ', m.group('v')).strip(" '’\"")
    return value[:FIELD_LIMIT] or None


def parse_arrival(text: str, today: date) -> dict[str, Any]:
    """Champs reconnus : name, arrivalDate (ISO), department, location, manager (nom libre)."""
    # Les noms propres doivent garder leur majuscule : seule la partie mot-clé ignore la casse.
    name = (_field(rf"(?i:arriv[ée]e\s+(?:de\s+|d['’]\s*))(?P<v>{NAME})", text, 0)
            or _field(rf"(?i:(?:arrivant|arrivante|collaborat(?:eur|rice)|recrue)\s*:?\s+)(?P<v>{NAME})", text, 0))
    day = _date(text, today)
    return {
        'name': name,
        'arrivalDate': day.isoformat() if day else None,
        'department': _field(r"(?:service|direction|équipe|equipe|département|departement|pôle|pole)\s*:?\s+"
                             rf"(?:de\s+la\s+|du\s+|des\s+|de\s+l['’]|de\s+)?(?P<v>[^,;.]+?){STOP}", text),
        'location': _field(rf"(?:site|lieu|bureau|localisation)\s*:?\s+(?:de\s+|d['’])?(?P<v>[^,;.]+?){STOP}", text)
                    or _field(rf"\bà\s+(?P<v>[A-ZÀ-Ý][\w'’-]+(?:[\s-]+[A-ZÀ-Ý][\w'’-]+){{0,3}}){STOP}", text, 0),
        'manager': _field(rf"(?i:(?:manager|responsable|n\+1)\s*:?\s+)(?P<v>{NAME})", text, 0),
    }


def clean_arrival(raw: dict[str, Any], today: date) -> tuple[dict[str, Any], list[str]]:
    """Valide les champs (extraits ou proposés par le modèle) ; retourne les champs propres et ceux manquants."""
    out: dict[str, Any] = {}
    name = raw.get('name')
    if isinstance(name, str) and 2 <= len(name.strip()) <= FIELD_LIMIT and re.fullmatch(r"[\w'’ .-]+", name.strip()):
        out['name'] = ' '.join(name.split())
    when = raw.get('arrivalDate')
    try:
        day = date.fromisoformat(str(when)[:10]) if when else None
    except ValueError:
        day = None
    if day and today - timedelta(days=7) <= day <= today + timedelta(days=366):
        out['arrivalDate'] = day.isoformat()
    for key in ('department', 'location', 'manager'):
        value = raw.get(key)
        if isinstance(value, str) and value.strip() and len(value) <= FIELD_LIMIT and '\n' not in value:
            out[key] = value.strip()
    missing = [label for key, label in (('name', 'le nom'), ('arrivalDate', 'la date d’arrivée')) if key not in out]
    return out, missing


def match_person(name: str | None, people: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not name:
        return None
    wanted = _fold(name)
    exact = [p for p in people if _fold(p.get('name', '')) == wanted]
    partial = [p for p in people if wanted and wanted in _fold(p.get('name', ''))]
    found = exact or partial
    return found[0] if len(found) == 1 else None

"""Chargement et rendu des Adaptive Cards.

Ordre de recherche d'une carte `<nom>.json` :
1. `CARDS_DIR` (variable d'environnement / Settings.cards_dir) ;
2. `m365/cards/` du dépôt (gabarits de référence) ;
3. `src/agent/cards_fallback/` (cartes minimales de repli, même contrat).

Le rendu implémente un **sous-ensemble** du templating Adaptive Cards :
`${expr}` (valeur brute si la chaîne entière est une expression, sinon
substitution textuelle), préfixes `$root.` / `$data.`, chemins pointés, `!expr`,
comparaisons `==` / `!=` avec littéraux, `$data` (répétition d'un élément sur une
liste) et `$when` (élément retiré si faux). Une expression inconnue est rendue vide.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

ADAPTIVE_CARD_CONTENT_TYPE = "application/vnd.microsoft.card.adaptive"
CARD_NAMES = ("welcome", "onboarding-progress", "ticket-draft", "ticket-created", "handover-slot", "comment-draft",
              "my-tickets", "ticket-status", "faq-topics", "day-one")

_EXPR = re.compile(r"\$\{([^{}]*)\}")
_MISSING = object()


class CardNotFound(FileNotFoundError):
    pass


def _literal(token: str) -> Any:
    token = token.strip()
    if len(token) >= 2 and token[0] == token[-1] and token[0] in "'\"":
        return token[1:-1]
    if token in ("true", "false"):
        return token == "true"
    if token == "null":
        return None
    try:
        return int(token)
    except ValueError:
        pass
    try:
        return float(token)
    except ValueError:
        return _MISSING


def _resolve_path(path: str, scope: Any, root: Any) -> Any:
    path = path.strip()
    base = scope
    if path == "$root":
        return root
    if path == "$data":
        return scope
    if path.startswith("$root."):
        base, path = root, path[6:]
    elif path.startswith("$data."):
        path = path[6:]
    current = base
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return _MISSING
    return current


def evaluate(expr: str, scope: Any, root: Any) -> Any:
    expr = expr.strip()
    for op in ("==", "!="):
        if op in expr:
            left, right = (evaluate(p, scope, root) for p in expr.split(op, 1))
            left = None if left is _MISSING else left
            right = None if right is _MISSING else right
            return (left == right) if op == "==" else (left != right)
    if expr.startswith("!"):
        value = evaluate(expr[1:], scope, root)
        return not (value if value is not _MISSING else None)
    literal = _literal(expr)
    if literal is not _MISSING:
        return literal
    return _resolve_path(expr, scope, root)


def _render_string(text: str, scope: Any, root: Any) -> Any:
    whole = _EXPR.fullmatch(text)
    if whole:
        value = evaluate(whole.group(1), scope, root)
        return "" if value is _MISSING or value is None else value

    def substitute(match: re.Match[str]) -> str:
        value = evaluate(match.group(1), scope, root)
        if value is _MISSING or value is None:
            return ""
        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value)

    return _EXPR.sub(substitute, text)


def _truthy(value: Any) -> bool:
    if value is _MISSING:
        return False
    if isinstance(value, str):
        return value.strip().lower() not in ("", "false")
    return bool(value)


def _render(node: Any, scope: Any, root: Any) -> Any:
    if isinstance(node, str):
        return _render_string(node, scope, root)
    if isinstance(node, list):
        out: list[Any] = []
        for item in node:
            out.extend(_render_item(item, scope, root))
        return out
    if isinstance(node, dict):
        return {k: _render(v, scope, root) for k, v in node.items() if k not in ("$data", "$when")}
    return node


def _render_item(item: Any, scope: Any, root: Any) -> Iterable[Any]:
    if not isinstance(item, dict):
        return [_render(item, scope, root)]
    scopes: list[Any] = [scope]
    if "$data" in item:
        data = item["$data"]
        if isinstance(data, str):
            match = _EXPR.fullmatch(data.strip())
            data = evaluate(match.group(1), scope, root) if match else data
        if data is _MISSING or data is None:
            scopes = []
        elif isinstance(data, list):
            scopes = data
        else:
            scopes = [data]
    rendered = []
    for item_scope in scopes:
        when = item.get("$when")
        if when is not None:
            match = _EXPR.fullmatch(str(when).strip()) if isinstance(when, str) else None
            value = evaluate(match.group(1), item_scope, root) if match else when
            if not _truthy(value):
                continue
        rendered.append(_render(item, item_scope, root))
    return rendered


def render_template(template: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    items = list(_render_item(copy.deepcopy(template), data, data))
    return items[0] if items else {}


class CardRenderer:
    def __init__(self, search_dirs: Iterable[Path]) -> None:
        self.search_dirs = [Path(d) for d in search_dirs if d]
        self._cache: dict[str, dict[str, Any]] = {}

    @classmethod
    def from_settings(cls, settings: Any) -> "CardRenderer":
        from .config import PACKAGE_DIR, REPO_ROOT

        dirs: list[Path] = []
        if getattr(settings, "cards_dir", None):
            dirs.append(Path(settings.cards_dir))
        dirs += [REPO_ROOT / "m365" / "cards", PACKAGE_DIR / "cards_fallback"]
        return cls(dirs)

    def template(self, name: str) -> dict[str, Any]:
        if name not in self._cache:
            for directory in self.search_dirs:
                path = directory / f"{name}.json"
                if path.is_file():
                    self._cache[name] = json.loads(path.read_text(encoding="utf-8"))
                    break
            else:
                raise CardNotFound(f"Carte « {name} » introuvable dans {self.search_dirs}.")
        return self._cache[name]

    def render(self, name: str, data: dict[str, Any]) -> dict[str, Any]:
        return render_template(self.template(name), data)


def card_text(card: Any) -> str:
    """Concatène tout le texte d'une carte rendue (utile pour les tests et la journalisation)."""
    parts: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, str):
            parts.append(node)
        elif isinstance(node, list):
            for child in node:
                walk(child)
        elif isinstance(node, dict):
            for key, value in node.items():
                if key not in ("type", "id", "style", "weight", "size", "color", "spacing", "$schema", "version"):
                    walk(value)

    walk(card)
    return "\n".join(parts)

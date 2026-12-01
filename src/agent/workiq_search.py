"""Recherche Work IQ des espaces technicien et RH : question libre → réponse Microsoft 365 citée.

Work IQ (`ask`) interroge SharePoint, OneDrive, Outlook et Teams avec les droits délégués de la personne
du tour : chacun ne voit que ce à quoi il a déjà accès. La réponse est du contenu non fiable : elle est
seulement affichée (texte et liens https), jamais interprétée comme une commande.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

# Question documentaire explicite, prioritaire sur les mots-clés des espaces (dossier, support, planifier...).
SEARCH_INTENT = re.compile(r'\bcherch|\brecherch|\btrouv|proc[ée]dure|\bdocuments?\b|sharepoint|\bpolitique|\bguide|'
                           r'\bmod[eè]le|\bcomment\b|\bpourquoi\b|\bwork ?iq\b|\bmails?\b|\bcourriels?\b', re.I)
QUESTION = re.compile(r'\?\s*$|^(?:quel(?:le)?s?|o[uù]|qui|quand|est-ce|que|qu[’\']|combien)\b', re.I)
LINK = re.compile(r'\[([^\]\n]{1,200})\]\((https://[^)\s]+)\)')
MAX_ANSWER = 3000
MAX_SOURCES = 5


def is_search(text: str) -> bool:
    return bool(SEARCH_INTENT.search(text))


def is_question(text: str) -> bool:
    return bool(QUESTION.search(text.strip()))


def _name(url: str) -> str:
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    if query.get('file'):
        return unquote(query['file'][0])
    tail = unquote(parts.path.rstrip('/').rsplit('/', 1)[-1])
    return tail or parts.netloc


def sources(answer: str) -> list[tuple[str, str]]:
    """Documents cités (nom lisible, lien), sans doublon, dans l'ordre d'apparition."""
    seen: dict[str, tuple[str, str]] = {}
    for _, url in LINK.findall(answer):
        key = url.split('#', 1)[0].split('&EntityRepresentationId', 1)[0]
        name = _name(url)
        if name not in {n for n, _ in seen.values()} and key not in seen:
            seen[key] = (name, url)
    return list(seen.values())[:MAX_SOURCES]


def to_card_markdown(answer: str) -> str:
    """Markdown Work IQ → sous-ensemble Adaptive Card (titres en gras, citations numérotées compactes)."""
    text = re.sub(r'^#{1,6}\s*(.+)$', r'**\1**', answer, flags=re.M)
    text = re.sub(r'\[(\d{1,2})\]\((https://[^)\s]+)\)', r'[[\1]](\2)', text)
    if len(text) > MAX_ANSWER:
        text = text[:MAX_ANSWER].rsplit('\n', 1)[0] + '\n\n…'
    return text


def answer_card(question: str, answer: str, space: str, actions: list[dict[str, Any]],
                cited: str | None = None) -> dict[str, Any]:
    """`cited` : texte d'où extraire les sources quand la réponse affichée est une synthèse du modèle."""
    text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
    body = [text(f'🔎 {space} · Recherche Work IQ', weight='Bolder', size='Medium'),
            text(f'« {question[:200]} »', isSubtle=True, spacing='None'),
            text(to_card_markdown(answer))]
    found = sources(answer if cited is None else cited)
    if found:
        body.append(text('Sources', weight='Bolder', separator=True))
        body.append(text('\n'.join(f'- [{name}]({url})' for name, url in found), spacing='None'))
    body.append(text('Réponse de Microsoft 365 Copilot via Work IQ, avec vos droits : seuls les documents, sites '
                     'et messages auxquels vous avez déjà accès sont utilisés. Vérifiez la source avant d’agir.',
                     isSubtle=True, size='Small'))
    return {'type': 'AdaptiveCard', 'version': '1.4', 'body': body, 'actions': actions}


def consent_card(url: str, action: str, question: str, home: str) -> dict[str, Any]:
    text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
    return {'type': 'AdaptiveCard', 'version': '1.4', 'body': [
        text('🔐 Autoriser Work IQ (une seule fois)', weight='Bolder', size='Medium'),
        text('Pour chercher dans SharePoint, vos fichiers et vos messages avec vos droits, connectez une fois '
             'Work IQ à votre compte (droits délégués, jamais applicatifs).'),
        text('Connectez-vous avec votre compte professionnel, fermez l’onglet, puis cliquez « Réessayer ».',
             isSubtle=True, size='Small')], 'actions': [
        {'type': 'Action.OpenUrl', 'title': 'Autoriser Work IQ', 'url': url},
        {'type': 'Action.Submit', 'title': 'Réessayer', 'data': {'action': action, 'q': question[:300]}},
        {'type': 'Action.Submit', 'title': 'Accueil', 'data': {'action': home}}]}

"""Référentiels fictifs de la démo : profils par service, stock, parrains, annuaire simulé et Temporary Access Pass.

Rien n'est réel : aucun compte Entra, aucune licence ni aucun équipement n'est créé. Le Temporary Access Pass (TAP)
est généré au moment de l'envoi approuvé, transmis dans le seul e-mail, puis oublié : il n'apparaît ni dans le chat,
ni dans les cartes, ni dans les journaux, ni dans l'état stocké.
"""
from __future__ import annotations

import re
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

PARIS = ZoneInfo('Europe/Paris')
DOMAIN = 'demo-accueil.example'
ACCOUNT_MARK = 'Compte créé (simulation)'
CREDENTIALS_MARK = 'Identifiants transmis (simulation)'
TAP_HOURS = 8
TAP_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789'


@dataclass(frozen=True)
class Profile:
    key: str
    label: str
    groups: tuple[str, ...]
    licences: tuple[str, ...]
    hardware: tuple[str, ...]
    software: tuple[str, ...]


# Profils fictifs par service : groupes, licences, matériel et logiciels déduits du service déclaré par les RH.
PROFILES: dict[str, Profile] = {
    'finance': Profile('finance', 'Finance et comptabilité',
                       ('GG-Finance-Lecteurs', 'GG-Tous-Collaborateurs'), ('M365-E3 (fictif)', 'Compta-Pro (fictif)'),
                       ('laptop-14', 'ecran-27', 'station-accueil', 'casque'),
                       ('Suite bureautique', 'Teams', 'Client VPN', 'Comptabilité générale (fictif)',
                        'Notes de frais (fictif)')),
    'support': Profile('support', 'Support informatique',
                       ('GG-Support-N1', 'GG-Tous-Collaborateurs'), ('M365-E5 (fictif)', 'Ticketing agent (fictif)'),
                       ('laptop-16', 'ecran-24', 'ecran-24', 'casque', 'station-accueil'),
                       ('Suite bureautique', 'Teams', 'Client VPN', 'Console ITSM (fictif)',
                        'Prise en main à distance (fictif)')),
    'exploitation': Profile('exploitation', 'Exploitation',
                            ('GG-Exploitation', 'GG-Tous-Collaborateurs'), ('M365-F3 (fictif)',),
                            ('laptop-14', 'casque', 'smartphone'),
                            ('Suite bureautique', 'Teams', 'Supervision (client léger, fictif)',
                             'Signalements voyageurs (fictif)')),
    'rh': Profile('rh', 'Ressources humaines',
                  ('GG-RH-Confidentiel', 'GG-Tous-Collaborateurs'), ('M365-E3 (fictif)', 'SIRH (fictif)'),
                  ('laptop-14', 'ecran-24', 'casque'),
                  ('Suite bureautique', 'Teams', 'Client VPN', 'SIRH (fictif)')),
    'standard': Profile('standard', 'Profil standard',
                        ('GG-Tous-Collaborateurs',), ('M365-E3 (fictif)',),
                        ('laptop-14', 'casque'), ('Suite bureautique', 'Teams', 'Client VPN')),
}
KEYWORDS = (('compta', 'finance'), ('financ', 'finance'), ('control', 'finance'), ('support', 'support'),
            ('informatique', 'support'), ('dsi', 'support'), ('exploit', 'exploitation'),
            ('operation', 'exploitation'), ('rh', 'rh'), ('ressources humaines', 'rh'), ('paie', 'rh'))

# Stock fictif du magasin informatique : (libellé, quantité disponible, délai de livraison en jours ouvrés).
STOCK: dict[str, tuple[str, int, int]] = {
    'laptop-14': ('PC portable 14"', 6, 5),
    'laptop-16': ('PC portable 16" (puissant)', 1, 8),
    'ecran-24': ('Écran 24"', 9, 3),
    'ecran-27': ('Écran 27"', 0, 4),
    'station-accueil': ('Station d’accueil USB-C', 3, 3),
    'casque': ('Casque Teams', 14, 2),
    'smartphone': ('Smartphone professionnel', 2, 6),
}

# Parrains et marraines volontaires (prénoms fictifs), par service.
SPONSORS: dict[str, tuple[str, ...]] = {
    'finance': ('Léa (fictif, Comptabilité fournisseurs)', 'Hugo (fictif, Contrôle de gestion)'),
    'support': ('Nadia (fictif, Support N2)', 'Tom (fictif, Poste de travail)'),
    'exploitation': ('Yanis (fictif, Exploitation)', 'Sarah (fictif, Régulation)'),
    'rh': ('Emma (fictif, Développement RH)',),
    'standard': ('Lucas (fictif, Accueil)', 'Chloé (fictif, Services généraux)'),
}


def fold(value: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFD', value or '') if unicodedata.category(c) != 'Mn').lower()


def profile_for(department: str | None) -> Profile:
    folded = fold(department or '')
    for word, key in KEYWORDS:
        if re.search(rf'\b{re.escape(word)}', folded):
            return PROFILES[key]
    return PROFILES['standard']


def upn_for(name: str, taken: set[str] | frozenset[str] = frozenset()) -> str:
    """`Inès Le Gall` → `ines.le-gall@…` ; homonyme → `ines.le-gall2@…`. Accents et caractères spéciaux retirés."""
    words = [re.sub(r'[^a-z0-9-]', '', w) for w in re.split(r"[\s'’]+", fold(name).replace('(pilote fictif)', ''))]
    words = [w.strip('-') for w in words if w.strip('-')]
    if not words:
        raise ValueError('Nom inexploitable pour un identifiant.')
    local = words[0] if len(words) == 1 else f"{words[0]}.{'-'.join(words[1:])}"
    local = local[:48]
    taken = {t.lower() for t in taken}
    candidate, n = f'{local}@{DOMAIN}', 2
    while candidate in taken:
        candidate, n = f'{local}{n}@{DOMAIN}', n + 1
    return candidate


def stock_check(profile: Profile, arrival: date | None, today: date) -> list[dict[str, object]]:
    """Matériel du profil comparé au stock : manque, date limite de commande (livraison avant J-5)."""
    need: dict[str, int] = {}
    for item in profile.hardware:
        need[item] = need.get(item, 0) + 1
    rows = []
    for item, count in need.items():
        label, available, lead = STOCK[item]
        row: dict[str, object] = {'materiel': label, 'quantite': count, 'en_stock': available,
                                  'disponible': available >= count}
        if available < count and arrival:
            ready_by = arrival - timedelta(days=5)
            order_by = _minus_business_days(ready_by, lead)
            row.update(commander_avant=order_by.isoformat(), delai_jours_ouvres=lead,
                       en_retard=order_by < today)
        rows.append(row)
    return rows


def _minus_business_days(day: date, count: int) -> date:
    while count > 0:
        day -= timedelta(days=1)
        if day.weekday() < 5:
            count -= 1
    return day


def new_tap() -> str:
    """Temporary Access Pass simulé (usage unique) : jamais journalisé ni stocké par l'appelant."""
    return ''.join(secrets.choice(TAP_ALPHABET) for _ in range(12))


def tap_window(arrival: date, today: date) -> tuple[datetime, datetime]:
    """Validité du TAP : le jour de l'arrivée de 8 h à 16 h (heure de Paris), ou dès maintenant si l'arrivée est passée."""
    start = datetime.combine(max(arrival, today), time(8, 0), PARIS)
    return start, start + timedelta(hours=TAP_HOURS)


def account_comment(upn: str, profile: Profile) -> str:
    return (f"{ACCOUNT_MARK} · UPN : {upn} · Boîte : {upn} · Groupes : {', '.join(profile.groups)} · "
            f"Licences : {', '.join(profile.licences)} · Profil : {profile.label}")


ACCOUNT_RE = re.compile(re.escape(ACCOUNT_MARK) + r' · UPN : (?P<upn>\S+@\S+?) ·')


def account_from_comments(comments: list[dict]) -> dict[str, str] | None:
    """Compte simulé tracé dans le dossier (commentaire public), ou None."""
    for comment in reversed(comments or []):
        body = comment.get('body') or ''
        match = ACCOUNT_RE.search(body)
        if match:
            fields = dict(part.split(' : ', 1) for part in body.split(' · ')[1:] if ' : ' in part)
            return {'upn': match.group('upn'), 'groupes': fields.get('Groupes', ''),
                    'licences': fields.get('Licences', ''), 'profil': fields.get('Profil', ''),
                    'cree_le': comment.get('createdAt') or ''}
    return None


def credentials_sent(comments: list[dict]) -> str:
    for comment in reversed(comments or []):
        if (comment.get('body') or '').startswith(CREDENTIALS_MARK):
            return comment.get('body')
    return ''

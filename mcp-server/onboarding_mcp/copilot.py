"""Outils de l'agent déclaratif Microsoft 365 Copilot : tableau interactif (MCP app) et actions confirmées.

Les données et les droits viennent de l'agent hébergé (pont signé) : RH, support et nouvel arrivant voient
dans Copilot exactement ce qu'ils voient dans Teams, et chaque action déclenche les mêmes notifications Teams.
"""
from __future__ import annotations

import hashlib
import re
from datetime import date
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations

WIDGET_URI = 'ui://onboarding/tableau.html'
WIDGET_MIME = 'text/html;profile=mcp-app'
WIDGET_HTML = Path(__file__).with_name('web') / 'tableau.html'
UI_META = {'ui': {'resourceUri': WIDGET_URI}}
REFERENCE = re.compile(r'^POC-\d{1,6}$', re.I)
KEY = re.compile(r'^[A-Za-z0-9._:-]{8,100}$')
REASONS = ('stock', 'account', 'licence', 'other')

INSTRUCTIONS = (
    "Assistant d'accueil des nouveaux arrivants (POC, données fictives). Appeler tableau_onboarding pour afficher "
    "le tableau interactif adapté au profil (RH : frise des arrivées ; technicien : dossiers et file support ; "
    "nouvel arrivant : son dossier et ses demandes). Toute action (relance, retard, nouvelle demande) se fait en "
    "deux temps : brouillon avec confirme=false, puis confirme=true seulement après l'accord explicite de "
    "l'utilisateur. Ne jamais annoncer une référence de demande avant la création réussie. Qui fait quoi : les RH "
    "déclarent l'arrivée et proposent la réunion de remise du PC ; le compte est créé par l'automatisation de "
    "l'annuaire à J-7 ; le technicien prépare le matériel et les logiciels ; le nouvel arrivant accepte le créneau "
    "dans Teams. Un créneau proposé n'est jamais une réservation confirmée tant que le nouvel arrivant ne l'a pas "
    "accepté."
)


def summary_text(data: dict[str, Any]) -> str:
    """Résumé texte du tableau (repli sans widget et contexte du modèle)."""
    lines = [f"{data.get('space', 'Onboarding')} · {data.get('user', '')}".strip(' ·')]
    for a in data.get('arrivals') or []:
        lines.append(f"- {a['reference']} · {a['name']} · arrivée {a['arrivalLabel']} ({a['countdown']}) · "
                     f"{a['done']}/{a['total']} étapes · {a['summary']}")
    if not data.get('arrivals'):
        lines.append('- Aucun dossier d’arrivée en cours.')
    for r in data.get('requests') or []:
        lines.append(f"- Demande {r['reference']} · {r['title']} · {r['status']}")
    return '\n'.join(lines)


def _key(given: str, *parts: Any) -> str:
    given = (given or '').strip()
    if given:
        if not KEY.match(given):
            raise ToolError('Clé d’idempotence invalide (8 à 100 caractères alphanumériques).')
        return given
    # Même action, même jour : rejouée sans doublon si Copilot répète l'appel.
    return 'auto-' + hashlib.sha256('|'.join(map(str, (*parts, date.today()))).encode()).hexdigest()[:40]


def register_copilot_tools(mcp: FastMCP, bridge: Any, current_oid) -> None:
    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
    write = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)

    @mcp.resource(WIDGET_URI, name='tableau_onboarding', mime_type=WIDGET_MIME,
                  description='Tableau interactif d’onboarding (frise, retards, relances, demandes).',
                  meta={'ui': {'prefersBorder': True}})
    def tableau_widget() -> str:
        return WIDGET_HTML.read_text(encoding='utf-8')

    async def dashboard(oid: str) -> dict[str, Any]:
        return await bridge.call(oid, 'dashboard', {})

    async def arrival(oid: str, dossier: str, right: str) -> dict[str, Any]:
        dossier = (dossier or '').strip()
        data = await dashboard(oid)
        if not (data.get('can') or {}).get(right):
            # Refus dès le brouillon : le profil n'a pas ce droit (l'agent le revérifie à l'envoi).
            raise ToolError({'follow': 'La relance du support est réservée aux RH.',
                             'delay': 'Le signalement d’un retard est réservé au support.'}[right])
        found = next((a for a in data.get('arrivals') or []
                      if a['id'] == dossier or a['reference'].upper() == dossier.upper()), None)
        if found is None:
            if not REFERENCE.match(dossier) and not re.fullmatch(r'[0-9a-f-]{36}', dossier):
                raise ToolError('Dossier attendu : référence POC-… affichée dans le tableau.')
            raise ToolError('Dossier d’arrivée introuvable ou non visible pour vous.')
        return found

    @mcp.tool(annotations=read_only, meta=UI_META)
    async def tableau_onboarding() -> CallToolResult:
        """Affiche le tableau interactif d'onboarding adapté au profil de l'utilisateur connecté : frise
        d'avancement de chaque arrivée (échéances, retards), file des demandes, et actions possibles
        (relancer le support pour les RH, signaler un retard pour le technicien, créer une demande pour le
        nouvel arrivant). Mêmes données que l'assistant Teams."""
        data = await dashboard(current_oid())
        return CallToolResult(content=[TextContent(type='text', text=summary_text(data))], structuredContent=data)

    @mcp.tool(annotations=write)
    async def relancer_support(dossier: str, message: str, confirme: bool = False, cle: str = '') -> dict[str, Any]:
        """RH uniquement : relance le support sur un dossier d'arrivée (commentaire tracé dans le dossier et
        notification Teams immédiate au technicien). Sans confirme=true, renvoie seulement le brouillon."""
        oid = current_oid()
        found = await arrival(oid, dossier, 'follow')
        message = ' '.join((message or '').split())
        if not 3 <= len(message) <= 300:
            raise ToolError('Le message de relance doit contenir entre 3 et 300 caractères.')
        if not confirme:
            return {'statut': 'brouillon', 'dossier': found['reference'], 'arrivant': found['name'],
                    'message': message, 'action': 'Faire confirmer la relance par l’utilisateur.'}
        return await bridge.call(oid, 'follow', {'ticketId': found['id'], 'message': message,
                                                 'key': _key(cle, oid, 'follow', found['id'], message)})

    @mcp.tool(annotations=write)
    async def signaler_retard(dossier: str, motif: str, precision: str = '', confirme: bool = False,
                              cle: str = '') -> dict[str, Any]:
        """Technicien uniquement : signale un retard sur l'étape en cours d'un dossier d'arrivée. Motif parmi
        stock (matériel), account (compte), licence (licence ou logiciel), other. Les RH sont prévenues dans
        Teams. Sans confirme=true, renvoie seulement le brouillon."""
        oid = current_oid()
        if motif not in REASONS:
            raise ToolError('Motif attendu : ' + ', '.join(REASONS) + '.')
        found = await arrival(oid, dossier, 'delay')
        precision = ' '.join((precision or '').split())[:300]
        if not confirme:
            return {'statut': 'brouillon', 'dossier': found['reference'], 'etape': found.get('currentStep'),
                    'motif': motif, 'precision': precision, 'action': 'Faire confirmer par l’utilisateur.'}
        return await bridge.call(oid, 'delay', {'ticketId': found['id'], 'reason': motif, 'note': precision,
                                                'key': _key(cle, oid, 'delay', found['id'], motif, precision)})

    @mcp.tool(annotations=write)
    async def creer_demande(categorie_code: str, titre: str, description: str, confirme: bool = False,
                            cle: str = '') -> dict[str, Any]:
        """Crée une demande de support au nom de l'utilisateur connecté (catégories : WORKSTATION, HARDWARE,
        QUESTION). Sans confirme=true, renvoie le brouillon à faire valider. La référence n'est communiquée
        qu'après création réussie ; le technicien est prévenu dans Teams."""
        oid = current_oid()
        titre, description = ' '.join((titre or '').split()), (description or '').strip()
        if not 3 <= len(titre) <= 200 or not 1 <= len(description) <= 8000:
            raise ToolError('Titre (3 à 200 caractères) et description (1 à 8000) requis.')
        draft = {'categorie': (categorie_code or '').upper(), 'titre': titre, 'description': description}
        if not confirme:
            return {'statut': 'brouillon', 'brouillon': draft, 'action': 'Faire confirmer ce brouillon.'}
        return await bridge.call(oid, 'create_request', {
            'category': draft['categorie'], 'title': titre, 'description': description,
            'key': _key(cle, oid, 'request', draft['categorie'], titre, description)})

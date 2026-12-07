"""Espace arrivant du jour J (orchestration agentique) : le compte Teams de test incarne l'arrivée rattachée.

Pendant l'onboarding, l'arrivant n'a pas de poste : l'espace reste fermé. Le jour J (date d'arrivée atteinte, ou
déclencheur de démo `day_one`), l'assistant l'accueille une seule fois dans Teams ; il lit son propre dossier (vue
collaborateur, sans échange RH ni support), répond depuis la documentation validée et transforme un problème en
demande au support pré-remplie, créée seulement après le clic « Confirmer ». Le mode `legacy` n'utilise pas cet espace.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import httpx

from mock_api.store import OTHER_COLLABORATOR_ID

from .agentic.dayone import current_link, is_day_one, newcomer_view, update_link
from .assistant import Reply
from .identity import UserIdentity
from .technician import TechnicianDesk
from .workiq_scheduling import PARIS

logger = logging.getLogger(__name__)
CLOSED = ('Cet assistant accompagne les RH et le support pendant l’onboarding. Il vous accueillera ici le jour de '
          'votre arrivée, avec votre poste ; d’ici là, votre manager ou les RH vous transmettent les informations '
          'utiles.')
DAY_ONE_LEAD = ('Bienvenue pour votre premier jour ! Je réponds à vos questions à partir de la documentation validée '
                'et, si un problème persiste, je prépare pour vous la demande au support : vous la vérifiez avant '
                'envoi.')


def welcome_key(oid: str) -> str:
    return f'welcome:{oid}'


class NewcomerDesk(TechnicianDesk):
    ROLE = 'newcomer'
    RESET_TO_LEGACY = False
    STARTERS = (('🗂️ Mon arrivée', 'Où en est mon arrivée ?'),
                ('❓ Une question', 'J’ai une question sur mon poste de travail.'),
                ('🛠️ Un problème', 'J’ai un problème sur mon poste de travail.'),
                ('📨 Mes demandes', 'Où en sont mes demandes au support ?'))
    WELCOME = DAY_ONE_LEAD

    @property
    def owner(self) -> str:
        return self.profiles.newcomer

    @property
    def plans_handover(self) -> bool:
        return False

    async def link(self) -> dict[str, Any] | None:
        return await current_link(self.cards, self.profiles.tenant)

    async def active(self) -> dict[str, Any] | None:
        link = await self.link()
        return link if is_day_one(link, datetime.now(PARIS).date()) else None

    def _case_client(self) -> tuple[httpx.AsyncClient, dict[str, str] | None]:
        """Lecture du seul dossier rattaché par l'identité de service : vue publique RH (ou support, filtrée)."""
        oid = self.profiles.hr or self.profiles.technician
        client = httpx.AsyncClient(base_url=self.base_url, transport=self.transport, trust_env=False,
                                   headers={'X-User-Object-Id': oid}, timeout=8)
        return client, (None if self.profiles.hr else {'support': 'true'})

    async def case_view(self) -> dict[str, Any] | None:
        link = await self.link()
        if not link:
            return None
        client, params = self._case_client()
        async with client as http:
            response = await http.get(f"/api/tickets/{link['ticket']}", params=params)
            if response.status_code == 404:
                return None
            detail = response.raise_for_status().json()
        if detail['ticket'].get('kind') != 'onboarding':
            return None
        return newcomer_view(detail)

    def day_one_welcome(self, link: dict[str, Any]) -> Reply:
        identity = UserIdentity(object_id=self.owner, name=str(link.get('name') or ''), tenant_id=self.profiles.tenant)
        return self.welcome(identity, DAY_ONE_LEAD)

    async def greet(self, send) -> bool:
        """Accueil proactif du jour J, une seule fois (même clé que l'accueil historique, réarmée par le reset)."""
        link = await self.active()
        if link is None or not self.owner:
            return False
        if not await self.cards.set_if_absent(welcome_key(self.owner), {'sent': True, 'reference': link['reference']}):
            return False
        try:
            sent = await send(self.owner, self.day_one_welcome(link))
        except Exception as exc:  # noqa: BLE001 — l'accueil sera réessayé à la prochaine routine
            logger.warning('newcomer_welcome_failed: %s', type(exc).__name__)
            sent = False
        if not sent:
            # Pas encore de conversation connue : l'accueil partira à l'installation ou au premier message.
            await self.cards.delete(welcome_key(self.owner))
            return False
        await self._note(f"Accueil du jour J envoyé à {link.get('name') or 'l’arrivant'} ({link['reference']}).")
        return True

    async def _turn(self, identity: UserIdentity, data=None, text: str | None = None) -> Reply:
        try:
            link = await self.active()
            if link is None:
                return Reply('' if data is None and text is None else CLOSED)
            if data is None and text is None:
                # Installation de l'application le jour J : l'accueil n'est affiché qu'une fois.
                if await self.cards.set_if_absent(welcome_key(self.owner), {'sent': True,
                                                                             'reference': link['reference']}):
                    return self.day_one_welcome(link)
                return Reply('')
            async with httpx.AsyncClient(base_url=self.base_url, transport=self.transport, trust_env=False,
                                         headers={'X-User-Object-Id': identity.object_id}, timeout=8) as http:
                me = (await http.get('/api/me')).raise_for_status().json()
                if me['id'] != OTHER_COLLABORATOR_ID or me.get('canSupport') or me.get('canFollowArrivals'):
                    return Reply('Compte arrivant non autorisé.')
                if not (isinstance(data, dict) and data.get('action')):
                    data = None
                question = data is None and bool((text or '').strip()) and not self.GREETINGS.match(text or '')
                reply = await self._agentic(http, me, identity, data, text)
                if question:
                    await update_link(self.cards, self.profiles.tenant, questions=1)
                return reply or Reply('Action non reconnue. Écrivez « bonjour » pour recommencer.')
        except httpx.HTTPStatusError as exc:
            logger.warning('newcomer_turn_http_%s', exc.response.status_code)
        except Exception as exc:  # noqa: BLE001
            logger.warning('newcomer_turn_unavailable: %s: %s', type(exc).__name__, str(exc)[:200])
        return Reply('Je ne peux pas répondre pour le moment. Réessayez dans un instant ; rien n’a été envoyé.')

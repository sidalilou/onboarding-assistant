"""Planification de la remise du PC et courrier, avec les droits Microsoft 365 de l'utilisateur appelant.

Le client parle aux points MCP de toolboxes Foundry dont les connexions sont déléguées (OAuth ou
`UserEntraToken`) : chaque lecture ou écriture s'exécute avec les droits de la personne qui a déclenché le
tour Teams, jamais avec une identité applicative.

- Work IQ (`WorkIQAgent.Ask`, lecture seule) : `fetch` (`/me`, `calendarView` du technicien, agenda de
  l'arrivant s'il est partagé) et `ask` ; aucune écriture Work IQ (la politique du tenant reste fermée) ;
- serveur Agenda d'Agent 365 (`mcp_CalendarTools`) : créneaux communs (`FindMeetingTimes`) et vraie invitation
  (`CreateEvent`, organisateur = l'appelant, Outlook envoie l'invitation aux participants) ;
- serveur Mail d'Agent 365 (`mcp_MailTools`) : envoi (`SendEmailWithAttachments`), brouillon en repli.

Un refus du serveur est remonté (`WorkIQPolicyDenied`) pour basculer sur un lien Outlook pré-rempli, jamais
présenté comme envoyé ; un résultat non vérifiable (`WorkIQUncertain`) n'est ni réessayé ni doublé d'un lien.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Awaitable, Callable
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

import httpx

logger = logging.getLogger(__name__)
PARIS = ZoneInfo('Europe/Paris')
ENDPOINT = re.compile(r'https://[a-z0-9-]+\.services\.ai\.azure\.com/api/projects/[\w-]+/toolboxes/[\w-]+'
                      r'(/versions/[\w.-]+)?/mcp\?api-version=v1')
SLOT_MINUTES = 30
DAY_START, DAY_END = time(9, 0), time(17, 30)
LUNCH = (time(12, 0), time(13, 30))


class WorkIQUnavailable(Exception):
    """Aucune donnée fiable : la carte le dit et propose le mode manuel."""


class WorkIQConsentRequired(WorkIQUnavailable):
    """Connexion OAuth Work IQ : l'utilisateur doit consentir une fois via le lien Foundry."""

    def __init__(self, url: str):
        super().__init__('consent_required')
        self.url = url


PASSTHROUGH = 'passthrough_unavailable'
PASSTHROUGH_FAILURE = re.compile(r'Connection resolution failed.*getuseraccesstoken', re.S | re.I)
# Toolbox dont la connexion passthrough a échoué : essayée en dernier pendant une heure (par processus).
SKIP_SECONDS = 3600
_SKIPPED: dict[str, float] = {}


def ordered(endpoints: tuple[str, ...], preferred: str) -> list[str]:
    """Ordre d'essai : la dernière toolbox qui a répondu, puis les autres ; celles en échec passthrough à la fin."""
    import time as _time

    now = _time.monotonic()
    return sorted(endpoints, key=lambda e: (_SKIPPED.get(e, 0) > now, e != preferred))


def skip(endpoint: str) -> None:
    import time as _time

    _SKIPPED[endpoint] = _time.monotonic() + SKIP_SECONDS


CONSENT_URL = re.compile(r'https://[a-z0-9.-]+\.(?:consent\.azure-apihub\.net|azure-apim\.net)/[^\s"\\]+')


DENIED = re.compile(r'(?i)polic|denied|forbidden|\b403\b|not allowed|unauthori[sz]ed|access is blocked')


class WorkIQPolicyDenied(Exception):
    """La politique Work IQ du tenant refuse cette écriture (gouvernance, pas une panne)."""


class WorkIQUncertain(Exception):
    """L'écriture a pu partir : ni réessai ni lien de secours, il faut vérifier l'agenda."""


@dataclass
class Availability:
    me_name: str
    me_mail: str
    guest_name: str
    guest_mail: str
    busy: list[tuple[datetime, datetime]] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    guest_calendar_read: bool = False
    endpoint: str = ''
    # Créneaux communes calculés par Outlook (FindMeetingTimes) : organisateur et arrivant libres.
    suggested: list[tuple[datetime, datetime]] = field(default_factory=list)
    # Autres participants résolus (nom, adresse), par exemple le technicien pour la réunion de remise.
    others: list[tuple[str, str]] = field(default_factory=list)


def _graph_dt(value: dict[str, Any] | None) -> datetime | None:
    if not isinstance(value, dict) or not value.get('dateTime'):
        return None
    raw = value['dateTime'].rstrip('Z')[:26]
    dt = datetime.fromisoformat(raw)
    zone = (value.get('timeZone') or 'UTC')
    return dt.replace(tzinfo=timezone.utc if zone.upper() in ('UTC', 'Z') else PARIS).astimezone(timezone.utc)


def _busy(rows: Any) -> list[tuple[datetime, datetime]]:
    out = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get('showAs') in ('free', 'workingElsewhere') or row.get('isCancelled'):
            continue
        start, end = _graph_dt(row.get('start')), _graph_dt(row.get('end'))
        if start and end and end > start:
            out.append((start, end))
    return out


def find_slots(days: list[date], busy: list[tuple[datetime, datetime]], *, count: int = 3,
               minutes: int = SLOT_MINUTES, not_before: datetime | None = None) -> list[tuple[datetime, datetime]]:
    """Premiers créneaux libres en heures ouvrées (Paris), pause déjeuner exclue, un seul par heure pleine."""
    found: list[tuple[datetime, datetime]] = []
    for day in days:
        cursor = datetime.combine(day, DAY_START, PARIS)
        stop = datetime.combine(day, DAY_END, PARIS)
        while cursor + timedelta(minutes=minutes) <= stop and len(found) < count:
            start, end = cursor, cursor + timedelta(minutes=minutes)
            cursor += timedelta(minutes=minutes)
            if start.time() < LUNCH[1] and end.time() > LUNCH[0]:
                continue
            if not_before and start.astimezone(timezone.utc) < not_before:
                continue
            s, e = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
            if any(b0 < e and s < b1 for b0, b1 in busy):
                continue
            # Des créneaux espacés laissent un vrai choix au technicien.
            if found and s - found[-1][0] < timedelta(minutes=90) and s.date() == found[-1][0].date():
                continue
            found.append((s, e))
        if len(found) >= count:
            break
    return found


def spread(candidates: list[tuple[datetime, datetime]], *, count: int = 3,
           not_before: datetime | None = None) -> list[tuple[datetime, datetime]]:
    """Garde des suggestions espacées, hors pause déjeuner et dans le futur (mêmes règles que find_slots)."""
    found: list[tuple[datetime, datetime]] = []
    for s, e in sorted(candidates):
        local_s, local_e = s.astimezone(PARIS), e.astimezone(PARIS)
        if local_s.time() < LUNCH[1] and local_e.time() > LUNCH[0]:
            continue
        if not_before and s < not_before:
            continue
        if found and s - found[-1][0] < timedelta(minutes=90) and s.date() == found[-1][0].date():
            continue
        found.append((s, e))
        if len(found) >= count:
            break
    return found


def _free_suggestions(data: dict[str, Any]) -> list[tuple[datetime, datetime]]:
    """Suggestions FindMeetingTimes où l'organisateur et tous les participants sont libres."""
    found = []
    for item in data.get('meetingTimeSuggestions') or []:
        if not isinstance(item, dict):
            continue
        slot = item.get('meetingTimeSlot') or {}
        people = item.get('attendeeAvailability') or []
        if item.get('organizerAvailability', 'free') != 'free' or any(
                p.get('availability') not in ('free', None) for p in people if isinstance(p, dict)):
            continue
        s, e = _graph_dt(slot.get('start')), _graph_dt(slot.get('end'))
        if s and e:
            found.append((s, e))
    return found


def _tool_json(text: str) -> dict[str, Any]:
    """Les serveurs Agent 365 répondent « Message.\\n{json} » : on extrait l'objet JSON."""
    try:
        # Le JSON est suivi d'un bloc « CorrelationId: … » : on ne décode que le premier objet.
        value, _ = json.JSONDecoder().raw_decode(text[text.index('{'):])
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def outlook_compose_link(*, subject: str, body: str, start: datetime, end: datetime, attendees: list[str],
                         location: str) -> str:
    """Invitation Outlook pré-remplie : rien n'est envoyé tant que l'organisateur ne clique pas « Envoyer »."""
    params = {'subject': subject, 'body': body, 'location': location, 'to': ','.join(attendees),
              'startdt': start.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
              'enddt': end.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
    return 'https://outlook.office.com/calendar/deeplink/compose?' + urlencode(params, quote_via=quote)


TokenProvider = Callable[[], Awaitable[str]]


class WorkIQScheduler:
    def __init__(self, endpoint: str | tuple[str, ...], token: TokenProvider, *,
                 headers: Callable[[], dict[str, str]] | None = None,
                 transport: httpx.AsyncBaseTransport | None = None, shared_calendars: tuple[str, ...] = (),
                 calendar_endpoint: str = '', mail_endpoint: str = ''):
        # Plusieurs toolboxes possibles, essayées dans l'ordre : OAuth délégué (Teams) puis passthrough Entra.
        self.endpoints = (endpoint,) if isinstance(endpoint, str) else tuple(endpoint)
        if not self.endpoints or not all(ENDPOINT.fullmatch(e) for e in self.endpoints):
            raise ValueError('Point MCP de toolbox Foundry attendu.')
        # Serveurs MCP Agenda (mcp_CalendarTools) et Mail (mcp_MailTools) d'Agent 365, même mécanique.
        self.calendar_endpoints = self._split(calendar_endpoint, 'l’agenda')
        self.calendar_endpoint = self.calendar_endpoints[0] if self.calendar_endpoints else ''
        self.mail_endpoints = self._split(mail_endpoint, 'le courrier')
        self.mail_endpoint = self.mail_endpoints[0] if self.mail_endpoints else ''
        self.endpoint, self._token, self._headers, self._transport = self.endpoints[0], token, headers, transport
        self.shared_calendars = self._shared(shared_calendars)

    @staticmethod
    def _split(value: str, label: str) -> tuple[str, ...]:
        endpoints = tuple(e.strip() for e in value.split(',') if e.strip())
        if not all(ENDPOINT.fullmatch(e) for e in endpoints):
            raise ValueError(f'Point MCP de toolbox Foundry attendu pour {label}.')
        return endpoints

    @staticmethod
    def _shared(paths: tuple[str, ...]) -> tuple[str, ...]:
        # Agendas d'équipe lisibles par le technicien (ex. /groups/{id}/calendarView) : astreintes, absences.
        return tuple(p for p in paths if re.fullmatch(r'/groups/[0-9a-f-]{36}', p))

    async def _post(self, endpoint: str, tool: str, arguments: dict[str, Any],
                    call_headers: dict[str, str] | None = None) -> dict[str, Any]:
        context = call_headers if call_headers is not None else (self._headers() if self._headers else {})
        headers = {'Authorization': f'Bearer {await self._token()}', 'Accept': 'application/json, text/event-stream',
                   **context}
        # trust_env : l'hébergement Foundry peut imposer un proxy sortant (comme pour le modèle et AI Search).
        async with httpx.AsyncClient(transport=self._transport, timeout=60, follow_redirects=False) as client:
            response = await client.post(endpoint, headers=headers, json={
                'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': tool, 'arguments': arguments}})
        response.raise_for_status()
        return response.json()

    @staticmethod
    def _toolbox_error(payload: dict[str, Any], label: str) -> None:
        """Erreur JSON-RPC de la toolbox (aucun appel au serveur) : consentement à demander ou indisponibilité."""
        message = str(payload['error'].get('message', ''))
        # Le lien peut être le message entier ou figurer dans le JSON imbriqué des sources en échec.
        link = CONSENT_URL.search(message)
        if link:
            raise WorkIQConsentRequired(link.group(0))
        if PASSTHROUGH_FAILURE.search(message):
            # Connexion « passthrough Entra » : sans jeton utilisateur Foundry (canal Teams / Copilot), elle ne peut
            # pas résoudre l'identité. Comportement attendu : la toolbox OAuth prend le relais, sans bruit d'erreur.
            logger.info('%s_passthrough_unavailable', label)
            raise WorkIQUnavailable(PASSTHROUGH)
        logger.warning('%s_toolbox_error: %s', label, message[:600] if label != 'mail' else f'{len(message)} car.')
        raise WorkIQUnavailable(f'{label}_toolbox_error')

    async def _calendar(self, name: str, arguments: dict[str, Any], *, mutation: bool = False,
                        call_headers: dict[str, str] | None = None) -> tuple[dict[str, Any], str]:
        return await self._m365('calendar', name, arguments, mutation=mutation, call_headers=call_headers)

    async def _m365(self, label: str, name: str, arguments: dict[str, Any], *, mutation: bool = False,
                    call_headers: dict[str, str] | None = None) -> tuple[dict[str, Any], str]:
        """Appel à un serveur Agent 365 (`calendar` ou `mail`) : objet JSON de la réponse et texte brut.

        Les toolboxes sont essayées dans l'ordre (la dernière qui a répondu en premier). Une toolbox en erreur
        avant tout appel au serveur passe la main ; une réponse du serveur, même en échec, est définitive.
        Le texte d'un appel `mail` n'est jamais journalisé (il peut reprendre le message, donc un secret).
        """
        consent: WorkIQConsentRequired | None = None
        endpoints, preferred = getattr(self, f'{label}_endpoints'), getattr(self, f'{label}_endpoint')
        for endpoint in ordered(endpoints, preferred):
            try:
                payload = await self._post(endpoint, f'{label}___{name}', arguments, call_headers)
                if payload.get('error'):
                    self._toolbox_error(payload, label)
            except WorkIQConsentRequired as exc:
                consent = consent or exc
                continue
            except WorkIQUnavailable as exc:
                if str(exc) == PASSTHROUGH:
                    skip(endpoint)
                elif str(exc) == 'no_call_context':
                    raise
                continue
            except (httpx.TimeoutException, httpx.TransportError):
                if mutation:
                    raise
                continue
            setattr(self, f'{label}_endpoint', endpoint)
            result = payload.get('result') or {}
            text = ' '.join(c.get('text', '') for c in result.get('content') or [] if isinstance(c, dict))
            if result.get('isError'):
                logger.warning('%s_tool_error: %s', label, text[:300] if label != 'mail' else f'{len(text)} car.')
                return {}, text
            return _tool_json(text), text
        raise consent or WorkIQUnavailable(f'{label}_unavailable')

    async def block_personal(self, *, subject: str, start: datetime, end: datetime) -> dict[str, Any]:
        """Blocage dans l'agenda de l'appelant (sans invité) via le serveur Agenda Work IQ.

        Lève WorkIQConsentRequired / WorkIQUnavailable avant tout envoi au serveur, WorkIQUncertain si le
        résultat d'une écriture partie n'est pas vérifiable, WorkIQPolicyDenied si le serveur l'a refusée.
        """
        try:
            data, text = await self._calendar('CreateEvent', {
                'subject': subject, 'attendeeEmails': [],
                'startDateTime': start.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S'),
                'endDateTime': end.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S'), 'timeZone': 'UTC',
                'isOnlineMeeting': False, 'allowNewTimeProposals': False}, mutation=True)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise WorkIQUncertain() from exc
        if not data.get('id'):
            raise WorkIQPolicyDenied(text[:200]) if text else WorkIQUncertain()
        return data

    async def _call(self, name: str, arguments: dict[str, Any], call_headers: dict[str, str] | None = None
                    ) -> dict[str, Any]:
        payload = await self._post(self.endpoint, f'workiq___{name}', arguments, call_headers)
        if payload.get('error'):
            self._toolbox_error(payload, 'workiq')
        if isinstance(payload.get('result'), dict) and payload['result'].get('isError') and not isinstance(
                payload['result'].get('structuredContent'), dict):
            texts = ' '.join(c.get('text', '') for c in payload['result'].get('content') or [] if isinstance(c, dict))
            logger.warning('workiq_tool_error: %s', texts[:300])
        result = payload.get('result') or {}
        content = result.get('structuredContent')
        if not isinstance(content, dict):
            texts = [c.get('text', '') for c in result.get('content') or [] if isinstance(c, dict)]
            try:
                content = json.loads(texts[0]) if texts else {}
            except ValueError:
                content = {}
        return content if isinstance(content, dict) else {}

    async def ask(self, question: str, call_headers: dict[str, str] | None = None) -> str:
        """Recherche Microsoft 365 (SharePoint, fichiers, courriels) via Work IQ, avec les droits délégués du tour.

        Lecture seule. Lève WorkIQConsentRequired si la connexion OAuth demande un consentement,
        WorkIQUnavailable si aucune toolbox ne répond.
        """
        consent: WorkIQConsentRequired | None = None
        for endpoint in ordered(self.endpoints, self.endpoint):
            try:
                payload = await self._post(endpoint, 'workiq___ask', {'question': question[:500],
                                                                      'timeZone': 'Europe/Paris'}, call_headers)
                if payload.get('error'):
                    self._toolbox_error(payload, 'workiq')
            except WorkIQConsentRequired as exc:
                consent = consent or exc
                continue
            except WorkIQUnavailable as exc:
                if str(exc) == PASSTHROUGH:
                    skip(endpoint)
                continue
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning('workiq_ask_failed: %s: %s', type(exc).__name__, str(exc)[:300])
                continue
            self.endpoint = endpoint
            result = payload.get('result') or {}
            structured = result.get('structuredContent')
            answer = structured.get('answer') if isinstance(structured, dict) else None
            if not isinstance(answer, str) or not answer.strip():
                answer = ' '.join(c.get('text', '') for c in result.get('content') or [] if isinstance(c, dict))
            if result.get('isError') or not answer.strip():
                logger.warning('workiq_ask_error: %s', answer[:300])
                raise WorkIQUnavailable('ask_failed')
            return answer.strip()
        raise consent or WorkIQUnavailable('ask_unavailable')

    async def whoami(self, call_headers: dict[str, str] | None = None) -> dict[str, Any]:
        """Diagnostic : identité Microsoft 365 vue par Work IQ pour l'appel en cours (aucune donnée métier)."""
        consent: WorkIQConsentRequired | None = None
        for endpoint in ordered(self.endpoints, self.endpoint):
            previous, self.endpoint = self.endpoint, endpoint
            try:
                content = await self._call('fetch', {'entityUrls': ['/me?$select=id']}, call_headers)
                break
            except WorkIQConsentRequired as exc:
                consent = consent or exc
            except WorkIQUnavailable as exc:
                if str(exc) == PASSTHROUGH:
                    skip(endpoint)
            self.endpoint = previous
        else:
            raise consent or WorkIQUnavailable('all_endpoints_failed')
        results = content.get('results') or [{}]
        first = results[0] if isinstance(results[0], dict) else {}
        return {'statusCode': first.get('statusCode'), 'id': (first.get('data') or {}).get('id')}

    async def availability(self, me_oid: str, guest_oid: str, start: datetime, end: datetime,
                           others: tuple[str, ...] = ()) -> Availability:
        consent: WorkIQConsentRequired | None = None
        # La dernière toolbox qui a répondu est essayée en premier (OAuth dans Teams, Entra ailleurs).
        for endpoint in ordered(self.endpoints, self.endpoint):
            self.endpoint = endpoint
            try:
                found = await self._availability(me_oid, guest_oid, start, end, others)
                found.endpoint = endpoint
                # Le consentement à l'agenda est demandé ici aussi : l'invitation en dépend.
                await self._common_slots(found, start, end)
                return found
            except WorkIQConsentRequired as exc:
                consent = consent or exc
            except WorkIQUnavailable as exc:
                if str(exc) == 'identity_mismatch':
                    raise
                if str(exc) == PASSTHROUGH:
                    skip(endpoint)
                elif str(exc) == 'no_call_context':
                    # Routine ou évaluation (invocation) : pas d'utilisateur Teams, donc pas d'agenda délégué.
                    logger.info('workiq_endpoint_unavailable: %s', exc)
                else:
                    logger.warning('workiq_endpoint_unavailable: %s', exc)
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning('workiq_endpoint_failed: %s: %s', type(exc).__name__, str(exc)[:300])
        self.endpoint = self.endpoints[0]
        raise consent or WorkIQUnavailable('all_endpoints_failed')

    async def _availability(self, me_oid: str, guest_oid: str, start: datetime, end: datetime,
                            others: tuple[str, ...] = ()) -> Availability:
        window = (f"startDateTime={start.astimezone(timezone.utc):%Y-%m-%dT%H:%M:%SZ}"
                  f"&endDateTime={end.astimezone(timezone.utc):%Y-%m-%dT%H:%M:%SZ}"
                  '&$select=start,end,showAs,isCancelled&$top=100')
        paths = ['/me?$select=id,displayName,mail', f'/me/calendarView?{window}',
                 f'/users/{guest_oid}?$select=id,displayName,mail', f'/users/{guest_oid}/calendarView?{window}',
                 *(f'{g}/calendarView?{window}' for g in self.shared_calendars)]
        extra = len(paths)
        for oid in others:
            paths += [f'/users/{oid}?$select=id,displayName,mail', f'/users/{oid}/calendarView?{window}']
        results = (await self._call('fetch', {'entityUrls': paths})).get('results')
        if not isinstance(results, list) or len(results) != len(paths):
            raise WorkIQUnavailable('fetch_shape')
        ok = lambda i: results[i].get('statusCode') == 200 and isinstance(results[i].get('data'), dict)
        if not (ok(0) and ok(1) and ok(2)):
            raise WorkIQUnavailable('read_denied')
        me, guest = results[0]['data'], results[2]['data']
        # Défense en profondeur : Work IQ doit agir au nom de la personne du tour Teams.
        if (me.get('id') or '').lower() != me_oid.lower() or (guest.get('id') or '').lower() != guest_oid.lower():
            raise WorkIQUnavailable('identity_mismatch')
        if not me.get('mail') or not guest.get('mail'):
            raise WorkIQUnavailable('no_mailbox')
        found = Availability(me.get('displayName') or '', me['mail'], guest.get('displayName') or '', guest['mail'])
        found.busy += _busy(results[1]['data'].get('value'))
        found.sources.append('votre agenda Outlook')
        if ok(3):
            found.busy += _busy(results[3]['data'].get('value'))
            found.guest_calendar_read = True
            found.sources.append(f"l’agenda de {found.guest_name or 'l’arrivant'}")
        for i, _ in enumerate(self.shared_calendars, start=4):
            if ok(i):
                found.busy += _busy(results[i]['data'].get('value'))
                found.sources.append('l’agenda partagé du support')
        for n, oid in enumerate(others):
            profile, calendar = extra + 2 * n, extra + 2 * n + 1
            person = results[profile].get('data') if ok(profile) else None
            # Participant facultatif : profil illisible ou autre identité = simplement ignoré.
            if not person or (person.get('id') or '').lower() != oid.lower() or not person.get('mail'):
                continue
            found.others.append((person.get('displayName') or '', person['mail']))
            if ok(calendar):
                found.busy += _busy(results[calendar]['data'].get('value'))
                found.sources.append(f"l’agenda de {person.get('displayName') or 'un participant'}")
        return found

    async def _common_slots(self, found: Availability, start: datetime, end: datetime) -> None:
        """FindMeetingTimes : Outlook croise la disponibilité de l'organisateur et celle de l'arrivant."""
        if not self.calendar_endpoint:
            return
        try:
            data, _ = await self._calendar('FindMeetingTimes', {
                'attendeeEmails': [found.guest_mail, *(mail for _, mail in found.others)],
                'meetingDuration': f'PT{SLOT_MINUTES}M',
                'startDateTime': start.astimezone(PARIS).strftime('%Y-%m-%dT09:00:00'),
                'endDateTime': end.astimezone(PARIS).strftime('%Y-%m-%dT17:30:00'),
                'timeZone': 'Romance Standard Time', 'maxCandidates': 20, 'isOrganizerOptional': False,
                'returnSuggestionReasons': True})
        except WorkIQConsentRequired:
            raise
        except (WorkIQUnavailable, httpx.HTTPError, ValueError) as exc:
            logger.warning('calendar_find_failed: %s', exc)
            return
        found.suggested += _free_suggestions(data)
        if found.suggested:
            found.guest_calendar_read = True
            found.sources.append(f"la disponibilité de {found.guest_name or 'l’arrivant'} (Outlook)")

    async def invite(self, *, subject: str, html: str, start: datetime, end: datetime, attendee: tuple[str, str],
                     location: str, transaction_id: str, endpoint: str = '',  # noqa: ARG002
                     others: tuple[tuple[str, str], ...] = ()) -> dict[str, Any]:
        """Invitation de l'arrivant (et d'autres participants) par le serveur Agenda : vrai événement Outlook."""
        return await self.create_event(subject=subject, html=html, start=start, end=end,
                                       attendees=[attendee[1], *(mail for _, mail in others)], location=location)

    async def send_mail(self, *, to: list[str], subject: str, html: str, draft_only: bool = False) -> str:
        """Écriture (après approbation sur carte uniquement) : e-mail envoyé avec les droits de l'appelant.

        Serveur Mail d'Agent 365 (`mcp_MailTools`), indépendant de la politique d'écriture Work IQ. Renvoie « sent »
        ou « draft » (brouillon déposé dans ses Brouillons Outlook si l'envoi est refusé). Lève WorkIQPolicyDenied si
        l'envoi et le brouillon sont refusés, WorkIQUncertain si le résultat d'un envoi parti n'est pas vérifiable.
        Le contenu n'est jamais journalisé ni conservé (il peut porter un secret à usage unique).
        """
        return (await self.send_mail_detail(to=to, subject=subject, html=html, draft_only=draft_only))[0]

    async def send_mail_detail(self, *, to: list[str], subject: str, html: str, draft_only: bool = False,
                               call_headers: dict[str, str] | None = None) -> tuple[str, str]:
        """Comme send_mail, avec l'identifiant du message renvoyé par le serveur (diagnostic)."""
        if not self.mail_endpoints:
            raise WorkIQUnavailable('mail_not_configured')
        arguments = {'to': list(to), 'subject': subject[:250], 'body': html, 'contentType': 'HTML'}
        attempts = [('draft', 'CreateDraftMessage')] if draft_only else [
            ('sent', 'SendEmailWithAttachments'), ('draft', 'CreateDraftMessage')]
        denied = False
        for outcome, tool in attempts:
            try:
                data, text = await self._m365('mail', tool, arguments, mutation=True, call_headers=call_headers)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                raise WorkIQUncertain() from exc
            message = data.get('data') if isinstance(data.get('data'), dict) else {}
            status = str(data.get('message') or '').lower()
            if message.get('sent') is True or (outcome == 'draft' and (message or 'success' in status)):
                return outcome, str(message.get('messageId') or message.get('id') or '')
            if not data and DENIED.search(text):
                denied = True
                continue
            if data or 'success' in text.lower():
                # Réponse du serveur sans preuve d'envoi : le message a pu partir, aucun repli.
                raise WorkIQUncertain()
            logger.warning('mail_refused tool=%s', tool)
            break
        raise WorkIQPolicyDenied('mail') if denied else WorkIQUnavailable('mail_refused')

    async def cancel_event(self, event_id: str, comment: str = '',
                           call_headers: dict[str, str] | None = None) -> bool:
        """Annule un événement dont l'appelant est l'organisateur (participants prévenus, retiré de l'agenda)."""
        if not self.calendar_endpoints:
            raise WorkIQUnavailable('calendar_not_configured')
        data, text = await self._calendar('CancelEvent', {'eventId': event_id, 'comment': comment[:200]},
                                          mutation=True, call_headers=call_headers)
        return bool(data) or 'cancelled successfully' in text.lower()

    async def find_meeting_times(self, attendees: list[str], start: datetime, end: datetime, *,
                                 minutes: int = SLOT_MINUTES) -> list[tuple[datetime, datetime]]:
        """Lecture seule : créneaux où l'organisateur et tous les participants sont libres (Outlook)."""
        if not self.calendar_endpoints:
            raise WorkIQUnavailable('calendar_not_configured')
        data, text = await self._calendar('FindMeetingTimes', {
            'attendeeEmails': list(attendees), 'meetingDuration': f'PT{minutes}M',
            'startDateTime': start.astimezone(PARIS).strftime('%Y-%m-%dT%H:%M:%S'),
            'endDateTime': end.astimezone(PARIS).strftime('%Y-%m-%dT%H:%M:%S'),
            'timeZone': 'Romance Standard Time', 'maxCandidates': 20, 'isOrganizerOptional': False,
            'returnSuggestionReasons': True})
        if not data and text:
            raise WorkIQUnavailable('calendar_find_failed')
        return _free_suggestions(data)

    async def create_event(self, *, subject: str, start: datetime, end: datetime, attendees: list[str],
                           html: str = '', location: str = '',
                           call_headers: dict[str, str] | None = None) -> dict[str, Any]:
        """Écriture (après confirmation sur carte uniquement) : vrai événement Outlook dont l'appelant est
        l'organisateur ; Outlook envoie l'invitation aux participants. Renvoie l'événement (avec son `id`) ou lève
        une exception : jamais de succès sans identifiant d'événement."""
        if not self.calendar_endpoints:
            raise WorkIQUnavailable('calendar_not_configured')
        try:
            data, text = await self._calendar('CreateEvent', {
                'subject': subject, 'attendeeEmails': list(attendees),
                'startDateTime': start.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S'),
                'endDateTime': end.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S'), 'timeZone': 'UTC',
                'bodyContent': html, 'bodyContentType': 'HTML', 'location': location,
                'isOnlineMeeting': False, 'allowNewTimeProposals': True}, mutation=True, call_headers=call_headers)
        except WorkIQUnavailable:
            raise
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise WorkIQUncertain() from exc
        if not data:
            if DENIED.search(text):
                raise WorkIQPolicyDenied(text[:200])
            if 'success' in text.lower():
                # Créé sans identifiant lisible : l'invitation a pu partir, aucun lien de secours.
                raise WorkIQUncertain()
            raise WorkIQUnavailable('calendar_create_failed')
        if not data.get('id'):
            raise WorkIQUncertain()
        return data


def personal_calendar_writer(scheduler: WorkIQScheduler, subject: str):
    """Writer du parcours « Bloquer dans mon agenda » (CalendarWriter) adossé au serveur Agenda Work IQ."""
    from .calendar_flow import CalendarConsentRequired, CalendarUnavailableBeforeWrite

    async def write(*, start: str, end: str, transaction_id: str) -> str:  # noqa: ARG001 — verrou côté assistant
        try:
            event = await scheduler.block_personal(subject=subject, start=datetime.fromisoformat(start),
                                                   end=datetime.fromisoformat(end))
        except WorkIQConsentRequired as exc:
            raise CalendarConsentRequired(exc.url) from None
        except (WorkIQUnavailable, WorkIQPolicyDenied):
            # Refus avant écriture (toolbox) ou refus explicite du serveur : aucun événement créé.
            raise CalendarUnavailableBeforeWrite() from None
        return str(event['id'])

    return write


def hosted_scheduler(endpoint: str, shared_calendars: tuple[str, ...] = (),
                     calendar_endpoint: str = '', mail_endpoint: str = '') -> WorkIQScheduler:
    """Agent hébergé : identité managée vers la toolbox + identifiant d'appel Foundry (contexte utilisateur)."""
    import asyncio

    from azure.ai.agentserver.core import get_request_context
    from azure.identity import DefaultAzureCredential

    # Même chaîne d'identité que le modèle et AI Search (identité de l'agent en hébergement).
    credential = DefaultAzureCredential()

    async def token() -> str:
        return (await asyncio.to_thread(credential.get_token, 'https://ai.azure.com/.default')).token

    def headers() -> dict[str, str]:
        ctx = get_request_context()
        if not ctx.call_id:
            raise WorkIQUnavailable('no_call_context')
        return ctx.platform_headers()

    endpoints = tuple(e.strip() for e in endpoint.split(',') if e.strip())
    return WorkIQScheduler(endpoints, token, headers=headers, shared_calendars=shared_calendars,
                           calendar_endpoint=calendar_endpoint, mail_endpoint=mail_endpoint)

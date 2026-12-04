"""Synthèse quotidienne proactive (RH et technicien), calculée sans modèle : fiable et sans coût à chaque routine."""
from __future__ import annotations

from datetime import date

import httpx

from ..timeline import countdown, days_left
from .catalog import account_from_comments, credentials_sent
from .portfolio import Portfolio, name_of, preparation, summary, technician_queue


async def build_digest(http: httpx.AsyncClient, role: str, today: date) -> str:
    portfolio = Portfolio(http, support=role == 'technician')
    details = await portfolio.details()
    week = [d for d in details if (left := days_left(d, today)) is not None and 0 <= left <= 7]
    lines = [f'**Synthèse du jour · {len(details)} arrivée(s) en cours, {len(week)} cette semaine**', '']
    if not details:
        return lines[0] + '\n\nAucune arrivée en cours.'
    if role == 'hr':
        lines += ['| Arrivée | Date | Avancement | À surveiller |', '|---|---|---|---|']
        actions: list[str] = []
        for d in details[:10]:
            s = summary(d, today)
            watch = ', '.join(s['en_retard']) or '—'
            lines.append(f"| {s['personne']} ({s['reference']}) | {countdown(s['j_moins'])} | {s['avancement']} | {watch} |")
            name = s['personne']
            account = account_from_comments(d.get('comments') or [])
            if s['en_retard']:
                actions.append(f'Relancer le support pour {name} ({", ".join(s["en_retard"])})')
            if account and not credentials_sent(d.get('comments') or []):
                actions.append(f'Faire transmettre les identifiants de {name} à son manager')
            if s['reunion_remise']['etat'] == 'none' and (s['j_moins'] or 99) <= 3:
                actions.append(f'Proposer la réunion de remise de {name}')
        lines += ['', '**Actions suggérées**'] + ([f'- {a}' for a in actions[:6]] or ['- Rien d’urgent.'])
    else:
        queue = technician_queue(details, today)
        due = [q for q in queue if q['en_retard'] or q['cette_semaine']]
        lines += ['| Échéance | Arrivée | Étape |', '|---|---|---|']
        lines += [f"| {'⚠️ ' if q['en_retard'] else ''}{q['echeance']} | {q['personne']} ({q['reference']}) | "
                  f"{q['etape']} |" for q in due[:10]] or ['| — | — | Rien d’échu cette semaine |']
        stock: list[str] = []
        for d in details:
            if (days_left(d, today) or 99) <= 21:
                stock += [f"{name_of({**d['ticket'], 'onboarding': d.get('onboarding') or {}})} : {a}"
                          for a in preparation(d, today)['alertes_stock']]
        if stock:
            lines += ['', '**Stock à anticiper**'] + [f'- {s}' for s in stock[:5]]
    lines += ['', 'Demandez-moi le détail en langage naturel (« où en est Jordan ? »).']
    return '\n'.join(lines)

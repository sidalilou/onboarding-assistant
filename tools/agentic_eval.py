"""Évaluation locale de l'orchestration agentique : bouchon ITSM en mémoire + vrai modèle Foundry (az login).

    python tools/agentic_eval.py --endpoint https://<compte>.services.ai.azure.com --model <déploiement> [--role hr]

Même jeu de scénarios que l'invocation `agentic_eval` de l'agent déployé. Données fictives uniquement.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'mock-api'), str(ROOT / 'mcp-server')]

TENANT = 'aaaaaaaa-0000-4000-8000-000000000001'
TECH, NEWCOMER, HR = (f'bbbbbbbb-0000-4000-8000-00000000000{i}' for i in (1, 2, 4))


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--endpoint', required=True)
    parser.add_argument('--model', required=True)
    parser.add_argument('--role', choices=('hr', 'technician', 'newcomer'))
    parser.add_argument('--out', default='')
    args = parser.parse_args()

    import httpx
    from agent_framework_openai import OpenAIChatClient
    from azure.identity.aio import AzureCliCredential
    from mock_api.app import create_app
    from mock_api.pilot_case import PilotCase
    from mock_api.store import Store, parse_user_aliases
    from onboarding_mcp.case_store import MemoryCaseBackend

    from agent.agentic.evaluation import run_eval
    from agent.agentic.harness import DeskAgent
    from agent.hr_desk import HRDesk
    from agent.knowledge import build_knowledge
    from agent.newcomer_desk import NewcomerDesk
    from agent.pilot_profiles import PilotProfiles
    from agent.storage import MemoryConversationStore
    from agent.technician import TechnicianDesk

    aliases = f'{TECH}=support,{NEWCOMER}=autre-collaborateur,{HR}=rh'
    profiles = PilotProfiles.from_aliases(aliases, TENANT)
    seed = Store.seeded(rate_limit_per_minute=None)
    seed.user_aliases = parse_user_aliases(aliases)
    transport = httpx.ASGITransport(app=create_app(seed, pilot=PilotCase(MemoryCaseBackend())))
    store = MemoryConversationStore()
    url = 'http://127.0.0.1:8080'
    tech = TechnicianDesk(profiles, url, store, transport=transport)
    hr = HRDesk(profiles, url, store, transport=transport)
    newcomer = NewcomerDesk(profiles, url, store, transport=transport)
    credential = AzureCliCredential()
    agent = DeskAgent(lambda: OpenAIChatClient(model=args.model, azure_endpoint=args.endpoint, credential=credential),
                      store, knowledge=build_knowledge(ROOT / 'knowledge', None, None))
    tech.agent = hr.agent = newcomer.agent = agent
    report = await run_eval(hr, tech, profiles, role=args.role, newcomer=newcomer)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text, encoding='utf-8')
    print(json.dumps(report['summary'], ensure_ascii=False, indent=2))
    for row in report['results']:
        print(('OK  ' if row['ok'] else 'KO  ') + row['id'], row['seconds'], 's', row['tools'], row['approvals'],
              '; '.join(row['problems']))


if __name__ == '__main__':
    asyncio.run(main())

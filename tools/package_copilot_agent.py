"""Construit le paquet de l'agent déclaratif Microsoft 365 Copilot (MCP app) à partir de m365/copilot-agent.

Les descriptions d'outils (mcp-tools.json) sont générées depuis le serveur MCP lui-même : le paquet ne peut
pas diverger des outils déployés. L'URL publique du serveur MCP vient de `MCP_SERVER_URL` (ou --mcp-url).

    python tools/package_copilot_agent.py .azure/accueil-copilot-agent.zip --app-id <GUID> \
        --oauth-reference-id <id Developer Portal> --sharepoint-url https://<tenant>.sharepoint.com/sites/<site> \
        --mcp-url https://<application>.<environnement>.<region>.azurecontainerapps.io/mcp
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'm365' / 'copilot-agent'
MCP_URL_ENV = 'MCP_SERVER_URL'
TEXT_FILES = ('manifest.json', 'declarativeAgent.json', 'ai-plugin.json', 'instruction.txt')


def resolve_mcp_url(value: str | None = None) -> str:
    url = (value or os.environ.get(MCP_URL_ENV, '')).strip()
    if not url:
        raise SystemExit(f'{MCP_URL_ENV} manquant : URL publique HTTPS du serveur MCP (https://.../mcp), ou --mcp-url.')
    return url


def mcp_tools(mcp_url: str) -> dict:
    sys.path[:0] = [str(ROOT / 'mcp-server'), str(ROOT / 'mock-api')]
    from mock_api.store import Store
    from onboarding_mcp.server import build_server

    class Unused:
        async def call(self, *_):
            raise RuntimeError('non appelé lors de la génération')

        async def verify_token(self, _token):
            return None

    server = build_server(Store.seeded(), verifier=Unused(), tenant_id='00000000-0000-4000-8000-000000000000',
                          app_id='00000000-0000-4000-8000-000000000000', resource_url=mcp_url, bridge=Unused())
    tools = asyncio.run(server.list_tools())
    return {'tools': [t.model_dump(by_alias=True, exclude_none=True) for t in tools]}


def build(destination: Path, *, app_id: str, oauth_reference_id: str, sharepoint_url: str, version: str,
          mcp_url: str) -> None:
    UUID(app_id)
    if not re.fullmatch(r'https://[a-z0-9-]+\.sharepoint\.com/sites/[\w.-]+/?', sharepoint_url):
        raise ValueError('URL de site SharePoint attendue (https://<tenant>.sharepoint.com/sites/<site>).')
    if not mcp_url.startswith('https://') or not oauth_reference_id.strip():
        raise ValueError('URL MCP HTTPS et identifiant OAuth du Developer Portal requis.')
    values = {'COPILOT_APP_ID': app_id, 'OAUTH_REFERENCE_ID': oauth_reference_id.strip(), 'MCP_SERVER_URL': mcp_url,
              'SHAREPOINT_SITE_URL': sharepoint_url.rstrip('/'), 'VERSION': version}
    files: dict[str, bytes] = {}
    for name in TEXT_FILES:
        text = (SOURCE / name).read_text(encoding='utf-8')
        text = re.sub(r'\$\{\{(\w+)\}\}', lambda m: values[m.group(1)], text)
        files[name] = text.encode()
    files['mcp-tools.json'] = json.dumps(mcp_tools(mcp_url), ensure_ascii=False, indent=2).encode()
    plugin = json.loads(files['ai-plugin.json'])
    declared = {f['name'] for f in plugin['functions']}
    served = {t['name'] for t in json.loads(files['mcp-tools.json'])['tools']}
    if declared != served:
        raise ValueError(f'Fonctions du plugin et outils MCP différents : {sorted(declared ^ served)}')
    for name in ('color.png', 'outline.png'):
        files[name] = (SOURCE / name).read_bytes()
    with ZipFile(destination, 'w', ZIP_DEFLATED) as output:
        for name, content in files.items():
            output.writestr(name, content)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--app-id', required=True)
    parser.add_argument('--oauth-reference-id', required=True)
    parser.add_argument('--sharepoint-url', required=True)
    parser.add_argument('--mcp-url', help=f'Défaut : variable {MCP_URL_ENV}.')
    parser.add_argument('--version', default='1.0.0')
    args = parser.parse_args()
    build(args.destination, app_id=args.app_id, oauth_reference_id=args.oauth_reference_id,
          sharepoint_url=args.sharepoint_url, version=args.version, mcp_url=resolve_mcp_url(args.mcp_url))
    print(f'Paquet écrit : {args.destination}')

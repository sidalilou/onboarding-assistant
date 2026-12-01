"""Inscription OAuth de l'agent déclaratif Copilot dans le Teams Developer Portal, puis construction du paquet.

Le Developer Portal n'accepte que les clients autorisés (Agents Toolkit) : la connexion se fait une fois par
code d'appareil, avec un compte administrateur du tenant du pilote. Les valeurs viennent de l'environnement azd
(`azd env get-values`, complété par les variables du processus) : COPILOT_APP_ID, COPILOT_OAUTH_CLIENT_ID,
COPILOT_OAUTH_CLIENT_SECRET, COPILOT_SHAREPOINT_SITE, MCP_SERVER_URL (ou --mcp-url), MCP_API_CLIENT_ID
(inscription Entra de l'API MCP, portée `api://<id>/Tickets.Self`), AZURE_TENANT_ID (ou --tenant).

    python tools/register_copilot_oauth.py .azure/accueil-copilot-agent.zip

Une inscription existante est réutilisée si COPILOT_OAUTH_REFERENCE_ID est déjà défini (--force pour en créer une).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from package_copilot_agent import MCP_URL_ENV, build, resolve_mcp_url  # noqa: E402

TOOLKIT_CLIENT = '7ea7c24c-b1f6-4a20-9d11-9ae12e9e7ac0'  # Microsoft 365 Agents Toolkit (client public)
TEAMS_GRAPH = 'https://teams.microsoft.com/api/platform/v1.0/oAuthConfigurations'
API_CLIENT_ENV = 'MCP_API_CLIENT_ID'


def api_scope(api_client_id: str) -> str:
    return f'api://{api_client_id}/Tickets.Self'


def azd_values() -> dict[str, str]:
    out = subprocess.run(['azd', 'env', 'get-values'], capture_output=True, text=True, check=True, cwd=ROOT).stdout
    return {k: v.strip().strip('"') for k, _, v in (line.partition('=') for line in out.splitlines()) if k}


def azd_set(name: str, value: str) -> None:
    subprocess.run(['azd', 'env', 'set', name, value], check=True, cwd=ROOT, capture_output=True)


def device_token(tenant: str) -> str:
    import msal

    app = msal.PublicClientApplication(TOOLKIT_CLIENT, authority=f'https://login.microsoftonline.com/{tenant}')
    flow = app.initiate_device_flow(scopes=['https://teamsgraph.teams.microsoft.com/.default'])
    if 'user_code' not in flow:
        raise SystemExit(f"Connexion impossible : {flow.get('error_description')}")
    print(flow['message'], flush=True)
    result = app.acquire_token_by_device_flow(flow)
    if 'access_token' not in result:
        raise SystemExit(f"Connexion refusée : {result.get('error_description')}")
    return result['access_token']


def register(token: str, *, tenant: str, app_id: str, client_id: str, secret: str, mcp_url: str,
             api_client_id: str) -> str:
    base = f'https://login.microsoftonline.com/{tenant}/oauth2/v2.0'
    origin = '{0.scheme}://{0.netloc}'.format(urlsplit(mcp_url))
    body = {
        'description': 'Accueil POC - serveur MCP (Copilot)', 'identityProvider': 'Custom',
        'clientId': client_id, 'clientSecret': secret,
        'authorizationEndpoint': f'{base}/authorize', 'tokenExchangeEndpoint': f'{base}/token',
        'tokenRefreshEndpoint': f'{base}/token', 'scopes': [api_scope(api_client_id), 'offline_access'],
        'applicableToApps': 'SpecificApp', 'm365AppId': app_id, 'targetAudience': 'HomeTenant',
        'targetUrlsShouldStartWith': [origin], 'isPKCEEnabled': False,
    }
    response = httpx.post(TEAMS_GRAPH, json=body, timeout=60,
                          headers={'Authorization': f'Bearer {token}', 'Client-Source': 'agentstoolkit'})
    if response.status_code >= 400:
        raise SystemExit(f'Inscription refusée ({response.status_code}) : {response.text[:400]}')
    return response.json()['configurationRegistrationId']['oAuthConfigId']


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--tenant')
    parser.add_argument('--version', default='1.0.0')
    parser.add_argument('--mcp-url', help=f'Défaut : variable {MCP_URL_ENV}.')
    parser.add_argument('--force', action='store_true', help='Créer une nouvelle inscription même si une existe.')
    args = parser.parse_args()
    env = {**azd_values(), **os.environ}
    tenant = args.tenant or env.get('AZURE_TENANT_ID') or env.get('EXPECTED_TENANT_ID')
    reference = env.get('COPILOT_OAUTH_REFERENCE_ID')
    registering = not reference or args.force
    missing = [k for k in ('COPILOT_APP_ID', 'COPILOT_OAUTH_CLIENT_ID', 'COPILOT_OAUTH_CLIENT_SECRET',
                           'COPILOT_SHAREPOINT_SITE') if not env.get(k)] + ([] if tenant else ['AZURE_TENANT_ID'])
    missing += [] if args.mcp_url or env.get(MCP_URL_ENV) else [MCP_URL_ENV]
    missing += [API_CLIENT_ENV] if registering and not env.get(API_CLIENT_ENV) else []
    if missing:
        raise SystemExit('Valeurs manquantes dans l’environnement azd : ' + ', '.join(missing))
    mcp_url = resolve_mcp_url(args.mcp_url or env.get(MCP_URL_ENV))
    if registering:
        reference = register(device_token(tenant), tenant=tenant, app_id=env['COPILOT_APP_ID'],
                             client_id=env['COPILOT_OAUTH_CLIENT_ID'], secret=env['COPILOT_OAUTH_CLIENT_SECRET'],
                             mcp_url=mcp_url, api_client_id=env[API_CLIENT_ENV])
        azd_set('COPILOT_OAUTH_REFERENCE_ID', reference)
        print('Inscription OAuth créée et enregistrée dans l’environnement azd.')
    build(args.destination, app_id=env['COPILOT_APP_ID'], oauth_reference_id=reference,
          sharepoint_url=env['COPILOT_SHAREPOINT_SITE'], version=args.version, mcp_url=mcp_url)
    print(json.dumps({'package': str(args.destination), 'appId': env['COPILOT_APP_ID']}, ensure_ascii=False))


if __name__ == '__main__':
    main()

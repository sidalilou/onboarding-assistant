"""Crée les connexions et toolboxes Foundry utilisées par l'agent pour Work IQ et l'agenda Microsoft 365.

Connexions du projet (ARM) :
- workiq-entra / m365-calendar : UserEntraToken (hors Teams) ;
- workiq-mcp / m365-calendar-oauth : OAuth2 délégué (canal Teams), avec l'application Entra fournie.
Toolboxes : onboarding-workiq-entra, onboarding-workiq-oauth, onboarding-calendar, onboarding-calendar-oauth.

Les valeurs du projet viennent de l'environnement azd. L'application OAuth est passée en argument ; son secret
est lu dans WORKIQ_OAUTH_CLIENT_SECRET et n'est jamais affiché.

    $env:WORKIQ_OAUTH_CLIENT_SECRET = "<secret>"
    python tools/setup_workiq.py --client-id <appId>

Le script affiche les URI de redirection à ajouter à l'application Entra et renseigne WORKIQ_TOOLBOX_ENDPOINT et
WORKIQ_CALENDAR_ENDPOINT dans l'environnement azd. Il est idempotent (une nouvelle version de toolbox par exécution).

Mode direct (`--direct`, sans toolbox) : renseigne WORKIQ_CLIENT_ID et le secret (stocké dans Key Vault au
prochain `azd provision`) et affiche l'URI de redirection `<serveur MCP>/workiq/callback`.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARM_API = '2025-06-01'
WORKIQ_URL = 'https://workiq.svc.cloud.microsoft/mcp'
WORKIQ_AUDIENCE = 'fdcc1f02-fc51-4226-8753-f668596af7f7'  # Work IQ (application Microsoft)
AGENT_TOOLS_AUDIENCE = 'ea9ffc3e-8a23-4a7d-836d-234d7c7565c1'  # Agent Tools (serveurs MCP Microsoft 365)
WORKIQ_TOOLS = ['fetch', 'call_function', 'create_entity', 'do_action', 'ask', 'search_paths']


def az(*args: str, body: dict | None = None) -> dict:
    cmd = ['az', *args, '-o', 'json']
    if body is not None:
        cmd += ['--body', json.dumps(body)]
    out = subprocess.run(cmd, capture_output=True, text=True, shell=os.name == 'nt')
    if out.returncode:
        raise SystemExit(f"az {' '.join(args[:3])} : {out.stderr.strip()[:400]}")
    return json.loads(out.stdout or '{}')


def azd_values() -> dict[str, str]:
    out = subprocess.run(['azd', 'env', 'get-values'], capture_output=True, text=True, check=True, cwd=ROOT,
                         shell=os.name == 'nt').stdout
    return {k: v.strip().strip('"') for k, _, v in (line.partition('=') for line in out.splitlines()) if k}


def setup_direct(client_id: str, secret: str, env: dict[str, str], vault: bool) -> None:
    """Mode direct : variables azd seulement (aucune toolbox). WORKIQ_MODE n'est pas modifié."""
    mcp = env.get('MCP_SERVER_URL', '').removesuffix('/mcp')
    if not mcp.startswith('https://'):
        raise SystemExit('Serveur MCP requis (pont Copilot actif, étape 9) : MCP_SERVER_URL absent.')
    values = {'WORKIQ_CLIENT_ID': client_id, 'WORKIQ_AUTH_BASE_URL': mcp, 'WORKIQ_CLIENT_SECRET': secret}
    if vault:
        # Mode entreprise : le secret part dans Key Vault au prochain `azd provision`, puis est vidé de l'env azd.
        values['WORKIQ_CLIENT_SECRET_IN_VAULT'] = 'true'
    for key, value in values.items():
        subprocess.run(['azd', 'env', 'set', key, value], check=True, cwd=ROOT, capture_output=True,
                       shell=os.name == 'nt')
        print(f'azd env : {key} renseigné')
    print('\nAjouter cette URI de redirection (plateforme Web) à l’application Entra', client_id, ':')
    print('  ', f'{mcp}/workiq/callback')
    if not vault:
        print('\nServeur MCP créé à la main (étape 9) : lui donner le secret et l’application :')
        print('   az containerapp secret set -g <groupe> -n onboarding-mcp --secrets workiq-secret=<secret>')
        print('   az containerapp update -g <groupe> -n onboarding-mcp --set-env-vars '
              f'WORKIQ_CLIENT_ID={client_id} WORKIQ_CLIENT_SECRET=secretref:workiq-secret')
    print('Puis : azd provision, azd env set WORKIQ_MODE direct, azd deploy onboarding-assistant.')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--client-id', required=True, help='Application Entra des connexions OAuth2.')
    parser.add_argument('--direct', action='store_true',
                        help='Mode direct (sans toolbox) : prépare la connexion déléguée hébergée par le serveur MCP.')
    parser.add_argument('--vault', action='store_true',
                        help='Avec --direct : secret client stocké dans Key Vault (serveur MCP déployé par Bicep).')
    args = parser.parse_args()
    secret = os.environ.get('WORKIQ_OAUTH_CLIENT_SECRET', '')
    if not secret:
        raise SystemExit('Définir WORKIQ_OAUTH_CLIENT_SECRET (secret de l’application Entra).')
    env = azd_values()
    if args.direct:
        return setup_direct(args.client_id, secret, env, args.vault)
    tenant = env['AZURE_TENANT_ID']
    sub = env.get('AZURE_SUBSCRIPTION_ID') or az('account', 'show')['id']
    project = (f"/subscriptions/{sub}/resourceGroups/{env['AZURE_RESOURCE_GROUP']}/providers/"
               f"Microsoft.CognitiveServices/accounts/{env['AZURE_AI_ACCOUNT_NAME']}/projects/"
               f"{env['AZURE_AI_PROJECT_NAME']}")
    endpoint = env['AZURE_AI_PROJECT_ENDPOINT'].rstrip('/')
    login = f'https://login.microsoftonline.com/{tenant}/oauth2/v2.0'
    calendar_url = f'https://agent365.svc.cloud.microsoft/agents/tenants/{tenant}/servers/mcp_CalendarTools'

    def oauth(target: str, scope: str) -> dict:
        return {'category': 'RemoteTool', 'authType': 'OAuth2', 'target': target,
                'authorizationUrl': f'{login}/authorize', 'tokenUrl': f'{login}/token', 'refreshUrl': f'{login}/token',
                'scopes': [scope, 'offline_access'], 'credentials': {'clientId': args.client_id, 'clientSecret': secret}}

    connections = {
        'workiq-entra': {'category': 'RemoteTool', 'authType': 'UserEntraToken', 'target': WORKIQ_URL,
                         'audience': WORKIQ_AUDIENCE},
        'workiq-mcp': oauth(WORKIQ_URL, 'api://workiq.svc.cloud.microsoft/.default'),
        'm365-calendar': {'category': 'RemoteTool', 'authType': 'UserEntraToken', 'target': calendar_url,
                          'audience': AGENT_TOOLS_AUDIENCE},
        'm365-calendar-oauth': oauth(calendar_url, f'api://{AGENT_TOOLS_AUDIENCE}/McpServers.Calendar.All'),
    }
    redirects = []
    for name, props in connections.items():
        created = az('rest', '--method', 'put', '--url',
                     f'https://management.azure.com{project}/connections/{name}?api-version={ARM_API}',
                     body={'properties': props})
        if created.get('properties', {}).get('redirectUrl'):
            redirects.append(created['properties']['redirectUrl'])
        print(f'Connexion {name} : ok')

    token = az('account', 'get-access-token', '--scope', 'https://ai.azure.com/.default')['accessToken']
    import httpx

    toolboxes = {
        'onboarding-workiq-entra': ('workiq', 'workiq-entra', WORKIQ_TOOLS),
        'onboarding-workiq-oauth': ('workiq', 'workiq-mcp', WORKIQ_TOOLS),
        'onboarding-calendar': ('calendar', 'm365-calendar', None),
        'onboarding-calendar-oauth': ('calendar', 'm365-calendar-oauth', None),
    }
    for name, (label, connection, allowed) in toolboxes.items():
        tool = {'type': 'mcp', 'server_label': label, 'require_approval': 'never',
                'project_connection_id': f'{project}/connections/{connection}'}
        if allowed:
            tool['allowed_tools'] = allowed
        response = httpx.post(f'{endpoint}/toolboxes/{name}/versions?api-version=v1', timeout=60,
                              headers={'Authorization': f'Bearer {token}'},
                              json={'description': f'Assistant d’accueil · {connection}', 'tools': [tool]})
        if response.status_code >= 400:
            raise SystemExit(f'Toolbox {name} : {response.status_code} {response.text[:300]}')
        print(f"Toolbox {name} : version {response.json().get('version')}")

    url = lambda name: f'{endpoint}/toolboxes/{name}/mcp?api-version=v1'  # noqa: E731
    values = {'WORKIQ_TOOLBOX_ENDPOINT': f"{url('onboarding-workiq-entra')},{url('onboarding-workiq-oauth')}",
              'WORKIQ_CALENDAR_ENDPOINT': f"{url('onboarding-calendar')},{url('onboarding-calendar-oauth')}"}
    for key, value in values.items():
        subprocess.run(['azd', 'env', 'set', key, value], check=True, cwd=ROOT, capture_output=True,
                       shell=os.name == 'nt')
        print(f'azd env : {key} renseigné')
    print('\nAjouter ces URI de redirection (plateforme Web) à l’application Entra', args.client_id, ':')
    for redirect in sorted(set(redirects)):
        print('  ', redirect)
    print('Puis redéployer l’agent : azd deploy onboarding-assistant')


if __name__ == '__main__':
    sys.exit(main())

"""Crée les connexions et toolboxes Foundry utilisées par l'agent pour Work IQ, l'agenda et le courrier Microsoft 365.

Connexions du projet (ARM) :
- workiq-entra / m365-calendar / m365-mail : UserEntraToken (hors Teams) ;
- workiq-mcp / m365-calendar-oauth / m365-mail-oauth : OAuth2 délégué (canal Teams), avec l'application Entra fournie.
Toolboxes : onboarding-workiq-{entra,oauth}, onboarding-calendar(-oauth), onboarding-mail(-oauth).

Moindre privilège (permissions déléguées de l'application, consentement administrateur) :
- Work IQ : `WorkIQAgent.Ask` seul (questions `ask` et lectures `fetch`) ; ni `WorkIQ.Read` ni `WorkIQ.Act`.
  Outils autorisés : `fetch` et `ask` ; aucune écriture Work IQ (`create_entity`…), la politique du tenant reste
  en lecture seule ;
- Agent 365 Tools : `McpServers.Calendar.All` (créneaux communs, invitation) et `McpServers.Mail.All` (e-mail du
  Temporary Access Pass), seuls scopes publiés pour ces serveurs ; outils limités à ceux que l'agent appelle.

Les valeurs du projet viennent de l'environnement azd. L'application OAuth est passée en argument ; son secret
est lu dans WORKIQ_OAUTH_CLIENT_SECRET et n'est jamais affiché.

    $env:WORKIQ_OAUTH_CLIENT_SECRET = "<secret>"
    python tools/setup_workiq.py --client-id <appId>

Le script affiche les URI de redirection à ajouter à l'application Entra et renseigne WORKIQ_TOOLBOX_ENDPOINT,
WORKIQ_CALENDAR_ENDPOINT et WORKIQ_MAIL_ENDPOINT dans l'environnement azd (toolbox OAuth en premier : c'est la
seule qui résout l'utilisateur dans Teams ; la toolbox Entra sert hors Teams). Il est idempotent (une nouvelle
version de toolbox par exécution).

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
WORKIQ_SCOPE = 'api://workiq.svc.cloud.microsoft/WorkIQAgent.Ask'
# Outils réellement appelés par l'agent : lecture seule côté Work IQ.
WORKIQ_TOOLS = ['fetch', 'ask']
# CancelEvent : seulement pour la tâche de diagnostic `calendar_probe` (annule son propre événement de test).
CALENDAR_TOOLS = ['FindMeetingTimes', 'CreateEvent', 'CancelEvent']
# Envoi du Temporary Access Pass ; brouillon (createMessage) en repli si l'envoi est refusé.
MAIL_TOOLS = ['SendEmailWithAttachments', 'CreateDraftMessage']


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
    servers = f'https://agent365.svc.cloud.microsoft/agents/tenants/{tenant}/servers'
    calendar_url, mail_url = f'{servers}/mcp_CalendarTools', f'{servers}/mcp_MailTools'

    def oauth(target: str, scope: str) -> dict:
        return {'category': 'RemoteTool', 'authType': 'OAuth2', 'target': target,
                'authorizationUrl': f'{login}/authorize', 'tokenUrl': f'{login}/token', 'refreshUrl': f'{login}/token',
                'scopes': [scope, 'offline_access'], 'credentials': {'clientId': args.client_id, 'clientSecret': secret}}

    def entra(target: str, audience: str, scope: str = '') -> dict:
        props = {'category': 'RemoteTool', 'authType': 'UserEntraToken', 'target': target, 'audience': audience}
        return {**props, 'scopes': [scope]} if scope else props

    connections = {
        'workiq-entra': entra(WORKIQ_URL, WORKIQ_AUDIENCE, WORKIQ_SCOPE),
        'workiq-mcp': oauth(WORKIQ_URL, WORKIQ_SCOPE),
        'm365-calendar': entra(calendar_url, AGENT_TOOLS_AUDIENCE),
        'm365-calendar-oauth': oauth(calendar_url, f'api://{AGENT_TOOLS_AUDIENCE}/McpServers.Calendar.All'),
        'm365-mail': entra(mail_url, AGENT_TOOLS_AUDIENCE),
        'm365-mail-oauth': oauth(mail_url, f'api://{AGENT_TOOLS_AUDIENCE}/McpServers.Mail.All'),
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
        'onboarding-calendar': ('calendar', 'm365-calendar', CALENDAR_TOOLS),
        'onboarding-calendar-oauth': ('calendar', 'm365-calendar-oauth', CALENDAR_TOOLS),
        'onboarding-mail': ('mail', 'm365-mail', MAIL_TOOLS),
        'onboarding-mail-oauth': ('mail', 'm365-mail-oauth', MAIL_TOOLS),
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
        version = response.json().get('version')
        # Le point MCP sans version sert la version par défaut : sans promotion, l'ancienne liste d'outils resterait.
        promoted = httpx.patch(f'{endpoint}/toolboxes/{name}?api-version=v1', timeout=60,
                               headers={'Authorization': f'Bearer {token}'}, json={'default_version': version})
        if promoted.status_code >= 400:
            raise SystemExit(f'Toolbox {name} : version par défaut {promoted.status_code} {promoted.text[:300]}')
        print(f'Toolbox {name} : version {version} (par défaut)')

    url = lambda name: f'{endpoint}/toolboxes/{name}/mcp?api-version=v1'  # noqa: E731
    values = {'WORKIQ_TOOLBOX_ENDPOINT': f"{url('onboarding-workiq-oauth')},{url('onboarding-workiq-entra')}",
              'WORKIQ_CALENDAR_ENDPOINT': f"{url('onboarding-calendar-oauth')},{url('onboarding-calendar')}",
              'WORKIQ_MAIL_ENDPOINT': f"{url('onboarding-mail-oauth')},{url('onboarding-mail')}"}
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

"""Publie l'agent hébergé dans Teams et Microsoft 365 Copilot (publication native Foundry).

Équivaut au bouton « Publish to Teams and Microsoft 365 Copilot » du portail Foundry :
Foundry crée l'application Teams et l'enregistre dans le registre Agent 365.

- `--scope Shared` : visible uniquement par la personne qui publie (essais).
- `--scope Tenant` : soumis à l'approbation d'un administrateur dans le centre d'administration
  Microsoft 365 (Agents > Demandes), puis disponible pour les utilisateurs ciblés.

`--app-version` doit augmenter à chaque nouvelle publication.

Exemple :
    python tools/publish_m365.py --scope Shared --app-version 1.0.0
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
from azure.identity import DefaultAzureCredential

ROOT = Path(__file__).resolve().parents[1]
ICONS = ROOT / "m365" / "manifest"


def _azd_env() -> dict[str, str]:
    try:
        out = subprocess.run(
            ["azd", "env", "get-values", "--output", "json"],
            check=True, capture_output=True, text=True, shell=os.name == "nt",
        ).stdout
        return json.loads(out)
    except (OSError, subprocess.CalledProcessError, json.JSONDecodeError):
        return {}


def _icon(name: str) -> str:
    return base64.b64encode((ICONS / name).read_bytes()).decode()


def main() -> int:
    env = {**_azd_env(), **os.environ}
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--endpoint", default=env.get("AZURE_AI_PROJECT_ENDPOINT"), help="endpoint du projet Foundry")
    parser.add_argument("--agent", default="onboarding-assistant")
    parser.add_argument("--scope", choices=["Shared", "Tenant"], default="Shared")
    parser.add_argument("--app-version", required=True, help="version de l'application Teams, ex. 1.0.0")
    parser.add_argument("--display-name", default="Accueil POC")
    parser.add_argument("--website", default="https://learn.microsoft.com/azure/foundry/")
    parser.add_argument("--dry-run", action="store_true", help="affiche la requête sans l'envoyer")
    args = parser.parse_args()
    if not args.endpoint:
        parser.error("endpoint introuvable : lancer depuis un environnement azd ou passer --endpoint")

    body = {
        "agentDisplayName": args.display_name,
        "publishScope": args.scope,
        "publishAsAutopilot": False,
        "appVersion": args.app_version,
        "shortDescription": "Accueil des nouveaux arrivants et support IT",
        "fullDescription": (
            "Accompagne l'arrivée d'un collaborateur : déclaration RH, préparation du poste par le support, "
            "suivi du dossier, demandes de support et remise du PC. Données fictives."
        ),
        "developerName": "POC",
        "developerWebsiteUrl": args.website,
        "privacyUrl": args.website,
        "termsOfUseUrl": args.website,
        "colorIconBase64": _icon("color.png"),
        "outlineIconBase64": _icon("outline.png"),
        "performBotRegistration": False,
    }
    url = f"{args.endpoint.rstrip('/')}/agents/{args.agent}/microsoft365/publish?api-version=v1"
    if args.dry_run:
        print(url)
        print(json.dumps({**body, "colorIconBase64": "…", "outlineIconBase64": "…"}, indent=2, ensure_ascii=False))
        return 0

    token = DefaultAzureCredential().get_token("https://ai.azure.com/.default").token
    resp = httpx.post(url, json=body, headers={"Authorization": f"Bearer {token}"}, timeout=120)
    print(resp.status_code)
    print(json.dumps(resp.json(), indent=2, ensure_ascii=False) if resp.content else "")
    return 0 if resp.is_success else 1


if __name__ == "__main__":
    sys.exit(main())

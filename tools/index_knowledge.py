"""Crée ou met à jour l'index Azure AI Search (Foundry IQ) de la connaissance validée.

Les fichiers `knowledge/*.md` représentent le contenu de la future page SharePoint
« Support IT » ; en cible, un indexeur SharePoint alimente le même schéma.

Usage :
    python tools/index_knowledge.py --endpoint https://<service>.search.windows.net [--index onboarding-knowledge]
Authentification : DefaultAzureCredential (rôles Search Service Contributor + Search Index Data Contributor).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import httpx
from azure.identity import DefaultAzureCredential

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent.knowledge import SEARCH_API_VERSION, SEARCH_SCOPE, MarkdownKnowledgeBase, passage_id  # noqa: E402

SCHEMA_FIELDS = [
    {"name": "id", "type": "Edm.String", "key": True, "filterable": True},
    {"name": "source", "type": "Edm.String", "filterable": True, "facetable": True},
    {"name": "title", "type": "Edm.String", "searchable": True, "analyzer": "fr.microsoft"},
    {"name": "section", "type": "Edm.String", "searchable": True, "analyzer": "fr.microsoft"},
    {"name": "text", "type": "Edm.String", "searchable": True, "analyzer": "fr.microsoft"},
    {"name": "url", "type": "Edm.String", "retrievable": True},
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", default=os.environ.get("AZURE_SEARCH_ENDPOINT"))
    parser.add_argument("--index", default=os.environ.get("AZURE_SEARCH_INDEX", "onboarding-knowledge"))
    parser.add_argument("--query", default="VPN ne se connecte pas", help="requête de contrôle après indexation")
    args = parser.parse_args()
    if not args.endpoint:
        parser.error("--endpoint ou AZURE_SEARCH_ENDPOINT requis")

    endpoint = args.endpoint.rstrip("/")
    token = DefaultAzureCredential().get_token(SEARCH_SCOPE).token
    headers = {"Authorization": f"Bearer {token}"}
    params = {"api-version": SEARCH_API_VERSION}
    client = httpx.Client(timeout=30, headers=headers, params=params)

    schema = {
        "name": args.index,
        "fields": SCHEMA_FIELDS,
        "scoringProfiles": [
            {"name": "titres", "text": {"weights": {"section": 3, "title": 2, "text": 1}}}
        ],
        "defaultScoringProfile": "titres",
    }
    response = client.put(f"{endpoint}/indexes/{args.index}", json=schema)
    response.raise_for_status()
    print(f"index {args.index} : {'créé' if response.status_code == 201 else 'à jour'}")

    passages = MarkdownKnowledgeBase(ROOT / "knowledge").passages
    docs = [
        {
            "@search.action": "mergeOrUpload",
            "id": passage_id(p),
            "source": p.source,
            "title": p.title,
            "section": p.section,
            "text": p.text,
            "url": p.url,
        }
        for p in passages
    ]
    response = client.post(f"{endpoint}/indexes/{args.index}/docs/index", json={"value": docs})
    response.raise_for_status()
    failed = [r for r in response.json().get("value", []) if not r.get("status")]
    print(f"{len(docs) - len(failed)}/{len(docs)} passages indexés")
    if failed:
        print(failed)
        return 1

    import time

    for _ in range(10):
        response = client.post(
            f"{endpoint}/indexes/{args.index}/docs/search",
            json={"search": args.query, "top": 3, "select": "source,section,url"},
        )
        response.raise_for_status()
        hits = response.json().get("value", [])
        if hits:
            for hit in hits:
                print(f"  {hit['@search.score']:.2f}  {hit['section']} ({hit['source']}) {hit.get('url') or ''}")
            return 0
        time.sleep(2)
    print("aucun résultat pour la requête de contrôle")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

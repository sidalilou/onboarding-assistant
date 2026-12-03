"""Build the anonymized ticketing spec and the collaborator-only agent tool spec.

The original client contract is never stored in this repository. Pass its path explicitly:

    python tools/build_specs.py <path-to-original-openapi.json>
"""

from __future__ import annotations

import copy
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPECS = ROOT / "specs"

# Operations the employee-facing agent is allowed to call (operationId -> (method, path)).
COLLABORATOR_OPERATIONS = {
    "session": ("get", "/api/me"),
    "categories": ("get", "/api/categories"),
    "tickets": ("get", "/api/tickets"),
    "createRequest": ("post", "/api/tickets"),
    "ticket": ("get", "/api/tickets/{id}"),
    "comment": ("post", "/api/tickets/{id}/comments"),
    "respondHandover": ("post", "/api/tickets/{id}/handover/response"),
}
RESPOND_PATH = "/api/tickets/{id}/handover/response"

# Query parameters / body fields that would let a caller reach support-only views.
SUPPORT_ONLY_PARAMETERS = {"support"}
SUPPORT_ONLY_FIELDS = {"AddComment": {"internal"}, "RespondHandover": {"onBehalf"}}


def extend(spec: dict) -> dict:
    """Extension proposée du contrat (absente de l'original) : réponse au créneau de remise proposé."""
    spec = copy.deepcopy(spec)
    propose = spec["paths"]["/api/tickets/{id}/handover"]["post"]
    propose["x-required-application-role"] = "hr, technician or administrator (proposed extension: hr)"
    respond = copy.deepcopy(propose)
    respond.update(
        operationId="respondHandover",
        summary="Answer the proposed PC handover slot",
        description=(
            "Proposed extension. expectedVersion is onboarding.version. The arriving person (beneficiary) "
            "accepts the proposed slot or asks for another one; HR may answer on their behalf (onBehalf=true, "
            "oral agreement) and the answer is traced as a public comment. Only a proposed slot can be answered. "
            "Accepting is the only way the handover becomes accepted; no calendar reservation is made."
        ),
    )
    respond["x-required-application-role"] = "beneficiary, or hr with onBehalf"
    respond["requestBody"]["content"]["application/json"]["schema"] = {"$ref": "#/components/schemas/RespondHandover"}
    spec["paths"][RESPOND_PATH] = {"post": respond}
    spec["components"]["schemas"]["RespondHandover"] = {
        "type": ["object", "null"],
        "properties": {
            "expectedVersion": copy.deepcopy(spec["components"]["schemas"]["ProposeHandover"]["properties"]["expectedVersion"]),
            "accept": {"type": "boolean"},
            "note": {"type": ["string", "null"], "maxLength": 300},
            "onBehalf": {"type": "boolean", "default": False},
        },
        "required": ["expectedVersion", "accept"],
    }
    onboarding = spec["components"]["schemas"]["TicketDetail"]["properties"]["onboarding"]
    props = onboarding["properties"]
    props["handoverStatus"] = {"type": "string", "enum": ["none", "proposed", "accepted", "declined"]}
    props["handoverAnsweredBy"] = {"type": ["string", "null"], "enum": ["newcomer", "hr", None]}
    return spec


def anonymize(spec: dict) -> dict:
    text = json.dumps(spec, ensure_ascii=False)
    text = re.sub(r"\b[a-z]{4}-csrf\b", "poc-csrf", text)
    spec = json.loads(text)
    spec["info"]["title"] = "POC ticketing pilot API"
    spec["servers"] = [
        {
            "url": "http://127.0.0.1:8080",
            "description": "Loopback on the on-prem pilot host only; not reachable from Azure yet.",
        }
    ]
    return spec


def collaborator_only(spec: dict) -> dict:
    agent = copy.deepcopy(spec)
    agent["info"]["title"] = "POC ticketing - collaborator tools for the assistant"
    agent["info"]["description"] = (
        "Subset of the pilot ticketing API exposed to the employee-facing assistant. "
        "Technician operations, support views and internal comments are deliberately absent. "
        "Identity is always derived server-side; the assistant never sends a user id."
    )
    allowed = {(m, p) for m, p in COLLABORATOR_OPERATIONS.values()}
    paths: dict = {}
    for path, item in spec["paths"].items():
        kept = {}
        for method, op in item.items():
            if (method, path) not in allowed:
                continue
            op = copy.deepcopy(op)
            op["parameters"] = [
                p for p in op.get("parameters", []) if p.get("name") not in SUPPORT_ONLY_PARAMETERS
            ]
            if not op["parameters"]:
                op.pop("parameters")
            kept[method] = op
        if kept:
            paths[path] = kept
    agent["paths"] = paths
    for schema, fields in SUPPORT_ONLY_FIELDS.items():
        props = agent["components"]["schemas"][schema]["properties"]
        for field in fields:
            props.pop(field, None)
    for unused in ("CreateOnboarding", "UpdateTicket", "UpdateTask", "ProposeHandover", "Person"):
        agent["components"]["schemas"].pop(unused, None)
    return agent


def main(source: str) -> None:
    spec = json.loads(Path(source).read_text(encoding="utf-8"))
    anon = extend(anonymize(spec))
    SPECS.mkdir(exist_ok=True)
    (SPECS / "ticketing-api.anonymized.openapi.json").write_text(
        json.dumps(anon, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (SPECS / "agent-tools.openapi.json").write_text(
        json.dumps(collaborator_only(anon), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print("specs written to", SPECS)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])

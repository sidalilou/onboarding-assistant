"""Console locale : discuter avec l'agent contre le bouchon, sans Teams ni Azure.

    python -m agent.cli --user collaborateur

Commandes : `/confirm` (confirme le dernier brouillon), `/cancel`, `/quit`.
"""

from __future__ import annotations

import argparse
import asyncio

from .app import build_assistant
from .assistant import CollectingSink
from .cards import card_text
from .identity import UserIdentity

DEV_OBJECT_IDS = {
    "collaborateur": "11111111-1111-4111-8111-111111111111",
    "autre-collaborateur": "33333333-3333-4333-8333-333333333333",
}


async def repl(user: str) -> None:
    assistant = build_assistant()
    identity = UserIdentity(DEV_OBJECT_IDS[user], user)
    last_draft: dict[str, str] | None = None
    print("Assistant d'accueil (local). /confirm, /cancel, /quit")
    while True:
        try:
            text = input("> ").strip()
        except EOFError:
            return
        if text == "/quit":
            return
        sink = CollectingSink()
        if text in ("/confirm", "/cancel"):
            if not last_draft:
                print("Aucun brouillon en attente.")
                continue
            verb = "confirm" if text == "/confirm" else "cancel"
            reply = await assistant.on_card_action(
                identity, {"action": f"{verb}_{last_draft['kind']}", "draftId": last_draft["draftId"]}, sink
            )
            last_draft = None
        else:
            reply = await assistant.on_message(identity, text, sink)
            for card in reply.cards:
                found = _find_draft(card)
                if found:
                    last_draft = found
        print(reply.text)
        for card in reply.cards:
            print("  [carte]", card_text(card)[:400])


def _find_draft(card: dict) -> dict[str, str] | None:
    stack = [card]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            data = node.get("data")
            if isinstance(data, dict) and data.get("action") in ("confirm_ticket", "confirm_comment") and data.get("draftId"):
                return {"kind": data["action"].split("_", 1)[1], "draftId": data["draftId"]}
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", choices=sorted(DEV_OBJECT_IDS), default="collaborateur")
    asyncio.run(repl(parser.parse_args().user))


if __name__ == "__main__":
    main()

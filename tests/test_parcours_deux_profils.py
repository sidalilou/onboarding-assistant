"""Répétition hors ligne des six temps du cahier des charges, sur un même dossier neuf."""

from __future__ import annotations

import uuid
from dataclasses import replace

import httpx
from testkit import BASE_URL, OTHER, action_data, all_text, make_harness, run

from agent.assistant import CollectingSink
from mock_api.store import SUPPORT_ID


async def jouer_parcours():
    h = make_harness()
    arrivante = replace(OTHER, name="Camille (pilote fictif)")
    for oid, name in [(arrivante.object_id, arrivante.name), (SUPPORT_ID, "Alex (support fictif)")]:
        h.store.users[oid] = replace(h.store.users[oid], name=name)
    scenes = []

    def scene(title, it, arrivant, preuve):
        scenes.append(dict(title=title, it=it, arrivant=arrivant, preuve=preuve))

    async with httpx.AsyncClient(transport=h.transport, base_url=BASE_URL, headers={"X-Dev-User": "support"}) as it:
        async def lire(url, **query):
            return (await it.get(url, params=query)).raise_for_status().json()

        async def ecrire(method, url, **kwargs):
            return (await it.request(method, url, **kwargs)).raise_for_status()

        me = await lire("/api/me")
        assert me["canDeclareArrival"] and me["id"] != arrivante.object_id
        it.headers["X-CSRF-TOKEN"] = me["csrfToken"]
        assert any(p["id"] == arrivante.object_id for p in await lire("/api/people"))
        payload = dict(name=arrivante.name, arrivingUserId=arrivante.object_id, arrivalDate="2026-12-01", location="Site pilote")
        saved = await ecrire("POST", "/api/onboarding", json=payload, headers={"Idempotency-Key": str(uuid.uuid4())})
        assert saved.status_code == 201
        dossier = saved.json()
        url = f"/api/tickets/{dossier['id']}"
        ref = dossier["reference"]
        detail = await lire(url, support="true")
        assert len(detail["tasks"]) == 5 and detail["ticket"]["done"] == 0
        scene("Préparer l’arrivée", f"Alex déclare l’arrivée pour le 1er décembre. Dossier {ref} : " +
              ", ".join(t['label'] for t in detail['tasks']) + ".", "Aucune action demandée à Camille pour créer son dossier.",
              "POST /api/onboarding : un dossier neuf et cinq étapes manuelles. Aucun compte ni équipement réel n’est modifié.")

        conv = {"conversation": {"id": "local-personal"}, "channelId": "msteams"}
        sink = CollectingSink()
        welcome = await h.assistant.on_installation(arrivante, conv, sink)
        assert welcome and ref in all_text(welcome)
        assert await h.assistant.on_installation(arrivante, conv, sink) is None and len(sink.replies) == 1
        scene("Accueillir une seule fois", f"Le dossier {ref} existe avant l’accueil.", welcome.text,
              "Événement d’installation Teams simulé deux fois : un seul accueil. Le déclenchement automatique par la déclaration reste à raccorder.")

        progress = await h.assistant.tools_for(arrivante).get_my_onboarding_progress()
        await h.assistant.remember_briefing_baseline(arrivante, progress)
        task = next(t for t in detail["tasks"] if t["key"] == "account")
        await ecrire("PATCH", f"{url}/tasks/{task['id']}", json={"done": True, "expectedVersion": task["version"]})
        notifications = []

        async def notifier(reference, reply):
            assert reference == conv
            notifications.append(reply.text)

        assert (await h.assistant.run_sweep(notifier))["notified"] == 1
        assert (await h.assistant.run_sweep(notifier))["notified"] == 0 and len(notifications) == 1
        assert ref in notifications[0] and "1/5" in notifications[0]
        guide, _ = await h.say("Quels sont les horaires de l’accueil ?", arrivante)
        assert "infos-pratiques.docx" in guide.text
        scene("Guider au bon moment", "Alex coche l’étape « Création du compte » dans le dossier. Il atteste le travail ; l’assistant ne crée aucun compte.",
              notifications[0] + "\n\n« Quels sont les horaires de l’accueil ? »\n" + guide.text,
              "Balayage de la routine exécuté localement : une notification puis aucune sans changement. Les consignes viennent d’un document cité.")

        avant = len(h.store.request_log)
        demande = "Je veux signaler un écran qui ne s’allume pas"
        draft, _ = await h.say(demande, arrivante)
        confirmer = action_data(draft.cards, "confirm_ticket")
        assert "Matériel" in all_text(draft) and not any(r["method"] == "POST" for r in h.store.request_log[avant:])
        scene("Qualifier avant de créer", "Alex n’a encore aucun nouveau ticket à prendre en charge.", demande + "\n\n" + draft.text,
              "La carte présente catégorie, titre et description. Aucun POST de création n’a eu lieu ; aucune référence n’est annoncée.")

        created, _ = await h.click(confirmer, arrivante)
        tickets = [t for t in await lire("/api/tickets", support="true") if t["requesterId"] == arrivante.object_id and t["reference"] in created.text]
        assert len(tickets) == 1
        ticket = tickets[0]
        ticket_url = f"/api/tickets/{ticket['id']}"
        await ecrire("PATCH", ticket_url, json={"takeOwnership": True, "expectedVersion": ticket["version"]})
        public, internal = "Je viens vérifier votre écran après l’accueil.", "Contrôle interne : tester le câble de rechange."
        for text, prive in [(internal, True), (public, False)]:
            await ecrire("POST", ticket_url + "/comments", params={"support": "true"}, json={"body": text, "internal": prive})
        suivi, _ = await h.say(f"Où en est ma demande {ticket['reference']} ?", arrivante)
        support = await lire(ticket_url, support="true")
        assert support["ticket"]["assigneeId"] == me["id"] and internal in [c["body"] for c in support["comments"]]
        assert public in all_text(suivi) and internal not in all_text(suivi)
        scene("Donner un visage au suivi", f"{ticket['reference']} · Responsable : {support['ticket']['assignee']}.\nNote interne : {internal}\nRéponse publique : {public}",
              created.text + "\n\n" + suivi.text, "Après confirmation seulement, la référence est renvoyée. Même ticket, deux vues : la note interne reste côté IT.")

        arrival = (await lire(url, support="true"))["onboarding"]
        await ecrire("POST", url + "/handover", json={"expectedVersion": arrival["version"], "startAt": "2026-12-01T10:30:00+01:00", "endAt": "2026-12-01T11:00:00+01:00"})
        slot, _ = await h.say("Où en est mon dossier d’arrivée ?", arrivante)
        assert ref in slot.text and "proposé" in slot.text and "non réservé" in slot.text
        assert (await lire(url, support="true"))["ticket"]["done"] == 1
        scene("Préparer la remise du PC", f"Alex propose 10 h 30 – 11 h sur le dossier d’arrivée {ref}, et non sur le ticket écran.", slot.text,
              "Le créneau est proposé. L’étape « Remise du PC » n’est pas cochée ; ni l’agenda du support ni celui de Camille n’a été réservé.")
    return scenes


def test_parcours_deux_profils():
    for n, s in enumerate(run(jouer_parcours()), 1):
        print(f"\n{n}. {s['title']}\n  IT : {s['it']}\n  Arrivée : {s['arrivant']}\n  Vérification : {s['preuve']}")

# ADR-006 : Le microservice MCP, passerelle unique vers l'ITSM (phase POC)

- **Statut** : accepté (POC). Remplace, pour la phase POC, l'option APIM d'ADR-003 ; ADR-003 et ADR-004 restent
  l'alternative si une passerelle API d'entreprise est imposée.
- **Contexte lié** : ADR-002 (identité), ADR-003 (APIM), ADR-004 (authentification passerelle → API), ADR-005.

## Contexte

Deux canaux accèdent au ticketing : l'agent hébergé (Teams) et l'agent déclaratif Microsoft 365 Copilot. Avant
cette décision, le bouchon de ticketing était embarqué dans l'agent (`EMBEDDED_MOCK_API=1`, état dans le stockage
Foundry) et le serveur MCP relayait les appels Copilot vers l'agent (`copilot_bridge`). L'outil ITSM cible
(authentification encore inconnue : compte de service ou OAuth Entra) n'est joignable que par le hub, vers le site.
Ajouter APIM pour le POC coûte un service supplémentaire sans contrôle que le microservice ne puisse porter.

## Décision

```text
Teams → agent hébergé Foundry ─(MCP, appel par le code)─────┐
Copilot (agent déclaratif) ─(MCP, OAuth délégué)─────────────┴→ microservice MCP (ACA) → ITSM (HTTPS via hub → site)
```

- Le microservice MCP (Azure Container Apps) détient seul l'accès à l'ITSM : adaptateur `ItsmAdapter`
  (`mcp-server/onboarding_mcp/itsm.py`), bouchon fictif aujourd'hui, adaptateur de l'outil cible ensuite. La
    crédential de l'outil cible sera lue par son identité managée (Key Vault) ; l'agent n'en voit aucune.
- **Agent → MCP** : jeton Entra de l'**identité d'agent** pour l'API du serveur MCP (`appid`/`azp` et `oid`
  vérifiés contre `AGENT_APP_IDS` / `AGENT_OBJECT_IDS`) **et** en-tête `X-Onboarding-User` posé par le code
  de l'agent, jamais par le modèle : `HMAC-SHA256` sur OID, horodatage (±2 min), nonce à usage unique, méthode,
  chemin et empreinte du corps JSON-RPC. Clé dérivée de la clé du pont (séparation de domaine).
  Pas de toolbox Foundry pour ce flux : un agent publié dans Teams ne transmet pas l'identité de l'utilisateur
  aux outils MCP d'une toolbox.
- **Copilot → MCP** : inchangé, jeton OAuth délégué (`Tickets.Self`), l'OID vient du jeton.
- Chaque appelant ne voit que ses outils : `itsm_*` pour l'agent (une opération nommée par route du contrat,
  pas de route générique), tableau et actions confirmées pour Copilot.
- Le rôle vient du ticketing (alias du pilote), pas de l'agent : opérations collaborateur pour tous, RH
  (`people`, déclaration d'arrivée) et technicien (file complète, étapes, remise, notes internes) selon le rôle.
  Un compte inconnu n'a aucun droit. Hors support, le microservice retire notes internes, événements internes et
  synthèse support, même si l'ITSM les renvoyait. Chaque appel est journalisé (opération, rôle, statut).
- État du bouchon **persistant** (pas en mémoire : la Container App peut redémarrer) : Azure Blob Storage par
  identité managée, ETag pour la concurrence, clé partagée désactivée. Environnement public : la stratégie de
  l'abonnement coupe l'accès public des comptes de stockage ; le compte est rattaché à un **périmètre de
  sécurité réseau** (NSP, accès des identités managées de l'abonnement). Mode isolé : endpoint privé.
- `copilot_bridge` ne sert plus qu'aux **notifications Teams** des actions faites depuis Copilot (`notify`) et
  au relais Work IQ direct (`workiq_token`).
- Repli : `ITSM_MODE=embedded` (`EMBEDDED_MOCK_API=1`) conserve l'ancien chemin tant que le nouveau n'est pas
  validé partout.

## Alternatives

| Alternative | Raison |
| --- | --- |
| APIM devant l'API (ADR-003/004) | Service et coût supplémentaires pour le POC ; reste l'option si le client impose sa passerelle |
| Outil MCP via une toolbox Foundry | L'identité de l'utilisateur Teams n'est pas transmise aux outils MCP d'une toolbox |
| `MCPStreamableHTTPTool` de Microsoft Agent Framework | Exige `mcp>=2.2`, incompatible avec le SDK du serveur MCP dans le même environnement ; l'appel est fait par le code, pas par le modèle. Client JSON-RPC minimal (`src/agent/itsm_mcp.py`) |
| État en mémoire du microservice | Perdu au redémarrage de la Container App |

## Conséquences

- Les espaces Teams (RH, technicien, nouvel arrivant) gardent leur code : un transport httpx
  (`McpItsmTransport`) traduit chaque route du contrat en outil `itsm_*`.
- Le serveur MCP n'a qu'une réplique (anti-rejeu en mémoire) ; plusieurs répliques demanderaient un cache
  partagé des nonces.
- Adaptateur de l'outil ITSM cible à écrire : correspondance des opérations et des rôles, authentification
  (compte de service ou OAuth Entra), sortie HTTPS par le hub.

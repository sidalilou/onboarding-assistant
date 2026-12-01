# ADR-003 : Passerelle API (APIM) en phase 2, conçue dès maintenant

- **Statut** : alternative. Pour la phase POC, remplacé par ADR-006 (le microservice MCP est la passerelle
  unique vers l'ITSM) ; APIM reste l'option si le client impose sa passerelle API.

## Décision

- **Phase 1** : l'agent appelle un bouchon local fidèle au contrat (`mock-api/`) ; aucun flux vers le site.
- **Phase 2** : APIM devant l'API sur site :
  - validation du jeton Entra de l'agent (`validate-jwt`) ;
  - exposition **uniquement** des opérations collaborateur (`specs/agent-tools.openapi.json`) ;
  - injection de l'identité utilisateur (cf. ADR-002), suppression des paramètres support ;
  - HTTPS de bout en bout, DNS privé, règles du hub, test aller-retour réel ;
  - option : exposition MCP des mêmes opérations.
- Le client est invité à ajouter l'authentification par jeton Entra à son API (défense en profondeur).

## Conséquences

- Le code de l'agent ne dépend que du contrat `agent-tools` : changer d'URL de base suffit pour passer
  du bouchon à APIM.
- Le coût APIM n'est engagé qu'après validation budgétaire du client.

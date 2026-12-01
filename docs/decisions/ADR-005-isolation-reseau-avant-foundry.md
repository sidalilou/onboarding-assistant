# ADR-005 : Décider de l'isolation réseau avant de créer le compte Foundry

- **Statut** : proposé
- **Contexte lié** : ADR-001 (publication Teams), ADR-003 (APIM phase 2), ADR-004

## Contexte

L'injection VNet de l'agent (sous-réseau délégué `Microsoft.App/environments`, /24 réservé à un seul compte)
se configure à la création du compte Foundry et n'est pas modifiable ensuite. Par ailleurs :

- la publication Teams depuis le portail est impossible quand l'accès public est désactivé ;
- `enable_m365_public_endpoint` n'ouvre que la route Activity, filtrée par IP (pas de Private Link) ;
- un registre ACR privé n'est supporté que pour les projets créés après le 25/06/2026 (à confirmer).

## Décision

1. Le choix « isolé / non isolé » est **tranché avant** tout `azd provision` (paramètre `enableNetworkIsolation`).
2. **Phase 1** : non isolé (`enableNetworkIsolation=false`), bouchon d'API, publication portail possible.
3. **Phase 2** (accès à l'API sur site) : **nouveau compte Foundry** créé en mode isolé, publication par
   script/CLI avec `enable_m365_public_endpoint`, trajet réseau validé de bout en bout (DNS, aller-retour,
   règles du hub) avant la démonstration.

## Conséquences

- Pas de migration en place : la phase 2 recrée le compte et redéploie l'agent (images et versions rejouables).
- Les ressources de la phase 1 sont supprimées après bascule pour éviter les doubles coûts.

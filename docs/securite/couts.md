# Estimation des coûts Azure du POC

> Prix catalogue publics en USD, hors taxes, hors remises/contrats du Client. Les montants marqués
> **« à confirmer »** n'ont pas pu être vérifiés précisément sur la page officielle ou dépendent de la région.
> Le **Client décide du budget** ; rien n'est déployé sans validation explicite. Utiliser la
> [calculatrice Azure](https://azure.microsoft.com/pricing/calculator/) avec la région retenue avant décision.

## Ressources minimales (configuration par défaut : `deployApim=false`, `enableNetworkIsolation=false`)

| Ressource | Type de coût | Tarif de référence | Estimation POC / mois | Source |
| --- | --- | --- | --- | --- |
| Compte + projet Foundry | Aucun coût fixe | Facturation à l'usage des services consommés | 0 $ | [Foundry pricing](https://azure.microsoft.com/pricing/details/ai-foundry/) |
| Hosted agent (calcul) | À l'usage (temps actif du conteneur) | **0,0994 $ / vCPU-heure** et **0,0118 $ / Gio-heure** | ex. 1 vCPU + 2 Gio, 8 h/j × 22 j ≈ 176 h → ≈ 17,5 $ + 4,2 $ ≈ **22 $** ; 24/7 ≈ **90 $** | [Foundry Agent Service pricing](https://azure.microsoft.com/pricing/details/foundry-agent-service/) |
| Modèle `gpt-4.1-mini` GlobalStandard | À l'usage (jetons) | ≈ 0,40 $ / M jetons entrée, 1,60 $ / M sortie (**à confirmer**) | 100 conversations/j × 10 k jetons ≈ 30 M jetons/mois → **≈ 15–25 $** (**à confirmer**) | [Azure OpenAI pricing](https://azure.microsoft.com/pricing/details/cognitive-services/openai-service/) |
| Azure Container Registry Basic | Fixe | ≈ 0,167 $/jour (**à confirmer**) | **≈ 5 $** | [Container Registry pricing](https://azure.microsoft.com/pricing/details/container-registry/) |
| Log Analytics + Application Insights | À l'usage (ingestion) | ≈ 2,30–2,76 $ / Go après 5 Go gratuits/mois (**à confirmer**) ; plafond 1 Go/j configuré | **0–10 $** | [Azure Monitor pricing](https://azure.microsoft.com/pricing/details/monitor/) |
| Azure AI Search (niveau Free, base « Support IT ») | Gratuit (50 Mo, 3 index, sans SLA) | 0 $ ; Basic ≈ 75 $ / mois si indexeur SharePoint ou volume supérieur (**à confirmer**) | **0 $** | [AI Search pricing](https://azure.microsoft.com/pricing/details/search/) |
| Identités managées, RBAC | Gratuit | — | 0 $ | — |
| **Total phase 1** | | | **≈ 40–60 $ / mois** (usage modéré, à confirmer) | |

## Options

| Option | Type | Tarif de référence | Estimation / mois | Source |
| --- | --- | --- | --- | --- |
| Key Vault Standard | À l'usage | ≈ 0,03 $ / 10 000 opérations (**à confirmer**) | < 1 $ | [Key Vault pricing](https://azure.microsoft.com/pricing/details/key-vault/) |
| APIM Developer (pas de SLA, non production) | Fixe | ≈ 48 $ / unité / mois (**à confirmer**) | **≈ 48 $** | [API Management pricing](https://azure.microsoft.com/pricing/details/api-management/) |
| APIM Basic v2 | Fixe | ≈ 150 $ / mois (**à confirmer**) | ≈ 150 $ | idem |
| APIM Standard v2 (intégration VNet sortante) | Fixe | ≈ 700 $ / mois (**à confirmer**) | ≈ 700 $ | idem |
| APIM Premium v2 (injection VNet) | Fixe | ≈ 2 801 $ / mois (**à confirmer**) | ≈ 2 800 $ | idem |
| APIM Consumption | À l'usage | 1 M appels gratuits, puis ≈ 0,042 $ / 10 000 (**à confirmer**) ; pas d'intégration VNet | ≈ 0 $ | idem |
| Endpoints privés | Fixe + usage | ≈ 0,01 $ / heure / endpoint + traitement des données (**à confirmer**) | ≈ 7–8 $ / endpoint | [Private Link pricing](https://azure.microsoft.com/pricing/details/private-link/) |
| Zones DNS privées | Fixe | ≈ 0,50 $ / zone / mois (**à confirmer**) | ≈ 1–2 $ | [Azure DNS pricing](https://azure.microsoft.com/pricing/details/dns/) |
| VNet, appairage hub | Usage | Appairage facturé au Go transféré (**à confirmer**) | < 5 $ | [Virtual Network pricing](https://azure.microsoft.com/pricing/details/virtual-network/) |
| Connectivité site (VPN/ExpressRoute, pare-feu hub) | Existant Client | Non imputé au POC | — | — |

## Lecture

- **Coûts fixes** : ACR (≈ 5 $), APIM selon le niveau (de 48 $ à 2 800 $), endpoints privés/DNS si isolation.
- **Coûts à l'usage** : hosted agent (temps actif), jetons du modèle, ingestion des journaux.
- Le niveau APIM est le principal levier : Developer suffit pour le POC phase 2 mais n'a pas de SLA ; le niveau
  de production dépend du besoin d'intégration VNet (Standard v2 / Premium v2) — décision Client.
- Recommandation : poser un **budget Azure** avec alertes (50/80/100 %) sur `rg-poc-onb-<env>` dès le premier
  déploiement.

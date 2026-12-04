---
name: preparation-poste
description: Comment déduire le poste de travail d'une arrivée à partir de son service (matériel, logiciels, groupes, licences) et anticiper les ruptures du stock fictif. À charger pour « que dois-je préparer pour X » ou un contrôle de stock.
---
# Préparation du poste selon le profil (fictif)

- Le service déclaré par les RH détermine le profil : Finance et comptabilité, Support informatique, Exploitation,
  Ressources humaines, ou Profil standard par défaut.
- L'outil `preparation_poste` renvoie la liste exacte (matériel, logiciels, groupes, licences) et l'état du stock.
- Règle d'anticipation : le matériel doit être prêt à J-5. En rupture, la date limite de commande est J-5 moins le
  délai de livraison (jours ouvrés). Une date limite dépassée est un retard à signaler aux RH.
- Présenter la réponse en tableau : élément, quantité, en stock, action (rien / commander avant le …).
- Ne jamais promettre une livraison : le stock et les délais sont indicatifs (données fictives).

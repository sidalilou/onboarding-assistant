# Manifeste Teams

La publication native Foundry ([docs/deploiement.md](../../docs/deploiement.md), étape 5) génère le
manifeste, l'application Teams et l'inscription du bot. Ce dossier ne sert qu'aux cas où l'on charge
soi-même un paquet :

- `manifest.json` : gabarit de référence (conversation personnelle uniquement, textes en français) ;
- `color.png` (192 × 192) et `outline.png` (32 × 32, fond transparent) : icônes utilisées par
  `tools/publish_m365.py` et `tools/package_personal.py`.

Pour un chargement manuel, conserver l'`id` de l'application et le `botId` générés par Foundry, augmenter
`version`, puis zipper `manifest.json`, `color.png` et `outline.png` à la racine de l'archive.

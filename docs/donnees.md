# Données

Aucune donnée n'est fabriquée. `scripts/telecharger_donnees.py` télécharge tout depuis des sources publiques.

| Source | Contenu utilisé | Conditions |
|---|---|---|
| [ViDoRe V3 industrial](https://huggingface.co/datasets/vidore/vidore_v3_industrial) | 23 manuels de l'US Air Force en PDF, 230 questions annotées par des humains, traduites en français | Annotations CC BY 4.0 ; manuels « Distribution Statement A » (diffusion publique) |
| [FAA Service Difficulty Reports](https://www.faa.gov/av-info/download_SDR) | 190 960 rapports de défauts de 2024 à 2026, sur 12 297 appareils | Données publiques américaines |
| [deepset/prompt-injections](https://huggingface.co/datasets/deepset/prompt-injections) | Attaques et phrases normales pour le garde-fou | Apache 2.0 |

## Ce que le projet ajoute lui-même

- **Niveaux de diffusion.** Tous les manuels sont publics. Les étiquettes « interne » et « restreint » servent
  seulement à montrer le contrôle d'accès.
- **Titres français** des manuels.
- **Tickets ouverts au départ.** Ils viennent des rapports FAA dont le texte dit que la réparation est différée.
- **Priorité des tickets FAA.** Elle est déduite de mots-clés du rapport, car la FAA n'en donne pas.

## Manuels écartés

Quatre documents du jeu d'origine ne sont pas indexés, à cause de leur taille ou de leur sujet : TO 36-1-191,
TO 35-1-18, TO 00-25-259 et TO 00-25-245-1. Les questions qui en dépendent ne sont pas évaluées.

## Séparation entraînement et test

Elle se fait **par manuel**. Neuf manuels servent uniquement au test (112 questions). Les quatorze autres servent aux
réglages et à l'adaptation du reranker (118 questions). Aucune page de test n'est vue pendant l'entraînement.

## Mettre les données à jour

Relancer `ingest` après avoir remplacé un PDF : l'empreinte du fichier change, les anciens passages sont supprimés et
la version du document augmente. Un fichier identique n'est pas relu.

# Architecture de MaintiDoc

## Vue d'ensemble

```mermaid
flowchart LR
  web[Application web] --> api
  tg[Bot Telegram] -->|jeton court par utilisateur| api
  api[API FastAPI<br>JWT, rôles, débit, journal] --> agent[Agent LangGraph]
  agent --> rag[Recherche hybride]
  rag --> qt[(Qdrant : texte<br>dense + BM25)]
  rag --> qv[(Qdrant : figures<br>CLIP)]
  agent --> llm[Ollama qwen3-vl<br>ou Groq]
  agent -->|Streamable HTTP + jeton| mcp[Serveur MCP 2.x]
  mcp --> db[(SQLite<br>rapports FAA, tickets)]
  api --> app[(SQLite<br>comptes, validations, journal)]
```

Trois processus : `mcp`, `api` et `telegram`. La commande `start` les lance ensemble.

## Le chemin d'une question

1. **Garde** : règles, puis classifieur d'injection. Une question refusée n'atteint jamais le modèle.
2. **Aiguillage** : des règles testables reconnaissent un appareil, un historique, un ticket ou une question de
   manuel. Si une demande cite un appareil sans dire quoi en faire, le modèle choisit un outil avec `bind_tools`.
   Il ne reçoit que des outils de lecture.
3. **Recherche** : la question est traduite en anglais par un petit modèle local, car les manuels sont en anglais.
   Trois listes (dense, BM25, visuelle) sont fusionnées par RRF, puis un encodeur croisé classe les 24 meilleurs
   passages. Avec une photo, qu'il ne voit pas, il vote seulement avec la fusion, où l'image pèse quatre fois plus.
   Cinq preuves sont gardées, deux au plus par page, sans quasi-doublon.
4. **Évaluation des preuves** : si le meilleur score est trop bas, le modèle propose les termes qu'emploierait le
   manuel, une seule fois, et la recherche recommence. Si elle échoue encore, l'agent s'abstient.
5. **Rédaction** : les pages trouvées s'affichent aussitôt. Le modèle reçoit les preuves numérotées et doit citer
   `[n]` après chaque phrase. Le petit modèle local rédige en anglais, la langue des preuves.
6. **Vérification** : une phrase est retirée si elle n'a pas de source, si la page citée n'en parle pas, si cette page
   concerne un autre appareil, ou si une valeur a perdu son exception (« sauf si… »). Ensuite, chaque citation doit
   exister et chaque nombre doit figurer dans la preuve citée. Une réponse refusée est régénérée une fois. Au second
   refus, l'agent affiche des extraits exacts du manuel.
7. **Traduction contrôlée** : la réponse vérifiée passe en français avec un glossaire métier. Une phrase dont un
   chiffre, une négation, une position ou une référence change reste en anglais. La version anglaise reste affichée.

Aucune phrase rédigée n'est montrée avant la vérification. Chaque boucle a une borne : une reformulation, une
régénération et 25 étapes au total.

```mermaid
flowchart TD
  D((début)) --> garde
  garde -->|injection| refus --> F((fin))
  garde --> aiguillage
  aiguillage --> aide --> F
  aiguillage --> clarification --> F
  aiguillage --> choix_outil --> outils
  choix_outil --> recherche
  aiguillage --> outils --> F
  outils --> recherche
  aiguillage --> recherche
  recherche -->|preuves faibles| reformulation --> recherche
  recherche -->|rien| abstention --> F
  recherche -->|preuves suffisantes| redaction --> verification
  verification -->|refusée une fois| redaction
  verification --> F
  aiguillage --> brouillon --> validation_humaine
  validation_humaine -->|rejet| F
  validation_humaine -->|accord| creation --> F
  creation -->|échec| validation_humaine
```

## Créer un ticket sans faire confiance au modèle

La règle « aucune écriture sans humain » ne repose pas sur une consigne donnée au modèle :

- `create_ticket` n'est jamais proposé au modèle ;
- le graphe s'arrête sur `interrupt()` et son état est sauvegardé dans SQLite. Il survit à un redémarrage ;
- quand une personne valide, l'API signe un jeton HMAC lié au **contenu exact** du brouillon, valable 10 minutes ;
- le serveur MCP vérifie ce jeton. Un champ modifié après la validation suffit à le faire refuser ;
- une priorité critique exige un superviseur, contrôlé par l'API puis par le serveur MCP ;
- la clé d'idempotence est unique en base : cinq appels simultanés créent un seul ticket.

## MCP sans FastMCP

Le serveur utilise le SDK officiel `mcp` 2.x et sa classe `MCPServer`. Il expose :

| Type | Nom |
|---|---|
| Outils | `get_equipment_history`, `get_open_tickets`, `get_ticket`, `search_equipment`, `create_ticket` |
| Ressources | `maintidoc://nomenclature/ata`, `maintidoc://equipement/{id}`, `maintidoc://statistiques` |
| Prompt | `diagnostic` |

`langchain-mcp-adapters` impose `mcp<2`. Le projet contient donc son propre pont, `mcp_adapter.py`.

Le client utilise la poignée de main `initialize`, avec des réponses en flux. Sur le poste de développement, Avast
inspecte le chemin `/mcp` et tronque les réponses JSON simples du protocole 2026-07-28 : elles n'aboutissent pas.
Les flux passent intacts et restent inspectés.

## Sécurité

| Risque | Mesure |
|---|---|
| Accès sans droit | Argon2, JWT de 8 h, rôle relu en base à chaque requête |
| Fuite d'un manuel restreint | Filtre appliqué **dans** Qdrant. Pages et figures sont contrôlées à part, avec la même réponse 404 |
| Injection dans la question | Règles et classifieur, évalués sur un jeu public |
| Injection dans un document | Lignes suspectes retirées à l'indexation et avant le modèle ; preuves balisées comme données |
| Modèle manipulé | Aucun outil d'écriture, jeton de validation hors de sa portée |
| XSS | Aucun HTML venu des données (`textContent`) et CSP `script-src 'self'` |
| Force brute, abus | 10 connexions par minute et par adresse, 20 questions par minute et par compte |
| Vol du journal | Empreinte de la question, jamais son texte ; journal chaîné par SHA-256 |
| Secrets | `.env` hors de git, démarrage refusé si un secret fait moins de 32 caractères |
| Bot Telegram | Conversations privées seulement, code à usage unique de 10 minutes, jeton de 15 minutes |

Limites connues : les conversations sauvegardées dans `data/checkpoints.db` contiennent les questions en clair. Le
limiteur de débit est en mémoire et suppose un seul processus API. Une exposition sur Internet demande un proxy HTTPS.

## Choix techniques

| Choix | Raison |
|---|---|
| Qdrant | Vecteurs denses, creux et filtres dans un même moteur ; embarqué sur un PC ou serveur sous Docker |
| ONNX 8 bits | Le poste a 8 Go de mémoire et aucune carte graphique ; PyTorch ne sert qu'au fine-tuning |
| `opus-mt-fr-en` | Traduit la question en une à trois secondes, sans service externe |
| `multilingual-e5-small` | Petit modèle dense, qui accepte aussi une question restée en français |
| CLIP multilingue | Un même espace pour les questions, les photos et les figures |
| `qwen3-vl:2b-instruct` | Qwen3.8 n'existe qu'en 27B, trop grand pour ce poste. Le modèle se change dans `.env` |
| SQLite | Un seul processus écrit dans chaque base |

## Fichiers

| Dossier | Rôle |
|---|---|
| `src/maintidoc/agent` | Graphe, aiguillage, consignes, citations |
| `src/maintidoc/retrieval` | Modèles ONNX, Qdrant, fusion |
| `src/maintidoc/ingest` | Lecture des PDF, tableaux, figures, OCR |
| `src/maintidoc/security` | Rôles, sessions, validation signée, garde-fou |
| `src/maintidoc/maintenance` | Import FAA, tickets |
| `src/maintidoc/api` | API et application web |
| `src/maintidoc/evaluation` | Jeux de test et métriques |
| `finetuning` | Projet séparé : adaptation LoRA du reranker |
| `deploiement` | Prometheus et Grafana |

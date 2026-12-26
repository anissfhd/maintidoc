# Installation et utilisation

Pour installer rapidement avec les données déjà préparées, suivez [REPRISE.md](../REPRISE.md). Cette page décrit la
reconstruction complète depuis les sources publiques.

## Sur un PC, sans Docker

Il faut [uv](https://docs.astral.sh/uv/) et [Ollama](https://ollama.com/). Prévoir 8 Go de mémoire et environ 5 Go de disque.

```powershell
uv sync
ollama pull qwen3-vl:2b-instruct
uv run python -m maintidoc init          # secrets dans .env, comptes dans data/comptes_demo.txt
uv run python -m maintidoc models        # modèles ONNX
uv run python scripts/telecharger_donnees.py
uv run python -m maintidoc.security.train_guard   # classifieur d'injection ; sans lui, seules les règles protègent
uv run python -m maintidoc history       # rapports FAA
uv run python -m maintidoc ingest        # manuels ; long, peut être interrompu puis relancé
uv run python -m maintidoc start         # http://127.0.0.1:8000
```

Utilisez toujours `python -m maintidoc`. Sur le poste de développement, le lanceur `maintidoc.exe` a coïncidé avec
deux arrêts brutaux de Windows.

Le moteur Qdrant embarqué n'accepte qu'un programme à la fois : arrêtez l'application avant `ingest` ou `eval`.

### Changer de modèle de langage

Dans `.env` :

| `MAINTIDOC_LLM_PROVIDER` | Effet |
|---|---|
| `ollama` | Modèle local. Rien ne sort du PC, mais une réponse prend une à deux minutes sans carte graphique |
| `groq` | Modèle distant, rapide. Remplir `MAINTIDOC_GROQ_API_KEY`. Questions et extraits partent chez Groq |
| `extractif` | Aucun modèle. L'agent affiche les phrases exactes des manuels |

## Relier Telegram

1. Dans Telegram, ouvrez **@BotFather**, envoyez `/newbot` et suivez ses questions.
2. Copiez le jeton dans `.env`, à la ligne `MAINTIDOC_TELEGRAM_BOT_TOKEN=`. Ne le partagez pas.
3. Relancez `uv run python -m maintidoc start`. Le bot démarre avec l'application.
4. Dans l'application web, ouvrez **Compte** puis **Obtenir un code**.
5. Dans une conversation privée avec le bot, envoyez `/lier` suivi du code.

Le bot a exactement les droits du compte lié. Il accepte les questions, les photos, `/historique`, `/tickets`,
`/nouveau` et `/delier`. Les tickets se valident avec les boutons **Valider** et **Rejeter**.

## Avec Docker

```powershell
docker compose up -d --build api                               # sans l'Ollama en conteneur
docker compose run --rm api python scripts/copier_index.py     # une seule fois
docker compose --profile telegram --profile suivi up -d        # facultatif
```

Le dossier `data` doit déjà contenir les données et les modèles. Qdrant est alors un serveur
séparé : `copier_index.py` y copie l'index déjà calculé en quelques secondes. Sans index, lancez
`docker compose run --rm indexation`, qui relit tous les manuels. Dans Docker Desktop, donnez au moins 8 Go de mémoire si Ollama tourne aussi dans Docker.
Pour garder l'Ollama du PC, ajoutez `MAINTIDOC_DOCKER_OLLAMA_URL=http://host.docker.internal:11434` dans `.env`.
Pour utiliser celui de Docker, lancez `docker compose up -d --build` : il télécharge le modèle au premier démarrage.

| Service | Adresse |
|---|---|
| Application | http://127.0.0.1:8000 |
| MLflow | http://127.0.0.1:5000/#/experiments/3/runs (essais de recherche) |
| Prometheus | http://127.0.0.1:9090 |
| Grafana | http://127.0.0.1:3000 (compte `admin`, mot de passe `GRAFANA_PASSWORD` de `.env`) |

## Comptes et rôles

| Rôle | Manuels visibles | Tickets | Administration |
|---|---|---|---|
| lecteur | publics | consulte | non |
| technicien | publics et internes | prépare et valide, sauf critiques | non |
| superviseur | tous | valide aussi les critiques | journal d'activité |
| admin | tous | valide aussi les critiques | journal, manuels et comptes |

Créer un compte ou changer un mot de passe : `uv run python -m maintidoc user prenom --role technicien`.

## Évaluer et adapter

```powershell
uv run python -m maintidoc eval recherche
uv run python -m maintidoc eval injection
uv run python -m maintidoc eval soutien
uv run python -m maintidoc eval reponses --limit 12
```

Pour adapter le reranker, dans un projet séparé :

```powershell
uv run python scripts/preparer_paires.py
cd finetuning; uv run python entrainer.py
```

Pour suivre les essais dans MLflow, installez `uv sync --group mlops` et remplissez `MAINTIDOC_MLFLOW_URI`.
`uv run python scripts/suivi_mlflow.py` y envoie les évaluations déjà faites.

## Tests

```powershell
uv run python -m pytest
uv run ruff check src tests scripts finetuning
```

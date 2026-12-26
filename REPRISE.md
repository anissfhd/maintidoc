# Reprendre MaintiDoc sur un autre PC

État au 26 décembre 2026. Ce fichier suffit pour installer le projet, comprendre où il en est et le terminer.

- [1. Le projet en bref](#1-le-projet-en-bref)
- [2. Installer sur le nouveau PC](#2-installer-sur-le-nouveau-pc)
- [3. Ce qui est fait](#3-ce-qui-est-fait)
- [4. Étapes restantes](#4-étapes-restantes)
- [5. Règles à respecter](#5-règles-à-respecter)
- [6. Problèmes possibles](#6-problèmes-possibles)
- [7. Travailler sur deux PC](#7-travailler-sur-deux-pc)

## 1. Le projet en bref

MaintiDoc est un assistant de maintenance aéronautique. Il répond en français à partir de 23 manuels en anglais, montre
la page utilisée, consulte 190 960 rapports de la FAA et prépare des tickets qu'une personne valide.

Trois consignes viennent de `Important.txt` :

| Consigne | Comment elle est respectée |
|---|---|
| Utiliser des données existantes, ne pas en créer | ViDoRe V3, rapports FAA et deepset/prompt-injections, tous téléchargés |
| Ne pas utiliser FastMCP | SDK MCP officiel 2.x, classe `MCPServer` |
| Connexion avec Telegram | Bot écrit et testé avec un faux serveur ; il manque votre jeton |

| Où | Quoi |
|---|---|
| Ce dépôt | Code, tests, documentation, rapports d'évaluation, photos de la feuille de route |
| Release `donnees-v1` du dépôt | Manuels, index Qdrant, figures, historique FAA, modèles ONNX, résultat du fine-tuning (868 Mo) |
| Nulle part, volontairement | `.env`, mots de passe et comptes : ils sont recréés sur chaque PC |

Les données sont à part, car GitHub refuse les fichiers de plus de 100 Mo dans un dépôt normal. Les prendre dans la
release évite aussi environ 45 minutes d'indexation.

Technologies : Python 3.11, FastAPI, LangGraph, Qdrant, ONNX Runtime, Ollama (`qwen3-vl:2b-instruct`), SQLite, Docker
Compose, MLflow, Prometheus, Grafana.

## 2. Installer sur le nouveau PC

Il faut 8 Go de mémoire et environ 10 Go libres. Tapez les commandes dans PowerShell, une par une.

**1. Installer les outils**, puis fermer et rouvrir PowerShell :

```powershell
winget install --id Git.Git -e
winget install --id GitHub.cli -e
winget install --id astral-sh.uv -e
winget install --id Ollama.Ollama -e
```

**2. Se connecter à GitHub**, avec le compte qui possède ce dépôt privé :

```powershell
gh auth login
```

**3. Récupérer le code :**

```powershell
gh repo clone maintidoc
```

```powershell
cd maintidoc
```

**4. Installer Python et les bibliothèques** (uv télécharge Python 3.11 lui-même) :

```powershell
uv sync
```

**5. Récupérer les données et les modèles :**

```powershell
uv run python scripts/colis.py telecharger
```

```powershell
uv run python scripts/colis.py restaurer
```

Le téléchargement fait 868 Mo et reprend seul après une coupure. La restauration vérifie les empreintes et n'écrase
jamais des données présentes. En cas de blocage, téléchargez les trois fichiers
depuis la page **Releases** du dépôt et placez-les dans un dossier `colis`.

**6. Créer les secrets et les comptes de ce PC :**

```powershell
uv run python -m maintidoc init
```

Les nouveaux mots de passe sont dans `data/comptes_demo.txt`. Ceux de l'ancien PC ne fonctionnent pas ici.

**7. Télécharger le modèle de langage** (1,9 Go) :

```powershell
ollama pull qwen3-vl:2b-instruct
```

**8. Vérifier :**

```powershell
uv run python -m pytest
```

Résultat attendu : `126 passed`.

**9. Lancer :**

```powershell
uv run python -m maintidoc start
```

Ouvrez http://127.0.0.1:8000 et posez les quatre questions d'exemple du [README](README.md). Ctrl+C arrête tout.
Quand tout marche, le dossier `colis` peut être supprimé.

Pour tout reconstruire depuis les sources publiques, sans la release, suivez [docs/installation.md](docs/installation.md).
L'indexation des manuels prend environ 45 minutes.

**Sous Windows, le plus simple :** double-cliquez sur `demarrer.cmd`. Il lance Ollama, le site et le bot, puis ouvre le navigateur.

## 3. Ce qui est fait

| Étape de la feuille de route | État |
|---|---|
| 1. Stockage vectoriel (Qdrant, texte et figures séparés, mise à jour) | Fait et testé |
| 2. Recherche hybride, reranker, tableaux, OCR, citations | Fait et mesuré |
| 3. Agent LangChain et LangGraph | Fait et testé |
| 4. MCP, tickets, validation humaine, idempotence | Fait et testé |
| 5. Authentification, rôles, injection, journal, secrets | Fait et testé |
| 6. Évaluation | Faite ; 24 jugements à relire (étape C) |
| 6. Fine-tuning LoRA du reranker, projet séparé | Fait ; gain non démontré, donc non activé |
| 7. Application web | Faite et essayée |
| 7. Telegram | Code fait, **essai réel à faire** (étape A) |
| 7. Docker, MLflow, Prometheus, Grafana | Configuration faite, **images à construire** (étape B) |
| 7. Documentation et diaporama | Faits ; répétition à faire (étape D) |

| Mesure | Résultat |
|---|---|
| Recherche, MRR@10 | 0,479, contre 0,240 au départ |
| Bonne page dans les cinq premières | 59 % des 112 questions de test |
| Photo dégradée, bonne page dans les cinq premières | 79 % |
| Attaques par injection arrêtées | 83 %, à 98 % de précision |
| Réponses rédigées, 24 questions | 6 justes, 7 partielles, 9 sans réponse, 2 fausses |

Point faible principal : le modèle de langage local, choisi petit pour un PC de 8 Go sans carte graphique. La traduction
fait aussi des erreurs, par exemple « engin rotatif AV-8 » pour « AV-8 moteur tournant ». La version anglaise et la page du manuel font foi.

### Vérifié avant l'envoi, le 26 décembre 2026

- Installation complète refaite depuis GitHub, dans un dossier neuf de l'ancien PC : 124 tests réussis, connexion,
  historique, refus d'une injection et réponse citée. **Elle n'a pas été essayée sur un autre ordinateur.**
- Deux problèmes corrigés à cette occasion :
  - la notice de reconstruction oubliait le classifieur d'injection. Sans lui, 12 % des attaques sont arrêtées au lieu
    de 83 %, sans message d'erreur. La release le contient déjà ;
  - une coupure de connexion obligeait à tout retélécharger. `scripts/colis.py telecharger` reprend où il s'est arrêté.

Détails : [évaluation](docs/evaluation.md), [architecture](docs/architecture.md), [données](docs/donnees.md).

## 4. Étapes restantes

### A. Relier Telegram (obligatoire, environ 10 minutes)

1. Dans Telegram, ouvrez **@BotFather** et envoyez `/newbot`. Donnez un nom, puis un identifiant finissant par `bot`.
2. Ouvrez les réglages et collez le jeton après `MAINTIDOC_TELEGRAM_BOT_TOKEN=`, sans espace. Enregistrez.

   ```powershell
   notepad .env
   ```

3. Relancez l'application avec `uv run python -m maintidoc start`. Le message « aucun jeton » ne doit plus apparaître.
4. Sur http://127.0.0.1:8000, connectez-vous en `superviseur`, ouvrez **Compte**, puis **Obtenir un code**.
5. Dans une conversation privée avec le bot, envoyez `/lier` suivi du code. Il est valable 10 minutes.
6. Essayez chaque fonction :
   - [ ] une question sur un manuel ;
   - [ ] une photo ;
   - [ ] `/historique N611SK` ;
   - [ ] `/tickets` ;
   - [ ] `Crée un ticket pour N611SK : fuite hydraulique au train avant`, puis le bouton **Valider** ;
   - [ ] `/delier`.

Un même jeton ne peut servir que sur un PC à la fois. Ne le mettez jamais dans git.

### B. Construire et essayer Docker (obligatoire, environ 1 heure)

1. Installez Docker Desktop, redémarrez, puis lancez-le. Donnez-lui au moins 8 Go de mémoire si le PC le permet.

   ```powershell
   winget install --id Docker.DockerDesktop -e
   ```

2. Arrêtez l'application lancée sans Docker, car elle utilise aussi le port 8000.
3. Si le PC a peu de mémoire, gardez l'Ollama de Windows : ajoutez dans `.env` la ligne
   `MAINTIDOC_DOCKER_OLLAMA_URL=http://host.docker.internal:11434`.
4. Construisez et lancez :

   ```powershell
   docker compose up -d --build
   ```

5. Indexez les manuels dans le Qdrant de Docker, une seule fois :

   ```powershell
   docker compose run --rm indexation
   ```

6. Vérifiez que `api` et `mcp` sont marqués `healthy` :

   ```powershell
   docker compose ps
   ```

7. Ouvrez http://127.0.0.1:8000 et posez une question.
8. Lancez le suivi, puis ouvrez MLflow (port 5000), Prometheus (9090) et Grafana (3000, compte `admin`, mot de passe
   `GRAFANA_PASSWORD` de `.env`) :

   ```powershell
   docker compose --profile suivi up -d
   ```

9. Avec un jeton Telegram, essayez aussi le bot dans Docker :

   ```powershell
   docker compose --profile telegram up -d
   ```

10. Gardez des captures d'écran pour la soutenance, puis arrêtez :

    ```powershell
    docker compose --profile telegram --profile suivi down
    ```

11. Dans `README.md`, retirez la limite qui dit que l'image n'a pas été construite.

Ces images n'ont jamais été construites : une correction peut être nécessaire. Cherchez l'erreur avec
`docker compose logs api mcp`.

### C. Relire les 24 réponses jugées (obligatoire, environ 1 heure)

Le jugement « juste, partielle, sans réponse, fausse » a été fait par Claude. Il faut une lecture humaine.

1. Ouvrez [l'échantillon A](data/evaluation/reponses_echantillon_a.json), puis
   [l'échantillon B](data/evaluation/reponses_echantillon_b.json).
2. Pour chaque question, comparez `original` (réponse en anglais) et `reponse` (en français) à `reference`.
3. Corrigez `lecture` si vous n'êtes pas d'accord, puis les totaux et `lecture_par` à la fin du fichier.
4. Si les totaux changent, corrigez-les dans `README.md`, `docs/evaluation.md`, ce fichier et le diaporama.

### D. Préparer la soutenance (obligatoire)

1. Ouvrez le [diaporama de 13 diapositives](https://claude.ai/artifact/3JgnszMNLT5znSMFJo1tnM) avec votre compte Claude.
   Il est privé et contient des notes d'orateur.
2. Exportez-le en PowerPoint avec **Share**, puis **Export**. Gardez une copie sur une clé USB.
3. Ajoutez vos captures de Telegram et de Docker.
4. Répétez cette démonstration, dans l'ordre :
   - [ ] question sur la pression de l'AV-8 : réponse citée et page affichée ;
   - [ ] `Historique de N611SK` : outil MCP ;
   - [ ] ticket critique refusé au technicien, accepté par le superviseur ;
   - [ ] tentative d'injection refusée ;
   - [ ] même question depuis Telegram.
5. Lancez l'application avant la présentation et posez une question à l'avance : la première est plus lente.

### E. Améliorations facultatives

**Essayer un modèle plus grand**, si le nouveau PC a au moins 16 Go de mémoire ou une carte graphique. C'est
l'amélioration la plus utile.

1. Téléchargez-le, par exemple :

   ```powershell
   ollama pull qwen3-vl:8b-instruct
   ```

2. Dans `.env`, mettez `MAINTIDOC_OLLAMA_MODEL=qwen3-vl:8b-instruct`.
3. Arrêtez l'application, puis mesurez sur des questions jamais lues :

   ```powershell
   uv run python -m maintidoc eval reponses --limit 12 --offset 6
   ```

4. Lisez `data/evaluation/reponses.json` et jugez les 12 réponses. Refaites la même mesure avec le modèle 2B, sinon la
   comparaison ne vaut rien. Copiez le premier fichier avant, car la commande le remplace.

**Utiliser Groq** : dans `.env`, `MAINTIDOC_LLM_PROVIDER=groq` et `MAINTIDOC_GROQ_API_KEY=`. C'est rapide, mais les
questions et les extraits quittent le PC.

**Pousser le fine-tuning** (tableau du 19/12 : QLoRA, Unsloth, distillation). Il faut une carte graphique NVIDIA pour
QLoRA et Unsloth. Le projet séparé est dans `finetuning`.

## 5. Règles à respecter

- **Lancer avec `python -m maintidoc`, jamais avec `maintidoc.exe`.** Deux écrans bleus ont coïncidé avec ce lanceur
  sur l'ancien PC. La cause n'est pas prouvée.
- **Arrêter l'application avant `ingest` ou `eval`.** Le Qdrant embarqué n'accepte qu'un programme à la fois.
- **Ne pas utiliser FastMCP** et ne pas inventer de données.
- **Régler sur les questions d'entraînement seulement** (`--split train`). Les questions de test servent à mesurer.
- **Décalages déjà lus** : 0, 2 et 4 avec `--limit 12`. Pour une mesure neuve, prenez 1, 3, 5, 6, 7 ou 8.
- **Ne jamais publier `.env`** ni `data/comptes_demo.txt`. Git les ignore déjà.

## 6. Problèmes possibles

| Symptôme | Solution |
|---|---|
| `uv`, `gh` ou `ollama` n'est pas reconnu | Fermez et rouvrez PowerShell |
| « Rien n'a été modifié : data/ contient déjà… » | Déplacez ces éléments, puis relancez `restaurer` avant `init` |
| Téléchargement interrompu | Relancez `uv run python scripts/colis.py telecharger` : il reprend où il s'est arrêté |
| « est abîmé » pendant la restauration | Supprimez le fichier indiqué et téléchargez-le de nouveau |
| « absent ou trop court » au démarrage | Lancez `uv run python -m maintidoc init` |
| « already accessed by another instance » | Arrêtez l'application, puis relancez la commande |
| Réponse très lente ou modèle injoignable | Vérifiez qu'Ollama est ouvert avec `ollama list` ; fermez les autres programmes |
| Le port 8000 est occupé | Ajoutez `MAINTIDOC_API_PORT=8010` et `MAINTIDOC_API_URL=http://127.0.0.1:8010` dans `.env` |
| Mot de passe de démonstration perdu | `uv run python -m maintidoc user admin --role admin` |

## 7. Travailler sur deux PC

Avant de commencer :

```powershell
git pull
```

Après avoir travaillé :

```powershell
git add -A
```

```powershell
git commit -m "Description du changement"
```

```powershell
git push
```

Git transporte le code, pas `data` : les tickets et les comptes restent propres à chaque PC. Si vous indexez de nouveaux
manuels, arrêtez l'application, refaites un colis, puis publiez une nouvelle release :

```powershell
uv run python scripts/colis.py creer
```

```powershell
gh release create donnees-v2 colis/maintidoc-donnees.zip colis/maintidoc-modeles.zip colis/SHA256SUMS.txt --title "Données v2" --notes "Nouvel index"
```

Changez ensuite `RELEASE` en `donnees-v2` dans `scripts/colis.py`, puis faites un commit et un push.

Pour continuer avec Claude Code, ouvrez ce dossier et écrivez : « Lis REPRISE.md et continue à l'étape A ».

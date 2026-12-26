"""Ligne de commande : « uv run python -m maintidoc <commande> ».

Aucun lanceur .exe n'est généré : son démarrage a provoqué deux écrans bleus Windows sur le poste
de développement (pilote noyau, probablement l'antivirus).
"""

from __future__ import annotations

import argparse
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

from dotenv import dotenv_values

from maintidoc import use_system_certificates
from maintidoc.config import ROOT, ConfigurationError, get_settings

DEMO_USERS = [
    ("lecteur", "lecteur", "Compte lecteur"),
    ("technicien", "technicien", "Compte technicien"),
    ("superviseur", "superviseur", "Compte superviseur"),
    ("admin", "admin", "Compte administrateur"),
]


def cmd_init(_: argparse.Namespace) -> None:
    """Crée .env avec des secrets aléatoires, puis les comptes de démonstration."""
    env = Path(".env")
    if env.exists():
        print(".env existe déjà : conservé.")
    else:
        text = (ROOT / ".env.example").read_text(encoding="utf-8")
        for name in ("JWT_SECRET", "APPROVAL_SECRET", "MCP_SERVICE_TOKEN", "BOT_SERVICE_KEY"):
            text = text.replace(f"MAINTIDOC_{name}=\n", f"MAINTIDOC_{name}={secrets.token_urlsafe(48)}\n")
        text = text.replace("GRAFANA_PASSWORD=\n", f"GRAFANA_PASSWORD={secrets.token_urlsafe(15)}\n")
        env.write_text(text, encoding="utf-8")
        print(".env créé avec des secrets aléatoires.")

    from maintidoc.store import AppStore

    get_settings.cache_clear()
    settings = get_settings()
    store, sheet = AppStore(settings.app_db), settings.data_dir / "comptes_demo.txt"
    if store.users():
        print("Des comptes existent déjà : conservés.")
        return
    lines = ["Comptes de démonstration MaintiDoc (fichier local, ignoré par git)", ""]
    for username, role, name in DEMO_USERS:
        password = secrets.token_urlsafe(9)
        store.add_user(username, password, role, name)
        lines.append(f"{username:<12} {password}")
    sheet.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Comptes créés. Mots de passe : {sheet}")


def cmd_user(args: argparse.Namespace) -> None:
    import getpass

    from maintidoc.store import AppStore

    password = getpass.getpass("Mot de passe (10 caractères minimum) : ")
    if len(password) < 10:
        sys.exit("Mot de passe trop court.")
    AppStore(get_settings().app_db).add_user(args.username, password, args.role, args.name or args.username)
    print("Compte enregistré.")


def cmd_models(_: argparse.Namespace) -> None:
    from maintidoc.retrieval.models import download_models

    download_models(get_settings().models_dir)
    print("Modèles prêts.")


def cmd_history(_: argparse.Namespace) -> None:
    from maintidoc.maintenance.db import MaintenanceDB

    settings = get_settings()
    db = MaintenanceDB(settings.maintenance_db)
    for path in sorted((settings.raw_dir / "faa_sdr").glob("SDR-*.csv")):
        print(path.name, db.import_sdr(path))
    print("Total :", db.stats())


def cmd_ingest(args: argparse.Namespace) -> None:
    from maintidoc.evaluation.corpus import MANUALS
    from maintidoc.ingest.pipeline import ingest_pdf
    from maintidoc.retrieval.models import ModelHub
    from maintidoc.retrieval.store import VectorStore
    from maintidoc.store import AppStore

    settings = get_settings()
    store, vectors = AppStore(settings.app_db), VectorStore(settings)
    models = ModelHub(settings.models_dir, settings.onnx_threads, settings.reranker)
    chosen = args.documents or list(MANUALS)
    for number, doc_id in enumerate(chosen, 1):
        title, classification = MANUALS[doc_id]
        if known := store.document(doc_id):
            classification = known["classification"]  # le choix d'un administrateur est conservé
        report = ingest_pdf(
            settings.raw_dir / f"vidore/pdfs/{doc_id}.pdf", doc_id=doc_id, title=title,
            classification=classification, source="US Air Force, via ViDoRe V3 (industrial)",
            licence="Distribution Statement A : diffusion publique illimitée", settings=settings, store=store,
            vectors=vectors, models=models, force=args.force,
        )  # fmt: skip
        state = "inchangé" if report.skipped else f"{report.seconds} s"
        print(
            f"[{number}/{len(chosen)}] {doc_id} : {report.pages} pages, {report.passages} passages, "
            f"{report.figures} figures, {report.ocr_pages} OCR ({state})",
            flush=True,
        )
    print("Index :", vectors.count())
    vectors.close()


def cmd_mcp(_: argparse.Namespace) -> None:
    from maintidoc.mcp_server import main

    main()


def cmd_api(_: argparse.Namespace) -> None:
    import uvicorn

    settings = get_settings()
    uvicorn.run("maintidoc.api.main:create_app", factory=True, host=settings.api_host, port=settings.api_port)


def cmd_telegram(_: argparse.Namespace) -> None:
    from maintidoc.telegram_bot import main

    main()


def cmd_start(_: argparse.Namespace) -> None:
    """Lance le serveur MCP, l'API et, si un jeton est configuré, le bot Telegram."""
    settings = get_settings()
    services = ["mcp", "api"]
    if settings.telegram_bot_token.get_secret_value():
        services.append("telegram")
    else:
        print("Telegram : aucun jeton dans .env, le bot n'est pas lancé.")
    processes = [subprocess.Popen([sys.executable, "-m", "maintidoc", name]) for name in services]  # noqa: S603
    print(f"MaintiDoc : http://{settings.api_host}:{settings.api_port}  (Ctrl+C pour arrêter)")
    try:
        while all(p.poll() is None for p in processes):
            time.sleep(1)
        print("Un service s'est arrêté : arrêt de l'ensemble.")
    except KeyboardInterrupt:
        pass
    finally:
        for process in processes:
            process.terminate()


def cmd_eval(args: argparse.Namespace) -> None:
    from maintidoc.evaluation import run

    run.main(args)


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    # LangSmith lit l'environnement du processus, pas .env : on lui transmet ses seules variables.
    for key, value in dotenv_values(".env").items():
        if key.startswith("LANGSMITH_") and value:
            os.environ.setdefault(key, value)
    use_system_certificates()
    parser = argparse.ArgumentParser(prog="maintidoc", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    simple = {
        "init": (cmd_init, "crée .env et les comptes de démonstration"),
        "models": (cmd_models, "télécharge les modèles ONNX"),
        "history": (cmd_history, "importe les rapports FAA"),
        "mcp": (cmd_mcp, "lance le serveur MCP"),
        "api": (cmd_api, "lance l'API et l'application web"),
        "telegram": (cmd_telegram, "lance le bot Telegram"),
        "start": (cmd_start, "lance tous les services"),
    }
    for name, (function, text) in simple.items():
        commands.add_parser(name, help=text).set_defaults(run=function)
    ingest = commands.add_parser("ingest", help="indexe les manuels")
    ingest.add_argument("documents", nargs="*")
    ingest.add_argument("--force", action="store_true", help="réindexe même les fichiers inchangés")
    ingest.set_defaults(run=cmd_ingest)
    user = commands.add_parser("user", help="crée un compte ou change son mot de passe")
    user.add_argument("username")
    user.add_argument("--role", default="technicien", choices=["lecteur", "technicien", "superviseur", "admin"])
    user.add_argument("--name")
    user.set_defaults(run=cmd_user)
    evaluation = commands.add_parser("eval", help="évalue la recherche, le garde-fou ou les réponses")
    evaluation.add_argument("target", choices=["recherche", "injection", "photos", "soutien", "reponses"])
    evaluation.add_argument("--split", default="test", choices=["train", "test", "tout"])
    evaluation.add_argument("--limit", type=int, default=0)
    evaluation.add_argument("--offset", type=int, default=0, help="première question de l'échantillon de réponses")
    evaluation.add_argument("--reranker", default="", help="dossier du reranker à évaluer")
    evaluation.set_defaults(run=cmd_eval)
    args = parser.parse_args()
    try:
        args.run(args)
    except (ConfigurationError, FileNotFoundError) as exc:
        sys.exit(f"Erreur : {exc}")


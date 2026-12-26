"""Transporte les données et les modèles d'un PC à l'autre, sans refaire l'indexation.

    uv run python scripts/colis.py creer        # écrit colis/*.zip et colis/SHA256SUMS.txt
    uv run python scripts/colis.py telecharger  # prend la release GitHub, reprend après une coupure
    uv run python scripts/colis.py restaurer    # vérifie les empreintes puis remplit data/

Les secrets, les comptes, les conversations et le journal ne sont jamais mis dans le colis :
« maintidoc init » en crée de nouveaux sur chaque machine.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
import time
import zipfile
from contextlib import closing
from pathlib import Path

import httpx

RELEASE, ATTEMPTS = "donnees-v1", 30
DATA, PARCEL = Path("data"), Path("colis")
SUMS = PARCEL / "SHA256SUMS.txt"
# source_reranker (470 Mo) ne sert qu'à refaire le fine-tuning, qui le retélécharge.
CONTENT = {
    "maintidoc-donnees.zip": ["raw", "figures", "qdrant", "finetuning"],
    "maintidoc-modeles.zip": ["models"],
}
DATABASES = ("app.db", "maintenance.db")


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def copy_databases(folder: Path) -> None:
    """app.db ne garde que la liste des manuels ; maintenance.db ne garde que les données de la FAA."""
    from maintidoc.store import AppStore

    AppStore(folder / "app.db")
    with closing(sqlite3.connect(folder / "app.db", isolation_level=None)) as db:
        db.execute("ATTACH ? AS origine", (str(DATA / "app.db"),))
        db.execute("INSERT INTO documents SELECT * FROM origine.documents")
        db.execute("DETACH origine")
        db.execute("PRAGMA journal_mode = DELETE")
    with closing(sqlite3.connect(DATA / "maintenance.db", isolation_level=None)) as db:
        db.execute("VACUUM INTO ?", (str(folder / "maintenance.db"),))
    with closing(sqlite3.connect(folder / "maintenance.db", isolation_level=None)) as db:
        db.execute("DELETE FROM ticket_events")
        db.execute("DELETE FROM tickets WHERE created_by <> 'FAA SDR'")
        db.execute("VACUUM")


def create() -> None:
    PARCEL.mkdir(exist_ok=True)
    temporary = PARCEL / "bases"
    shutil.rmtree(temporary, ignore_errors=True)
    temporary.mkdir()
    copy_databases(temporary)
    lines = []
    for name, folders in CONTENT.items():
        with zipfile.ZipFile(PARCEL / name, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            if "qdrant" in folders:
                for base in DATABASES:
                    archive.write(temporary / base, base)
            for folder in folders:
                for path in sorted((DATA / folder).rglob("*")):
                    relative = path.relative_to(DATA)
                    if path.is_file() and path.name != ".lock" and "source_reranker" not in relative.parts:
                        archive.write(path, relative.as_posix())
        lines.append(f"{digest(PARCEL / name)}  {name}")
        print(f"{name} : {(PARCEL / name).stat().st_size / 1e6:.0f} Mo", flush=True)
    shutil.rmtree(temporary)
    SUMS.write_text("\n".join(lines) + "\n", encoding="utf-8")


def gh(*arguments: str) -> str:
    """Le dépôt est privé : « gh » fournit la session ouverte par « gh auth login »."""
    if not (program := shutil.which("gh")):
        sys.exit("GitHub CLI est absent : winget install --id GitHub.cli -e")
    result = subprocess.run([program, *arguments], capture_output=True, text=True, encoding="utf-8")  # noqa: S603
    if result.returncode:
        sys.exit(f"GitHub a refusé la demande : {result.stderr.strip()}")
    return result.stdout.strip()


def download() -> None:
    from maintidoc import use_system_certificates

    use_system_certificates()
    PARCEL.mkdir(exist_ok=True)
    assets = json.loads(gh("api", f"repos/{{owner}}/{{repo}}/releases/tags/{RELEASE}"))["assets"]
    headers = {"Authorization": f"Bearer {gh('auth', 'token')}", "Accept": "application/octet-stream"}
    with httpx.Client(headers=headers, timeout=60, follow_redirects=True) as client:
        for asset in assets:
            fetch(client, asset, PARCEL / asset["name"])
    print("Téléchargement terminé. Étape suivante : uv run python scripts/colis.py restaurer")


def fetch(client: httpx.Client, asset: dict, target: Path) -> None:
    size, partial = asset["size"], target.with_name(target.name + ".part")
    if target.exists() and target.stat().st_size == size:
        print(f"{target.name} : déjà présent")
        return
    for _ in range(ATTEMPTS):
        done = partial.stat().st_size if partial.exists() else 0
        if done >= size:
            break
        print(f"{target.name} : {done / 1e6:.0f} sur {size / 1e6:.0f} Mo", flush=True)
        try:
            with client.stream("GET", asset["url"], headers={"Range": f"bytes={done}-"}) as response:
                response.raise_for_status()
                # 206 : la suite du fichier ; 200 : le serveur renvoie tout depuis le début.
                with partial.open("ab" if response.status_code == 206 else "wb") as handle:
                    for block in response.iter_bytes(1 << 20):
                        handle.write(block)
        except httpx.HTTPError as error:
            print(f"Coupure ({type(error).__name__}) : reprise dans 3 secondes", flush=True)
            time.sleep(3)
    if not partial.exists() or partial.stat().st_size != size:
        sys.exit(f"{target.name} est incomplet : relancez la commande, elle reprendra où elle s'est arrêtée.")
    partial.replace(target)


def restore() -> None:
    if not SUMS.exists():
        sys.exit(f"{SUMS} est absent. Téléchargez d'abord les trois fichiers de la release dans {PARCEL}/.")
    expected = dict(reversed(line.split()) for line in SUMS.read_text(encoding="utf-8").splitlines() if line)
    for name in CONTENT:
        if not (PARCEL / name).exists():
            sys.exit(f"{PARCEL / name} est absent.")
        if digest(PARCEL / name) != expected.get(name):
            sys.exit(f"{name} est abîmé : supprimez-le et téléchargez-le de nouveau.")
        print(f"{name} : empreinte correcte", flush=True)
    names = [*DATABASES, *(folder for folders in CONTENT.values() for folder in folders)]
    if present := [n for n in names if (DATA / n).exists()]:
        sys.exit(f"Rien n'a été modifié : data/ contient déjà {', '.join(present)}. Déplacez-les d'abord.")
    # Extraction à part, puis déplacement : une interruption ne laisse pas un index à moitié copié.
    temporary = DATA / ".restauration"
    shutil.rmtree(temporary, ignore_errors=True)
    for name in CONTENT:
        with zipfile.ZipFile(PARCEL / name) as archive:
            archive.extractall(temporary)
    for path in list(temporary.iterdir()):
        path.replace(DATA / path.name)
    temporary.rmdir()
    print("Données et modèles en place. Étape suivante : uv run python -m maintidoc init")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["creer", "telecharger", "restaurer"])
    {"creer": create, "telecharger": download, "restaurer": restore}[parser.parse_args().action]()

"""Transporte les données et les modèles d'un PC à l'autre, sans refaire l'indexation.

    uv run python scripts/colis.py creer        # écrit colis/*.zip et colis/SHA256SUMS.txt
    uv run python scripts/colis.py restaurer    # vérifie les empreintes puis remplit data/

Les secrets, les comptes, les conversations et le journal ne sont jamais mis dans le colis :
« maintidoc init » en crée de nouveaux sur chaque machine.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sqlite3
import sys
import zipfile
from contextlib import closing
from pathlib import Path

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
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["creer", "restaurer"])
    create() if parser.parse_args().action == "creer" else restore()

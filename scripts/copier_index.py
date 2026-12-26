"""Copie l'index Qdrant embarqué (data/qdrant) vers le serveur Qdrant de Docker, sans tout réindexer.

docker compose run --rm api python scripts/copier_index.py
"""

import shutil
import tempfile
from pathlib import Path

from qdrant_client import QdrantClient, models

from maintidoc.config import get_settings
from maintidoc.retrieval.store import TEXT, VISUAL, VectorStore

settings = get_settings()
if not settings.qdrant_url:
    raise SystemExit("MAINTIDOC_QDRANT_URL est vide : lancez ce script dans Docker.")
target = VectorStore(settings)  # crée les collections et leurs index
with tempfile.TemporaryDirectory() as folder:
    copy = Path(folder) / "qdrant"  # une copie : l'original n'est ni verrouillé ni modifié
    shutil.copytree(settings.data_dir / "qdrant", copy, ignore=shutil.ignore_patterns(".lock"))
    source = QdrantClient(path=str(copy))
    for name in (TEXT, VISUAL):
        offset = None
        while True:
            records, offset = source.scroll(name, limit=128, offset=offset, with_payload=True, with_vectors=True)
            points = [models.PointStruct(id=r.id, vector=r.vector, payload=r.payload) for r in records]
            target.client.upsert(name, points, wait=True)
            if offset is None:
                break
        print(name, ":", source.count(name).count, "->", target.client.count(name).count, flush=True)
    source.close()
target.close()

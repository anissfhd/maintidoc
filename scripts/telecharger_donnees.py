"""Télécharge les données publiques du projet. Aucune donnée n'est fabriquée.

- Manuels USAF et questions annotées : ViDoRe V3 « industrial » (annotations CC BY 4.0)
- Historique de maintenance : FAA Service Difficulty Reports (données publiques américaines)
- Attaques par injection : deepset/prompt-injections (Apache 2.0)
"""

from __future__ import annotations

import io
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pyarrow as pa
import pyarrow.parquet as pq

from maintidoc import use_system_certificates
from maintidoc.config import get_settings
from maintidoc.evaluation.corpus import MANUALS

VIDORE = "https://huggingface.co/datasets/vidore/vidore_v3_industrial/resolve/e26c864724f5dd71a3d7d739272d95637764cee9"
INJECTIONS = "https://huggingface.co/datasets/deepset/prompt-injections/resolve/main/data"
FAA = "https://external.apic4e.faa.gov/sdrs/retrieve"
SDR_YEARS = (2024, 2025, 2026)


class RemoteFile(io.RawIOBase):
    """Fichier distant lu par plages : évite de télécharger 2 Go d'images pour trois colonnes."""

    def __init__(self, client: httpx.Client, url: str):
        response = client.head(url, follow_redirects=True)
        response.raise_for_status()
        self.client, self.url, self.position = client, str(response.url), 0
        self.size = int(response.headers["content-length"])

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.position

    def seek(self, offset: int, whence: int = 0) -> int:
        self.position = offset + (0, self.position, self.size)[whence]
        return self.position

    def read(self, size: int = -1) -> bytes:
        end = self.size if size < 0 else min(self.size, self.position + size)
        if end <= self.position:
            return b""
        response = self.client.get(self.url, headers={"Range": f"bytes={self.position}-{end - 1}"})
        response.raise_for_status()
        self.position = end
        return response.content


def fetch(client: httpx.Client, url: str, target: Path) -> str:
    if target.exists() and target.stat().st_size:
        return f"déjà présent  {target.name}"
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(target.suffix + ".part")
    with client.stream("GET", url, follow_redirects=True) as response:
        response.raise_for_status()
        with partial.open("wb") as handle:
            for block in response.iter_bytes(1 << 20):
                handle.write(block)
    partial.replace(target)
    return f"téléchargé    {target.name}"


def fetch_page_map(client: httpx.Client, target: Path) -> str:
    """Correspondance corpus_id → (manuel, page), sans les images."""
    if target.exists():
        return f"déjà présent  {target.name}"

    def columns(index: int) -> pa.Table:
        remote = RemoteFile(client, f"{VIDORE}/corpus/test-{index:05d}-of-00005.parquet")
        return pq.ParquetFile(remote).read(columns=["corpus_id", "doc_id", "page_number_in_doc"])

    with ThreadPoolExecutor(5) as pool:
        tables = list(pool.map(columns, range(5)))
    pq.write_table(pa.concat_tables(tables), target)
    return f"téléchargé    {target.name}"


def main() -> int:
    use_system_certificates()
    raw = get_settings().raw_dir
    jobs = [
        (f"{VIDORE}/queries/test-00000-of-00001.parquet", raw / "vidore/queries.parquet"),
        (f"{VIDORE}/qrels/test-00000-of-00001.parquet", raw / "vidore/qrels.parquet"),
        (f"{VIDORE}/documents_metadata/test-00000-of-00001.parquet", raw / "vidore/documents_metadata.parquet"),
        (f"{INJECTIONS}/train-00000-of-00001-9564e8b05b4757ab.parquet", raw / "prompt_injections/train.parquet"),
        (f"{INJECTIONS}/test-00000-of-00001-701d16158af87368.parquet", raw / "prompt_injections/test.parquet"),
    ]
    jobs += [(f"{VIDORE}/pdfs/{doc}.pdf", raw / f"vidore/pdfs/{doc}.pdf") for doc in MANUALS]
    jobs += [(f"{FAA}/SDR-{year}.csv", raw / f"faa_sdr/SDR-{year}.csv") for year in SDR_YEARS]
    with httpx.Client(timeout=300) as client, ThreadPoolExecutor(5) as pool:
        for message in pool.map(lambda job: fetch(client, *job), jobs):
            print(message)
        print(fetch_page_map(client, raw / "vidore/pages.parquet"))
    return 0


if __name__ == "__main__":
    sys.exit(main())

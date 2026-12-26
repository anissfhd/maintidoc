"""Modèles ONNX exécutés sur CPU : plongements multilingues, CLIP multilingue et reranker.

ONNX Runtime évite PyTorch en production : l'ensemble tient dans moins de 1 Go de mémoire.
Chaque fichier est épinglé par révision et vérifié par empreinte SHA-256.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path

import httpx
import numpy as np
from PIL import Image


@dataclass(frozen=True)
class ModelFile:
    repo: str
    revision: str
    remote: str
    local: str
    sha256: str | None = None

    @property
    def url(self) -> str:
        return f"https://huggingface.co/{self.repo}/resolve/{self.revision}/{self.remote}"


_E5 = ("intfloat/multilingual-e5-small", "614241f622f53c4eeff9890bdc4f31cfecc418b3")
_RERANK = ("cross-encoder/mmarco-mMiniLMv2-L12-H384-v1", "1427fd652930e4ba29e8149678df786c240d8825")
_CLIP_TEXT = (
    "sentence-transformers/clip-ViT-B-32-multilingual-v1",
    "58edf8cada9e398793dca955574a48cbb7f18be2",
)
_CLIP_IMAGE = ("Qdrant/clip-ViT-B-32-vision", "e0c24ed0fa57fa3e4f97f30de74c51d944036ace")
_TRANSLATE = ("Xenova/opus-mt-fr-en", "6b166a182780e118c997879d0ad5be4b53671644")

FILES = [
    ModelFile(*_E5, "onnx/model_qint8_avx512_vnni.onnx", "e5/model.onnx",
              "dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88"),
    ModelFile(*_E5, "onnx/tokenizer.json", "e5/tokenizer.json",
              "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"),
    ModelFile(*_RERANK, "onnx/model_qint8_avx512_vnni.onnx", "reranker/model.onnx",
              "1825907d6c1a9001ff78124780bbde20a614a8c3df3b63409cf3c72c6fe5c8b4"),
    ModelFile(*_RERANK, "tokenizer.json", "reranker/tokenizer.json",
              "62c24cdc13d4c9952d63718d6c9fa4c287974249e16b7ade6d5a85e7bbb75626"),
    ModelFile(*_CLIP_TEXT, "onnx/model_qint8_avx512_vnni.onnx", "clip_text/model.onnx",
              "3bed77e83926519660b5c0833cb3321cfde952331edec4f7d501c7d384b8a8a7"),
    ModelFile(*_CLIP_TEXT, "tokenizer.json", "clip_text/tokenizer.json"),
    ModelFile(*_CLIP_TEXT, "2_Dense/model.safetensors", "clip_text/dense.safetensors",
              "d12568dc7300970a4d3dbb49068ad16cd89b99840b74b026f8e48071e9414f74"),
    ModelFile(*_CLIP_IMAGE, "model.onnx", "clip_image/model.onnx",
              "c68d3d9a200ddd2a8c8a5510b576d4c94d1ae383bf8b36dd8c084f94e1fb4d63"),
    ModelFile(*_TRANSLATE, "onnx/encoder_model_quantized.onnx", "traduction/encodeur.onnx",
              "e727cb26ac6bf816394c49671af69c9ae5798868fed1e40849872415dffc1772"),
    ModelFile(*_TRANSLATE, "onnx/decoder_model_quantized.onnx", "traduction/decodeur.onnx",
              "8c5a0c5d113a1c4c5ae46e014aacf770f3bff2109fe8b74ead6aae5c5f408ffc"),
    ModelFile(*_TRANSLATE, "tokenizer.json", "traduction/tokenizer.json"),
]  # fmt: skip


def sha256_file(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def download_models(models_dir: Path, log=print) -> None:
    for item in FILES:
        target = models_dir / item.local
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(target.suffix + ".part")
        log(f"Téléchargement de {item.repo} : {item.remote}")
        with httpx.stream("GET", item.url, follow_redirects=True, timeout=120) as response:
            response.raise_for_status()
            with partial.open("wb") as handle:
                for block in response.iter_bytes(1 << 20):
                    handle.write(block)
        if item.sha256 and sha256_file(partial) != item.sha256:
            partial.unlink()
            raise RuntimeError(f"Empreinte SHA-256 incorrecte pour {item.url}")
        partial.replace(target)


def _session(path: Path, threads: int):
    import onnxruntime as ort

    if not path.exists():
        raise FileNotFoundError(f"Modèle absent : {path}. Lancez « uv run python -m maintidoc models ».")
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    options.enable_cpu_mem_arena = False  # rend la mémoire entre deux lots
    options.log_severity_level = 3
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def _normalise(vectors: np.ndarray) -> np.ndarray:
    return vectors / np.clip(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-9, None)


def _mean_pool(hidden: np.ndarray, mask: np.ndarray) -> np.ndarray:
    weights = mask[..., None].astype(np.float32)
    return (hidden * weights).sum(1) / np.clip(weights.sum(1), 1e-9, None)


class _TextModel:
    def __init__(self, folder: Path, threads: int, max_length: int):
        from tokenizers import Tokenizer

        self.session = _session(folder / "model.onnx", threads)
        self.inputs = {i.name for i in self.session.get_inputs()}
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length)
        pad_id = self.tokenizer.token_to_id("<pad>")
        pad_token = "<pad>" if pad_id is not None else "[PAD]"
        self.tokenizer.enable_padding(
            pad_id=pad_id if pad_id is not None else self.tokenizer.token_to_id("[PAD]") or 0,
            pad_token=pad_token,
        )
        self.lock = threading.Lock()

    def run(self, texts: list) -> tuple[np.ndarray, np.ndarray]:
        with self.lock:  # la configuration de remplissage du tokenizer est partagée
            encoded = self.tokenizer.encode_batch(texts)
        ids = np.array([e.ids for e in encoded], dtype=np.int64)
        mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
        feed = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self.inputs:
            feed["token_type_ids"] = np.array([e.type_ids for e in encoded], dtype=np.int64)
        return self.session.run(None, feed)[0], mask


class TextEmbedder(_TextModel):
    """multilingual-e5-small : une question en français retrouve un passage en anglais.

    Sur CPU, traiter les passages un par un évite le remplissage et triple le débit mesuré.
    """

    SIZE = 384

    def __init__(self, models_dir: Path, threads: int = 4):
        super().__init__(models_dir / "e5", threads, max_length=384)

    def _embed(self, texts: list[str], batch: int) -> np.ndarray:
        output = np.zeros((len(texts), self.SIZE), dtype=np.float32)
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))  # lots homogènes, moins de remplissage
        for start in range(0, len(order), batch):
            chosen = order[start : start + batch]
            hidden, mask = self.run([texts[i] for i in chosen])
            output[chosen] = _normalise(_mean_pool(hidden, mask))
        return output

    def passages(self, texts: list[str], batch: int = 1) -> np.ndarray:
        return self._embed([f"passage: {t}" for t in texts], batch)

    def queries(self, texts: list[str]) -> np.ndarray:
        return self._embed([f"query: {t}" for t in texts], 1)


class Reranker(_TextModel):
    """Encodeur croisé multilingue. « reranker_adapte » désigne la version affinée avec LoRA."""

    def __init__(self, models_dir: Path, threads: int = 4, folder: str = "reranker"):
        self.name = folder
        super().__init__(models_dir / folder, threads, max_length=320)

    def scores(self, query: str, passages: list[str], batch: int = 2) -> np.ndarray:
        result = np.zeros(len(passages), dtype=np.float32)
        order = sorted(range(len(passages)), key=lambda i: len(passages[i]))
        for start in range(0, len(order), batch):
            chosen = order[start : start + batch]
            logits, _ = self.run([(query, passages[i]) for i in chosen])
            result[chosen] = 1 / (1 + np.exp(-logits.reshape(len(chosen), -1)[:, 0]))
        return result


_FRENCH = re.compile(
    r"[éèêàùçœ]|\b(le|la|les|des|du|une?|est|sont|quels?|quelles?|comment|pourquoi|quand|faut|avec|pour|sur|dans|par"
    r"|que|qui|et|au|aux|ou|en|de)\b|\b[ldcnjs]['’]",
    re.I,
)
_ENGLISH = re.compile(r"\b(the|is|are|of|how|what|when|which|to|for|with|and|or|on|in|by|does|do|must)\b", re.I)


def looks_french(text: str) -> bool:
    return len(_FRENCH.findall(text)) > len(_ENGLISH.findall(text))


_CODE = re.compile(r"\b(?=[\w./-]*\d)(?=[\w./-]*[A-Z])\w[\w./-]*\w\b")


def restore_codes(source: str, translated: str) -> str:
    """Remet les références d'origine : le traducteur a déjà changé « AV-8 » en « VA-8 »."""
    wanted = [c for c in dict.fromkeys(_CODE.findall(source)) if c not in translated]
    altered = [c for c in dict.fromkeys(_CODE.findall(translated)) if c not in source]
    for code in wanted:
        digits = re.sub(r"\D", "", code)
        twin = next((a for a in altered if re.sub(r"\D", "", a) == digits), None)
        if twin:
            translated = translated.replace(twin, code)
            altered.remove(twin)
        else:
            translated = f"{translated} {code}"
    return translated


class Translator:
    """opus-mt-fr-en : traduit la question, car les manuels sont en anglais."""

    PAD, END, MAX_TOKENS = 59513, 0, 160

    def __init__(self, models_dir: Path, threads: int = 4):
        from tokenizers import Tokenizer

        folder = models_dir / "traduction"
        self.encoder = _session(folder / "encodeur.onnx", threads)
        self.decoder = _session(folder / "decodeur.onnx", threads)
        # Le fichier publié contient un normaliseur vide que « tokenizers » refuse : NFKC le remplace.
        description = json.loads((folder / "tokenizer.json").read_text(encoding="utf-8"))
        description["normalizer"] = {"type": "NFKC"}
        self.tokenizer = Tokenizer.from_str(json.dumps(description))
        self.tokenizer.enable_truncation(200)

    def english(self, text: str) -> str:
        """Rend le texte tel quel s'il ne semble pas français."""
        return restore_codes(text, self.translate(text)) if looks_french(text) else text

    def translate(self, text: str) -> str:
        """Décodage glouton."""
        ids = np.array([self.tokenizer.encode(text).ids], dtype=np.int64)
        mask = np.ones_like(ids)
        hidden = self.encoder.run(None, {"input_ids": ids, "attention_mask": mask})[0]
        output = [self.PAD]
        while len(output) <= self.MAX_TOKENS:
            logits = self.decoder.run(["logits"], {
                "input_ids": np.array([output], dtype=np.int64), "encoder_hidden_states": hidden,
                "encoder_attention_mask": mask,
            })[0][0, -1]  # fmt: skip
            logits[self.PAD] = -np.inf
            token = int(logits.argmax())
            if token == self.END:
                break
            output.append(token)
        words = [self.tokenizer.id_to_token(t) for t in output[1:]]
        return "".join(words).replace("▁", " ").strip()


class ClipText(_TextModel):
    """Encodeur de texte CLIP multilingue, aligné sur l'espace image de ViT-B/32."""

    SIZE = 512

    def __init__(self, models_dir: Path, threads: int = 4):
        super().__init__(models_dir / "clip_text", threads, max_length=128)
        self.dense = _read_safetensor(models_dir / "clip_text/dense.safetensors", "linear.weight")

    def embed(self, texts: list[str]) -> np.ndarray:
        hidden, mask = self.run(texts)
        return _normalise(_mean_pool(hidden, mask) @ self.dense.T)


class ClipImage:
    SIZE = 512
    _MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
    _STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)

    def __init__(self, models_dir: Path, threads: int = 4):
        self.session = _session(models_dir / "clip_image/model.onnx", threads)
        self.input = self.session.get_inputs()[0].name

    def _prepare(self, image: Image.Image) -> np.ndarray:
        # Un schéma est souvent très large : on le complète par du blanc au lieu de le rogner.
        image = image.convert("RGB")
        side = max(image.size)
        square = Image.new("RGB", (side, side), "white")
        square.paste(image, ((side - image.width) // 2, (side - image.height) // 2))
        pixels = np.asarray(square.resize((224, 224), Image.Resampling.BICUBIC), dtype=np.float32) / 255
        return ((pixels - self._MEAN) / self._STD).transpose(2, 0, 1)

    def embed(self, images: list[Image.Image], batch: int = 8) -> np.ndarray:
        parts = []
        for start in range(0, len(images), batch):
            pixels = np.stack([self._prepare(i) for i in images[start : start + batch]])
            parts.append(self.session.run(None, {self.input: pixels})[0])
        return _normalise(np.concatenate(parts))


def _read_safetensor(path: Path, name: str) -> np.ndarray:
    raw = path.read_bytes()
    header_size = int.from_bytes(raw[:8], "little")
    info = json.loads(raw[8 : 8 + header_size])[name]
    begin, end = info["data_offsets"]
    kind = {"F32": np.float32, "F16": np.float16}[info["dtype"]]
    data = raw[8 + header_size + begin : 8 + header_size + end]
    return np.frombuffer(data, dtype=kind).reshape(info["shape"]).astype(np.float32)


class ModelHub:
    """Charge chaque modèle à la première utilisation, une seule fois."""

    def __init__(self, models_dir: Path, threads: int = 4, reranker: str = "reranker"):
        self.models_dir, self.threads, self.reranker_folder = models_dir, threads, reranker
        self._loaded: dict[str, object] = {}
        self._lock = threading.Lock()

    def _get(self, name: str, factory):
        with self._lock:
            if name not in self._loaded:
                self._loaded[name] = factory(self.models_dir, self.threads)
            return self._loaded[name]

    @property
    def text(self) -> TextEmbedder:
        return self._get("text", TextEmbedder)

    @property
    def reranker(self) -> Reranker:
        return self._get("reranker", lambda folder, threads: Reranker(folder, threads, self.reranker_folder))

    @property
    def translator(self) -> Translator:
        return self._get("translator", Translator)

    @property
    def clip_text(self) -> ClipText:
        return self._get("clip_text", ClipText)

    @property
    def clip_image(self) -> ClipImage:
        return self._get("clip_image", ClipImage)

    def release(self, name: str) -> None:
        with self._lock:
            self._loaded.pop(name, None)

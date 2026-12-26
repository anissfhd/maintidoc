"""Adaptation LoRA du reranker multilingue (PEFT), puis fusion, export ONNX et quantification 8 bits.

    y = Wx + (alpha / r) · B·A·x      W reste gelée ; seules A, B et la tête de score sont apprises.

Lancer depuis ce dossier : uv run python entrainer.py
"""

from __future__ import annotations

import argparse
import json
import math
import random
import shutil
import time
from pathlib import Path

import numpy as np
import torch
from peft import LoraConfig, TaskType, get_peft_model
from torch.nn.functional import cross_entropy
from transformers import AutoModelForSequenceClassification, AutoTokenizer

DATA = Path(__file__).resolve().parents[1] / "data"


def read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def encode(tokenizer, row: dict, length: int):
    passages = [row["pertinent"], *row["trompeurs"]]
    return tokenizer([row["question"]] * len(passages), passages, truncation="only_second", max_length=length,
                     padding=True, return_tensors="pt")  # fmt: skip


@torch.no_grad()
def validate(model, tokenizer, rows: list[dict], length: int) -> tuple[float, float]:
    """MRR et perte sur des questions jamais apprises."""
    model.eval()
    ranks, losses = [], []
    for row in rows:
        scores = model(**encode(tokenizer, row, length)).logits.squeeze(-1)
        ranks.append(1 / (1 + int((scores[1:] > scores[0]).sum())))
        losses.append(float(cross_entropy(scores[None], torch.zeros(1, dtype=torch.long))))
    return float(np.mean(ranks)), float(np.mean(losses))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--epochs", type=int, default=3)
    parser.add_argument("--rank", type=int, default=16)
    parser.add_argument("--alpha", type=int, default=32)
    parser.add_argument("--lr", type=float, default=3e-4)
    parser.add_argument("--length", type=int, default=224)
    parser.add_argument("--accumulate", type=int, default=8, help="questions par mise à jour")
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    random.seed(42)
    torch.manual_seed(42)
    torch.set_num_threads(args.threads)

    source, target = DATA / "models/source_reranker", DATA / "models/reranker_adapte"
    train, held = read(DATA / "finetuning/train.jsonl"), read(DATA / "finetuning/validation.jsonl")
    tokenizer = AutoTokenizer.from_pretrained(source)
    model = AutoModelForSequenceClassification.from_pretrained(source, num_labels=1, dtype=torch.float32)
    model = get_peft_model(model, LoraConfig(
        task_type=TaskType.SEQ_CLS, r=args.rank, lora_alpha=args.alpha, lora_dropout=0.1,
        target_modules=["query", "key", "value"], modules_to_save=["classifier"],
    ))  # fmt: skip
    trainable = sum(p.numel() for p in model.parameters() if p.requires_grad)
    total = sum(p.numel() for p in model.parameters())
    print(f"{len(train)} exemples, {len(held)} en validation, {trainable:,} paramètres appris sur {total:,} "
          f"({100 * trainable / total:.2f} %)", flush=True)  # fmt: skip

    optimizer = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=args.lr, weight_decay=0.01)
    updates = args.epochs * math.ceil(len(train) / args.accumulate)
    schedule = torch.optim.lr_scheduler.LambdaLR(
        optimizer, lambda s: min(1.0, (s + 1) / max(1, updates // 10)) * max(0.0, 1 - s / updates)
    )
    before = validate(model, tokenizer, held, args.length)
    print(f"avant : MRR {before[0]:.3f}, perte {before[1]:.3f}", flush=True)
    history, best, started = [{"epoque": 0, "mrr": before[0], "perte": before[1]}], None, time.time()
    adapter = DATA / "finetuning/adaptateur"
    for epoch in range(1, args.epochs + 1):
        model.train()
        random.shuffle(train)
        running = 0.0
        for index, row in enumerate(train, 1):
            scores = model(**encode(tokenizer, row, args.length)).logits.squeeze(-1)
            # Le passage pertinent doit dépasser les trompeurs de SA question (perte contrastive par groupe).
            loss = cross_entropy(scores[None], torch.zeros(1, dtype=torch.long))
            (loss / args.accumulate).backward()
            running += float(loss)
            if index % args.accumulate == 0 or index == len(train):
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                optimizer.step()
                schedule.step()
                optimizer.zero_grad()
            if index % 100 == 0:
                print(f"  époque {epoch}, {index}/{len(train)}, perte {running / index:.3f}, "
                      f"{time.time() - started:.0f} s", flush=True)  # fmt: skip
        mrr, loss_value = validate(model, tokenizer, held, args.length)
        history.append({"epoque": epoch, "mrr": mrr, "perte": loss_value, "perte_train": running / len(train)})
        print(f"époque {epoch} : MRR {mrr:.3f}, perte {loss_value:.3f}", flush=True)
        if best is None or loss_value < best:
            best = loss_value
            model.save_pretrained(adapter)

    # Fusion : (alpha / r)·B·A est ajouté à W, l'inférence ne coûte rien de plus.
    from peft import PeftModel

    base = AutoModelForSequenceClassification.from_pretrained(source, num_labels=1, dtype=torch.float32)
    merged = PeftModel.from_pretrained(base, adapter).merge_and_unload().eval()
    export(merged, tokenizer, held[:4], target, args.length)
    report = {"parametres": vars(args), "appris": trainable, "total": total, "historique": history,
              "secondes": round(time.time() - started)}  # fmt: skip
    (DATA / "evaluation").mkdir(exist_ok=True)
    (DATA / "evaluation/finetuning.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def export(model, tokenizer, rows: list[dict], target: Path, length: int) -> None:
    import onnxruntime as ort
    from onnxruntime.quantization import QuantType, quantize_dynamic

    target.mkdir(parents=True, exist_ok=True)
    full, sample = target / "complet.onnx", encode(tokenizer, rows[0], length)
    names = ("input_ids", "attention_mask")
    model.config.return_dict = False
    torch.onnx.export(
        model, tuple(sample[n] for n in names), str(full), input_names=list(names), output_names=["logits"],
        dynamic_axes={**{n: {0: "lot", 1: "longueur"} for n in names}, "logits": {0: "lot"}},
        opset_version=17, dynamo=False,
    )  # fmt: skip
    quantize_dynamic(str(full), str(target / "model.onnx"), weight_type=QuantType.QInt8, per_channel=True)
    shutil.copy(DATA / "models/reranker/tokenizer.json", target / "tokenizer.json")
    session = ort.InferenceSession(str(target / "model.onnx"), providers=["CPUExecutionProvider"])
    same = 0
    for row in rows:
        batch = encode(tokenizer, row, length)
        with torch.no_grad():
            exact = model(**{n: batch[n] for n in names})[0].numpy().ravel()
        small = session.run(None, {n: batch[n].numpy() for n in names})[0].ravel()
        same += int(np.argmax(exact) == np.argmax(small))
        print(f"écart moyen après quantification : {np.abs(exact - small).mean():.3f}")
    full.unlink()
    print(f"premier passage identique : {same}/{len(rows)}. Modèle : {target / 'model.onnx'}")


if __name__ == "__main__":
    main()

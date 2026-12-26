"""Envoie dans MLflow les évaluations déjà faites, sans les relancer. À lancer une seule fois.

MAINTIDOC_MLFLOW_URI=http://127.0.0.1:5000 uv run python scripts/suivi_mlflow.py
"""

import json

from maintidoc.config import get_settings
from maintidoc.evaluation.run import _log_mlflow

settings = get_settings()
if not settings.mlflow_uri:
    raise SystemExit("MAINTIDOC_MLFLOW_URI est vide.")
for path in sorted((settings.data_dir / "evaluation").glob("*.json")):
    report = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(report, dict) and "date" in report:  # les autres fichiers ne sont pas des rapports
        _log_mlflow(settings, path.stem, report, path)
        print(path.stem)

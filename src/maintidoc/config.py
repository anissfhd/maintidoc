"""Configuration centralisée, lue depuis l'environnement ou le fichier .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class ConfigurationError(RuntimeError):
    """Un réglage obligatoire manque ou n'est pas acceptable."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="MAINTIDOC_", extra="ignore", env_file_encoding="utf-8"
    )

    # --- Emplacements -------------------------------------------------------
    data_dir: Path = Path("data")

    # --- Secrets (générés par « maintidoc init ») ----------------------------
    jwt_secret: SecretStr = SecretStr("")
    approval_secret: SecretStr = SecretStr("")
    mcp_service_token: SecretStr = SecretStr("")
    bot_service_key: SecretStr = SecretStr("")
    token_minutes: int = 480

    # --- Modèle de langage ---------------------------------------------------
    llm_provider: Literal["ollama", "groq", "extractif"] = "ollama"
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3-vl:2b-instruct"
    groq_model: str = "llama-3.3-70b-versatile"
    groq_api_key: SecretStr = SecretStr("")
    llm_context: int = 4096
    llm_max_tokens: int = 380
    llm_timeout: float = 240.0

    # --- Recherche -----------------------------------------------------------
    qdrant_url: str = ""  # vide : moteur Qdrant embarqué dans data/qdrant
    qdrant_api_key: SecretStr = SecretStr("")
    onnx_threads: int = 4
    # « reranker_adapte » : version LoRA. Son gain n'est pas significatif sur le test et elle est plus lente.
    reranker: Literal["reranker", "reranker_adapte"] = "reranker"
    top_candidates: int = 24
    top_evidence: int = 5
    # Score du reranker (sigmoïde) sous lequel une preuve est jugée insuffisante.
    min_rerank_score: float = 0.05
    # Score sous lequel une phrase rédigée n'est pas jugée soutenue par la preuve qu'elle cite
    # (calibré par « maintidoc eval soutien »).
    min_support_score: float = 0.1
    max_rewrites: int = 1
    max_regenerations: int = 1

    # --- Services ------------------------------------------------------------
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    api_url: str = "http://127.0.0.1:8000"
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8765
    mcp_url: str = "http://127.0.0.1:8765/mcp"
    rate_limit_per_minute: int = 20

    # --- Telegram ------------------------------------------------------------
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_base_url: str = "https://api.telegram.org/bot"
    telegram_file_url: str = "https://api.telegram.org/file/bot"

    # --- Suivi des expériences ----------------------------------------------
    mlflow_uri: str = ""

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def models_dir(self) -> Path:
        return self.data_dir / "models"

    @property
    def pages_dir(self) -> Path:
        return self.data_dir / "pages"

    @property
    def figures_dir(self) -> Path:
        return self.data_dir / "figures"

    @property
    def app_db(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def maintenance_db(self) -> Path:
        return self.data_dir / "maintenance.db"

    @property
    def checkpoints_db(self) -> Path:
        return self.data_dir / "checkpoints.db"

    def require_secret(self, name: str) -> str:
        """Refuse de démarrer avec un secret absent ou trop court."""
        value = getattr(self, name).get_secret_value()
        if len(value) < 32:
            raise ConfigurationError(
                f"MAINTIDOC_{name.upper()} est absent ou trop court. Lancez « uv run python -m maintidoc init »."
            )
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()

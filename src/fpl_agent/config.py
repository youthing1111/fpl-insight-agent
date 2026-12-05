"""Runtime configuration, loaded from environment variables / `.env`."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FPL_", env_file=".env", extra="ignore")

    data_dir: Path = Path("data")

    # Local models (Ollama, running natively for Metal acceleration)
    ollama_base_url: str = "http://localhost:11434"
    ollama_autostart: bool = True  # run `ollama serve` when it isn't up
    # Idle seconds before a server we started is stopped (and models are unloaded). A cold
    # qwen3:8b load takes ~30s on 16GB, so this should outlast a pause between questions.
    ollama_idle_seconds: int = 900
    llm_model: str = "qwen3:8b"  # ADR 0009; qwen3:4b-instruct is lighter but mislabels
    vision_model: str = "qwen2.5vl:7b"
    # M4: PL-hosted press conferences transcribed at ingest (mlx-whisper); "" turns it off.
    whisper_model: str = "mlx-community/whisper-large-v3-turbo"
    presser_max_videos: int = 2  # per club per ingest, newest first
    embed_model: str = "qwen3-embedding:0.6b"
    llm_temperature: float = 0.0
    llm_num_ctx: int = 8192  # context window for answers (retrieved chunks + FPL notes)
    llm_think: bool = False  # qwen3 thinking: best labels, but ~7x slower per call
    llm_timeout: float = 300.0
    retrieve_k: int = 6  # excerpts per agent `retrieve` call (not the model's choice)
    # Cross-encoder reranker (ADR 0010, ONNX on CPU via fastembed); "" turns it off.
    rerank_model: str = "Xenova/ms-marco-MiniLM-L-12-v2"
    # Ingest drops a PL article retelling a club article (ADR 0016): chunk-embedding
    # similarity at least this, published within this many hours of each other.
    rewrite_similarity: float = 0.82
    rewrite_window_hours: int = 48
    rerank_pool: int = 20  # fused candidates the reranker scores before the cut to k

    # Agent limits (agent/limits.py). A question is ~10-15k tokens, so 200k is ~15 questions.
    agent_question_seconds: float = 90.0
    agent_tool_calls: int = 6  # per question
    agent_session_tokens: int = 200_000
    # The agent's `ingest` tool: fetch a club's news mid-chat once a press-conference day has
    # ended since its last ingest. The eval runner never offers it (same data every run).
    agent_ingest: bool = True

    # Sources
    fpl_api_base: str = "https://fantasy.premierleague.com/api"
    default_club: str = "CHE"  # FPL team short_name
    lookback_days: int = 7
    # Re-sync bootstrap-static when older: transfers, departures and FPL status notes.
    roster_ttl_hours: int = 6

    # HTTP politeness
    http_timeout: float = 20.0
    user_agent: str = "fpl-insight-agent/0.1 (personal, non-commercial research)"

    # Tracing (self-hosted Langfuse; optional). Standard Langfuse env names, no prefix.
    langfuse_host: str | None = Field(default=None, validation_alias="LANGFUSE_HOST")
    langfuse_public_key: str | None = Field(default=None, validation_alias="LANGFUSE_PUBLIC_KEY")
    langfuse_secret_key: str | None = Field(default=None, validation_alias="LANGFUSE_SECRET_KEY")

    @property
    def model_cache(self) -> Path:
        return self.data_dir / "models"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "fpl.db"


@lru_cache
def get_settings() -> Settings:
    return Settings()

import os
from dataclasses import dataclass

from cogs._gas_config import get_gas_config


@dataclass(frozen=True)
class FRCAskConfig:
    model: str = "gemini-3.5-flash-lite"
    models: tuple[str, ...] = ("gemini-3.5-flash-lite",)
    embedding_model: str = "gemini-embedding-2"
    embedding_models: tuple[str, ...] = ("gemini-embedding-2", "gemini-embedding-001")
    embedding_enabled: bool = False
    semantic_min_score: float = 0.45
    enabled: bool = False
    max_user_hour: int = 10
    max_user_day: int = 30
    max_global_minute: int = 12
    max_global_hour: int = 300
    max_global_day: int = 450
    cache_hours: int = 24
    max_context_chunks: int = 16
    max_context_chars: int = 30_000
    max_tpm_estimate: int = 200_000
    timeout_seconds: int = 30


def _parse_snowflake(name: str, value: str) -> int:
    value = value.strip()
    if not value.isascii() or not value.isdecimal():
        raise RuntimeError(f"{name} must be a positive Discord ID")

    try:
        snowflake = int(value)
    except ValueError as error:
        raise RuntimeError(
            f"{name} must be a positive Discord ID"
        ) from error
    if not 0 < snowflake < 2**64:
        raise RuntimeError(f"{name} must be a positive Discord ID")
    return snowflake


def required_snowflake(name: str) -> int:
    configured_value = get_gas_config(name)
    if not isinstance(configured_value, str):
        raise RuntimeError(f"{name} must contain exactly one Discord ID")
    value = configured_value
    return _parse_snowflake(name, value)


def required_bootstrap_owner_id() -> int:
    value = os.getenv("GAS_BOOTSTRAP_OWNER_ID")
    if value is None or not value.strip():
        raise RuntimeError(
            "Missing required GAS_BOOTSTRAP_OWNER_ID in the .env file"
        )
    return _parse_snowflake("GAS_BOOTSTRAP_OWNER_ID", value)


def required_snowflake_list(name: str) -> tuple[int, ...]:
    configured_value = get_gas_config(name)
    entries = (
        configured_value
        if isinstance(configured_value, tuple)
        else (configured_value,)
    )
    return tuple(_parse_snowflake(name, entry) for entry in entries)


def _optional_gas_int(
    name: str,
    default: int,
    *,
    minimum: int = 1,
    maximum: int = 1_000_000,
) -> int:
    try:
        configured_value = get_gas_config(name)
    except RuntimeError:
        return default
    if not isinstance(configured_value, str):
        raise RuntimeError(f"{name} must contain exactly one integer")
    value = configured_value.strip()
    if not value.isascii() or not value.isdecimal():
        raise RuntimeError(f"{name} must be a positive integer")
    parsed = int(value)
    if not minimum <= parsed <= maximum:
        raise RuntimeError(
            f"{name} must be between {minimum} and {maximum}"
        )
    return parsed


def _optional_gas_bool(name: str, default: bool) -> bool:
    try:
        configured_value = get_gas_config(name)
    except RuntimeError:
        return default
    if not isinstance(configured_value, str):
        raise RuntimeError(f"{name} must contain exactly one boolean")
    value = configured_value.strip().casefold()
    if value in {"true", "1", "yes", "on", "enabled"}:
        return True
    if value in {"false", "0", "no", "off", "disabled"}:
        return False
    raise RuntimeError(
        f"{name} must be a boolean: true/false, 1/0, yes/no, on/off"
    )


def get_frc_ask_config() -> FRCAskConfig:
    try:
        model_config = get_gas_config("FRC_ASK_MODEL")
    except RuntimeError:
        model_config = "gemini-3.5-flash-lite"

    if isinstance(model_config, tuple):
        models = tuple(
            dict.fromkeys(
                model.strip()
                for model in model_config
                if model.strip()
            )
        )
    elif isinstance(model_config, str) and model_config.strip():
        models = tuple(
            dict.fromkeys(
                model.strip()
                for model in model_config.split(",")
                if model.strip()
            )
        )
    else:
        raise RuntimeError("FRC_ASK_MODEL must contain at least one model name")
    if not models:
        raise RuntimeError("FRC_ASK_MODEL must contain at least one model name")

    try:
        embedding_model_config = get_gas_config(
            "FRC_ASK_EMBEDDING_MODEL"
        )
    except RuntimeError:
        embedding_models = (
            "gemini-embedding-2",
            "gemini-embedding-001",
        )
    else:
        if isinstance(embedding_model_config, tuple):
            embedding_models = tuple(
                dict.fromkeys(
                    model.strip()
                    for model in embedding_model_config
                    if model.strip()
                )
            )
        elif isinstance(embedding_model_config, str):
            embedding_models = tuple(
                dict.fromkeys(
                    model.strip()
                    for model in embedding_model_config.split(",")
                    if model.strip()
                )
            )
        else:
            raise RuntimeError(
                "FRC_ASK_EMBEDDING_MODEL must contain at least one model name"
            )
        if not embedding_models:
            raise RuntimeError(
                "FRC_ASK_EMBEDDING_MODEL must contain at least one model name"
            )
    embedding_model = embedding_models[0]

    try:
        semantic_min_score_config = get_gas_config(
            "FRC_ASK_SEMANTIC_MIN_SCORE"
        )
    except RuntimeError:
        semantic_min_score = 0.45
    else:
        if not isinstance(semantic_min_score_config, str):
            raise RuntimeError(
                "FRC_ASK_SEMANTIC_MIN_SCORE must contain exactly one number"
            )
        try:
            semantic_min_score = float(
                semantic_min_score_config.strip()
            )
        except ValueError as error:
            raise RuntimeError(
                "FRC_ASK_SEMANTIC_MIN_SCORE must be between 0 and 1"
            ) from error
        if not 0 <= semantic_min_score <= 1:
            raise RuntimeError(
                "FRC_ASK_SEMANTIC_MIN_SCORE must be between 0 and 1"
            )

    return FRCAskConfig(
        model=models[0],
        models=models,
        embedding_model=embedding_model,
        embedding_models=embedding_models,
        embedding_enabled=_optional_gas_bool(
            "FRC_ASK_EMBEDDING_ENABLED",
            False,
        ),
        semantic_min_score=semantic_min_score,
        enabled=_optional_gas_bool("FRC_ASK_ENABLED", False),
        max_user_hour=_optional_gas_int(
            "FRC_ASK_MAX_USER_HOUR",
            10,
        ),
        max_user_day=_optional_gas_int(
            "FRC_ASK_MAX_USER_DAY",
            30,
        ),
        max_global_minute=_optional_gas_int(
            "FRC_ASK_MAX_GLOBAL_MINUTE",
            12,
            maximum=15,
        ),
        max_global_hour=_optional_gas_int(
            "FRC_ASK_MAX_GLOBAL_HOUR",
            300,
        ),
        max_global_day=_optional_gas_int(
            "FRC_ASK_MAX_GLOBAL_DAY",
            450,
            maximum=500,
        ),
        cache_hours=_optional_gas_int(
            "FRC_ASK_CACHE_HOURS",
            24,
            maximum=24 * 7,
        ),
        max_context_chunks=_optional_gas_int(
            "FRC_ASK_MAX_CONTEXT_CHUNKS",
            16,
            maximum=30,
        ),
        max_context_chars=_optional_gas_int(
            "FRC_ASK_MAX_CONTEXT_CHARS",
            30_000,
            minimum=5_000,
            maximum=100_000,
        ),
        max_tpm_estimate=_optional_gas_int(
            "FRC_ASK_MAX_TPM_ESTIMATE",
            200_000,
            maximum=250_000,
        ),
        timeout_seconds=_optional_gas_int(
            "FRC_ASK_TIMEOUT_SECONDS",
            30,
            maximum=300,
        ),
    )

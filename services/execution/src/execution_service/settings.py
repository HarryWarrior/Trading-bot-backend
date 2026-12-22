from pydantic import AliasChoices, Field, SecretStr, field_validator

from trading_shared.settings import BaseServiceSettings

MIN_SECRET_LENGTH = 32


class ExecutionSettings(BaseServiceSettings):
    service_name: str = "execution"
    mongodb_url: str = Field(
        default="mongodb://localhost:27017",
        validation_alias=AliasChoices("MONGO_URL", "MONGODB_URL", "mongodb_url"),
    )
    database_name: str = Field(
        default="execution_db",
        validation_alias=AliasChoices("MONGO_DB", "DATABASE_NAME", "database_name"),
    )
    jwt_secret_key: SecretStr
    ingest_service_key: SecretStr
    strategies_url: str = "http://localhost:8006"
    backtester_url: str = "http://localhost:8007"
    journal_url: str = "http://localhost:8002"
    mt5_bridge_url: str = "http://localhost:8005"
    http_timeout_seconds: float = Field(default=10.0, gt=0)
    max_quote_stale_seconds: int = Field(default=300, gt=0)
    runner_enabled: bool = True
    runner_tick_seconds: float = Field(default=10.0, gt=0)
    cors_origins: list[str] = ["http://localhost:3000"]
    audit_url: str | None = None
    audit_service_key: SecretStr | None = None

    @field_validator("jwt_secret_key")
    @classmethod
    def _validate_jwt_length(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < MIN_SECRET_LENGTH:
            raise ValueError(f"JWT_SECRET_KEY must be at least {MIN_SECRET_LENGTH} characters long")
        return value

    @field_validator("ingest_service_key")
    @classmethod
    def _validate_service_key_length(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < MIN_SECRET_LENGTH:
            raise ValueError(
                f"INGEST_SERVICE_KEY must be at least {MIN_SECRET_LENGTH} characters long"
            )
        return value

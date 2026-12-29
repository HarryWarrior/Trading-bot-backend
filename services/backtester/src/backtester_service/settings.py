from pydantic import AliasChoices, Field, SecretStr, field_validator

from trading_shared.settings import BaseServiceSettings

MIN_SECRET_LENGTH = 32


class BacktesterSettings(BaseServiceSettings):
    service_name: str = "backtester"
    mongodb_url: str = Field(
        default="mongodb://localhost:27017",
        validation_alias=AliasChoices("MONGO_URL", "MONGODB_URL", "mongodb_url"),
    )
    database_name: str = Field(
        default="backtester_db",
        validation_alias=AliasChoices("MONGO_DB", "DATABASE_NAME", "database_name"),
    )
    jwt_secret_key: SecretStr
    ingest_service_key: SecretStr
    strategies_url: str = "http://localhost:8006"
    mt5_bridge_url: str = "http://localhost:8005"
    http_timeout_seconds: float = Field(default=15.0, gt=0)
    batch_max_concurrency: int = Field(default=2, ge=1, le=4)
    cors_origins: list[str] = ["http://localhost:3000"]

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

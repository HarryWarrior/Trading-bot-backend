"""Settings for the audit service."""

from pydantic import AliasChoices, Field, SecretStr, field_validator

from trading_shared.settings import BaseServiceSettings

MIN_SECRET_LENGTH = 32


class AuditSettings(BaseServiceSettings):
    service_name: str = "audit"
    mongodb_url: str = Field(
        default="mongodb://localhost:27017",
        validation_alias=AliasChoices("MONGO_URL", "MONGODB_URL", "mongodb_url"),
    )
    database_name: str = Field(
        default="audit_db",
        validation_alias=AliasChoices("MONGO_DB", "DATABASE_NAME", "database_name"),
    )
    jwt_secret_key: SecretStr
    audit_service_key: SecretStr
    audit_retention_days: int = Field(default=365, ge=1)
    cors_origins: list[str] = ["http://localhost:3000"]

    @field_validator("jwt_secret_key")
    @classmethod
    def _validate_jwt_length(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < MIN_SECRET_LENGTH:
            raise ValueError(f"JWT_SECRET_KEY must be at least {MIN_SECRET_LENGTH} characters long")
        return value

    @field_validator("audit_service_key")
    @classmethod
    def _validate_audit_key_length(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < MIN_SECRET_LENGTH:
            raise ValueError(
                f"AUDIT_SERVICE_KEY must be at least {MIN_SECRET_LENGTH} characters long"
            )
        return value

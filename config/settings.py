from pydantic_settings import BaseSettings
from functools import lru_cache


class Settings(BaseSettings):
    # Anthropic
    anthropic_api_key: str

    # Twilio
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_phone_number: str = ""
    tenant_shield_phone: str = ""

    # SendGrid
    sendgrid_api_key: str = ""
    from_email: str = "tenantshield@sjtenantshield.org"
    from_name: str = "SJ Tenant Shield"

    # Database
    database_url: str = "postgresql+asyncpg://postgres:password@localhost:5432/tenant_shield"

    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # ChromaDB
    chroma_host: str = "localhost"
    chroma_port: int = 8000
    chroma_collection: str = "tenant_cases"

    # App
    app_env: str = "development"
    secret_key: str = "dev-secret"
    api_host: str = "0.0.0.0"
    api_port: int = 8080

    # External
    sj_open_data_token: str = ""
    ca_courts_selfhelp_url: str = "https://selfhelp.courts.ca.gov"

    # Agency emails
    bay_area_legal_aid_email: str = "intake@baylegal.org"
    sj_housing_dept_email: str = "housing@sanjoseca.gov"
    sj_mediation_email: str = "mediation@sanjoseca.gov"
    svdp_email: str = "help@svdpsc.org"

    # Claude models
    orchestrator_model: str = "claude-opus-4-7"
    agent_model: str = "claude-sonnet-4-6"

    class Config:
        env_file = ".env"
        extra = "ignore"


@lru_cache
def get_settings() -> Settings:
    return Settings()

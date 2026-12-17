from pydantic_settings import BaseSettings
from pydantic import Field, field_validator


class Settings(BaseSettings):
    """
    Centralized application settings.
    Automatically loads values from .env
    """

    APP_NAME: str = "CloudDash Multi-Agent Support System"
    APP_VERSION: str = "1.0.0"

    GROQ_API_KEY: str = Field(...)
    GROQ_MODEL: str = "openai/gpt-oss-20b"

    LANGCHAIN_API_KEY: str | None = None
    LANGCHAIN_TRACING_V2: bool = False
    LANGCHAIN_PROJECT: str = "CloudDash-MultiAgent-System"

    LOG_LEVEL: str = "INFO"

    HF_TOKEN: str | None = None

    VECTOR_DB_DIR: str = "./chroma_db"

    # Empty strings arrive easily when a .env template is copied
    # into Streamlit Cloud secrets verbatim; treat them as unset
    # instead of failing bool/str validation on optional fields.
    @field_validator(
        "LANGCHAIN_API_KEY", "HF_TOKEN", mode="before"
    )
    @classmethod
    def _empty_optional_to_none(cls, value):
        return None if value == "" else value

    @field_validator("LANGCHAIN_TRACING_V2", mode="before")
    @classmethod
    def _empty_bool_to_default(cls, value):
        return False if value == "" else value

    @field_validator(
        "GROQ_MODEL", "LANGCHAIN_PROJECT", mode="before"
    )
    @classmethod
    def _empty_str_to_default(cls, value, info):
        if value == "":
            if info.field_name == "GROQ_MODEL":
                return "openai/gpt-oss-20b"
            return "CloudDash-MultiAgent-System"
        return value

    @field_validator("GROQ_API_KEY", mode="after")
    @classmethod
    def _groq_key_not_empty(cls, value):
        if not value or not str(value).strip():
            raise ValueError(
                "GROQ_API_KEY is empty. Set it in .env locally "
                "or as a top-level Streamlit Cloud secret: "
                'GROQ_API_KEY = "gsk_..."'
            )
        return value

    class Config:
        env_file = ".env"
        extra = "ignore"


settings = Settings()
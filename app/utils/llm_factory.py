from langchain_groq import ChatGroq

from app.utils.config_loader import settings


def get_llm(
    temperature: float = 0.2,
):

    return ChatGroq(
        model=settings.GROQ_MODEL,
        temperature=temperature,
        groq_api_key=settings.GROQ_API_KEY,
    )

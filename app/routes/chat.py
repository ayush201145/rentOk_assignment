"""OpenAI-inspired non-streaming chat completion endpoint."""

from fastapi import APIRouter, Depends, Request

from app.config import Settings
from app.dependencies import (
    AuthenticatedKey,
    get_app_settings,
    get_provider,
    get_session_factory,
    require_virtual_key_async,
)
from app.providers.base import LLMProvider
from app.schemas import ChatCompletionRequest, ChatCompletionResponse
from app.services.gateway import process_chat_completion

router = APIRouter(prefix="/v1", tags=["chat"])


@router.post("/chat/completions", response_model=ChatCompletionResponse)
async def create_chat_completion(
    request: Request,
    payload: ChatCompletionRequest,
    auth_key: AuthenticatedKey = Depends(require_virtual_key_async),
    settings: Settings = Depends(get_app_settings),
    session_factory=Depends(get_session_factory),
    provider: LLMProvider = Depends(get_provider),
) -> ChatCompletionResponse:
    """Proxy a non-streaming chat completion request to Gemini with atomic budget enforcement."""
    request_id = request.state.request_id
    return await process_chat_completion(
        payload=payload,
        key_id=auth_key.id,
        request_id=request_id,
        settings=settings,
        session_factory=session_factory,
        provider=provider,
        provider_semaphore=request.app.state.provider_semaphore,
    )

import asyncio
from contextlib import asynccontextmanager
from collections.abc import AsyncGenerator

from fastapi import FastAPI, HTTPException, Request, Depends
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
import uvicorn
import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.routers.internal.onboarding import onboarding_router
from app.routers.webhook.yookassa import yookassa_router
from app.redis.connection import get_redis_client
from app.redis.event_worker import start_outbox_publisher
from app.redis.events import OnboardingEventPublisher
from app.workers import (
    run_expired_account_worker,
    run_expiring_subscription_worker,
    run_unpaid_account_cleanup_worker,
)
from app.exceptions.custom_exceptions import OnboardingAPIError
from app.exceptions.payment_exceptions import YooKassaError
from app.db.session import engine, get_session, initialize_sqlite_database
from app.config.onboarding_config import config
from app.utils.logger import logger


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    await initialize_sqlite_database()
    redis = get_redis_client()
    publisher = OnboardingEventPublisher()
    background_tasks = [
        asyncio.create_task(
            start_outbox_publisher(publisher),
            name="outbox-publisher",
        ),
        asyncio.create_task(
            run_expired_account_worker(),
            name="expired-account-worker",
        ),
        asyncio.create_task(
            run_expiring_subscription_worker(),
            name="expiring-subscription-worker",
        ),
        asyncio.create_task(
            run_unpaid_account_cleanup_worker(),
            name="unpaid-account-cleanup-worker",
        ),
    ]
    try:
        yield
    finally:
        for task in background_tasks:
            task.cancel()
        results = await asyncio.gather(*background_tasks, return_exceptions=True)
        for task, result in zip(background_tasks, results):
            if isinstance(result, Exception) and not isinstance(
                result, asyncio.CancelledError
            ):
                logger.error("Background task %s stopped: %s", task.get_name(), result)
        try:
            await redis.aclose()
        finally:
            await engine.dispose()


app = FastAPI(
    title="Billing Service API",
    version="1.0.0",
    lifespan=lifespan,
)

app.include_router(onboarding_router)
app.include_router(yookassa_router)


# ==================== Health Check ====================

@app.get("/health", tags=["Health"])
async def health_check(session: AsyncSession = Depends(get_session)):
    """
    Health check endpoint для проверки работоспособности сервиса
    
    Проверяет доступность:
    - PostgreSQL
    - Redis
    - Backend API
    - Gateway API
    
    Returns:
        dict: Статус сервиса, версия и статус зависимостей
    """
    checks = {
        "status": "healthy",
        "service": "Billing Service",
        "version": "1.0.0",
        "dependencies": {}
    }
    
    # Проверка PostgreSQL
    try:
        await session.execute(text("SELECT 1"))
        checks["dependencies"]["database"] = "ok"
    except Exception as e:
        checks["dependencies"]["database"] = f"error: {str(e)}"
        checks["status"] = "unhealthy"
    
    # Проверка Redis
    try:
        redis = get_redis_client()
        await redis.ping()
        checks["dependencies"]["redis"] = "ok"
    except Exception as e:
        checks["dependencies"]["redis"] = f"error: {str(e)}"
        checks["status"] = "unhealthy"
    
    # Проверка Backend API
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(f"{config.backend_base_url}/health")
            if response.status_code == 200:
                checks["dependencies"]["backend"] = "ok"
            else:
                checks["dependencies"]["backend"] = f"status: {response.status_code}"
                checks["status"] = "degraded"
    except Exception as e:
        checks["dependencies"]["backend"] = f"error: {str(e)}"
        checks["status"] = "degraded"
    
    # Проверка Gateway API
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(f"{config.gateway_base_url}/health")
            if response.status_code == 200:
                checks["dependencies"]["gateway"] = "ok"
            else:
                checks["dependencies"]["gateway"] = f"status: {response.status_code}"
                checks["status"] = "degraded"
    except Exception as e:
        checks["dependencies"]["gateway"] = f"error: {str(e)}"
        checks["status"] = "degraded"
    
    return checks


# ==================== Exception Handlers ====================

def _error_response(*, status_code: int, error_code: str, message: str, details=None) -> JSONResponse:
    """Формирование единого формата ответа при ошибке"""
    content = {"error": error_code, "message": message}
    if details is not None:
        content["details"] = details
    return JSONResponse(status_code=status_code, content=content)


@app.exception_handler(OnboardingAPIError)
async def handle_onboarding_error(request: Request, exc: OnboardingAPIError) -> JSONResponse:
    """Обработчик кастомных ошибок Onboarding API"""
    return _error_response(
        status_code=exc.status_code,
        error_code=exc.error_code,
        message=exc.message,
        details=exc.details,
    )


@app.exception_handler(YooKassaError)
async def handle_yookassa_error(request: Request, exc: YooKassaError) -> JSONResponse:
    """Обработчик ошибок YooKassa"""
    # YooKassaError имеет подклассы с разными status_code
    status_code = getattr(exc, 'status_code', 502)
    error_code = exc.__class__.__name__.replace('Error', '').lower()
    
    return _error_response(
        status_code=status_code,
        error_code=error_code,
        message=str(exc),
        details=getattr(exc, 'response', None),
    )


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Обработчик ошибок валидации Pydantic (422)"""
    return _error_response(
        status_code=422,
        error_code="validation_error",
        message="Request validation failed",
        details=jsonable_encoder(exc.errors()),
    )


@app.exception_handler(HTTPException)
async def handle_http_error(request: Request, exc: HTTPException) -> JSONResponse:
    """Обработчик стандартных HTTP ошибок FastAPI"""
    return _error_response(
        status_code=exc.status_code,
        error_code="http_error",
        message=str(exc.detail),
    )


@app.exception_handler(Exception)
async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    """Fallback обработчик для непредвиденных ошибок (500)"""
    # TODO: Логирование в production
    return _error_response(
        status_code=500,
        error_code="internal_server_error",
        message="Internal server error",
    )


if __name__ == "__main__":
  uvicorn.run("app.routers.main:app", port=8004, reload=True)
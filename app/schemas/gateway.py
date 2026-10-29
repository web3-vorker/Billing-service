"""Схемы для взаимодействия с Telegram Gateway"""
from typing import Optional
from pydantic import BaseModel, Field


# Request для регистрации бота
class RegisterBotRequest(BaseModel):
    bot_token: str = Field(..., description="Telegram Bot Token")
    api_key: str = Field(..., description="API Key для бота (от Business)")
    owner_tg_id: int = Field(..., description="Telegram ID владельца бизнеса")
    timezone_offset_hours: Optional[int] = Field(None, description="Часовой пояс бизнеса (UTC offset)")


# Response от Gateway при регистрации
class RegisterBotResponse(BaseModel):
    bot_tg_id: int = Field(..., description="Telegram bot ID")
    bot_username: str | None = Field(
        None,
        description="Telegram bot username without the @ prefix",
    )
    runtime_started: bool = Field(..., description="Успешно ли запущен runtime")
    runtime_error: Optional[str] = Field(None, description="Ошибка запуска runtime")


# Request для активации бота
class ActivateBotRequest(BaseModel):
    bot_token: str = Field(default=None, description="Telegram Bot Token")
    bot_tg_id: int = Field(default=None, description="Telegram Bot ID")


# Response активации бота
class ActivateBotResponse(BaseModel):
    success: bool = Field(..., description="Успешна ли активация")
    message: str = Field(..., description="Сообщение о результате")


# Request для деактивации бота
class DeactivateBotRequest(BaseModel):
    bot_token: str | None = Field(default=None, description="Telegram Bot Token")
    bot_tg_id: int | None = Field(default=None, description="Telegram Bot ID")


# Response деактивации бота
class DeactivateBotResponse(BaseModel):
    success: bool = Field(..., description="Успешна ли деактивация")
    message: str = Field(..., description="Сообщение о результате")

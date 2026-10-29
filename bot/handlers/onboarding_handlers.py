"""Пользовательский Telegram flow подключения бизнеса."""

import html
import logging
import os
import base64
import binascii
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from uuid import UUID, NAMESPACE_URL, uuid4, uuid5
from collections import defaultdict

from aiogram import Bot, F, Router
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramUnauthorizedError,
)
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.token import TokenValidationError

from bot.activation_messages import activation_failure_message
from bot.keyboards.onboarding_keyboards import (
    get_cancel_keyboard,
    get_cancel_confirmation_keyboard,
    get_back_cancel_keyboard,
    get_confirmation_keyboard,
    get_payment_keyboard,
    get_retry_payment_keyboard,
    get_retry_activation_keyboard,
    get_cancelled_payment_keyboard,
    get_cancel_session_confirmation_keyboard,
    get_main_menu_keyboard,
    get_business_accounts_keyboard,
    get_business_account_keyboard,
    get_business_payment_accounts_keyboard,
    get_business_list_keyboard,
    get_section_back_keyboard,
    get_payment_history_keyboard,
    get_renewal_payment_keyboard,
    get_retry_renewal_keyboard,
    get_support_keyboard,
    get_plan_keyboard,
    get_time_hour_keyboard,
    get_time_minute_keyboard,
    get_weekend_days_keyboard,
    format_plan_price,
    WEEKDAY_NAMES,
)
from bot.states.onboarding_states import OnboardingStates
from bot.utils.onboarding_api import OnboardingAPIError, onboarding_api


logger = logging.getLogger(__name__)
router = Router()

TOTAL_STEPS = 8
PAYMENT_HISTORY_PAGE_SIZE = 5
PAYMENT_HISTORY_CACHE_KEY = "cabinet_payment_history"
STEP_TITLES = {
    1: "Название бизнеса",
    2: "Начало рабочего дня",
    3: "Конец рабочего дня",
    4: "Выходные дни",
    5: "Тариф",
    6: "Подтверждение",
    7: "Telegram-бот",
    8: "Оплата",
}


def _step(n: int) -> str:
    """Заголовок прогресса шага, например «Шаг 3 из 8 · Конец рабочего дня»."""
    return f"<b>Шаг {n} из {TOTAL_STEPS} · {STEP_TITLES[n]}</b>"


def _time_hour_prompt(target: str, data: dict) -> tuple[str, InlineKeyboardMarkup]:
    if target == "start":
        return (
            f"{_step(2)}\n🕐 Выберите час начала рабочего дня:",
            get_time_hour_keyboard("start"),
        )

    start = data.get("working_hours_start", "09:00")
    start_hour = int(start[:2])
    first_allowed_hour = start_hour + (1 if int(start[3:]) == 45 else 0)
    return (
        f"🕐 Начало дня: <b>{start}</b>\n\n"
        f"{_step(3)}\nВыберите час окончания:",
        get_time_hour_keyboard("end", first_allowed_hour=first_allowed_hour),
    )


def _weekend_prompt(data: dict) -> tuple[str, InlineKeyboardMarkup]:
    start = data.get("working_hours_start", "09:00")
    end = data.get("working_hours_end", "18:00")
    selected_days = data.get("weekend_days", [])
    return (
        f"🕐 Рабочий день: <b>{start}–{end}</b>\n\n"
        f"{_step(4)}\n"
        "📅 Выберите дни, когда бизнес не работает.\n"
        "Можно отметить несколько дней или выбрать «Нет выходных».",
        get_weekend_days_keyboard(selected_days),
    )


async def _plan_prompt(
    state: FSMContext,
) -> tuple[str, InlineKeyboardMarkup]:
    payload = await onboarding_api.get_plans()
    raw_plans = payload.get("plans")
    if not isinstance(raw_plans, list) or not raw_plans:
        raise OnboardingAPIError("Onboarding API returned no active plans")

    plans: list[dict[str, str]] = []
    for raw_plan in raw_plans:
        if not isinstance(raw_plan, dict):
            raise OnboardingAPIError("Onboarding API returned an invalid plan")
        try:
            plan_id = str(UUID(str(raw_plan["id"])))
            code = raw_plan["code"]
            name = raw_plan["name"]
            amount = Decimal(str(raw_plan["price"]))
            currency = raw_plan["currency"]
        except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
            raise OnboardingAPIError(
                "Onboarding API returned an invalid plan"
            ) from exc
        if (
            not isinstance(code, str)
            or not code
            or not isinstance(name, str)
            or not name
            or not isinstance(currency, str)
            or not currency
            or not amount.is_finite()
            or amount < 0
        ):
            raise OnboardingAPIError("Onboarding API returned an invalid plan")
        plans.append(
            {
                "id": plan_id,
                "code": code,
                "name": name,
                "price": str(amount),
                "currency": currency,
            }
        )

    await state.update_data(available_plans=plans)
    return (
        f"{_step(5)}\n💳 <b>Выберите тариф</b>\n\n"
        "Доступные тарифы и цены:",
        get_plan_keyboard(plans),
    )


async def _plan_prompt_for_callback(
    callback: CallbackQuery,
    state: FSMContext,
) -> tuple[str, InlineKeyboardMarkup] | None:
    try:
        return await _plan_prompt(state)
    except OnboardingAPIError as exc:
        logger.warning("Could not load available plans: %s", exc)
        await callback.answer(
            "Не удалось загрузить тарифы. Попробуйте ещё раз позже.",
            show_alert=True,
        )
        return None


def _summary_text(data: dict) -> str:
    weekend_days = data.get("weekend_days", [])
    weekend_names = ", ".join(WEEKDAY_NAMES[day] for day in weekend_days)
    plan = data.get("plan", "")
    plan_name = html.escape(str(data.get("plan_name") or plan))
    if data.get("plan_price") is not None and data.get("plan_currency"):
        plan_name += " — " + html.escape(
            format_plan_price(data["plan_price"], data["plan_currency"])
        )
    return (
        f"{_step(6)}\n"
        "📋 <b>Проверьте данные подключения</b>\n\n"
        f"🏢 Бизнес: <b>{html.escape(data['business_name'])}</b>\n"
        f"🕐 Часы работы: <b>{data['working_hours_start']}–"
        f"{data['working_hours_end']}</b>\n"
        f"📅 Выходные: <b>{weekend_names or 'нет'}</b>\n"
        f"💳 Тариф: <b>{plan_name}</b>\n\n"
        "Всё верно?"
    )


def _error_text(body: str) -> str:
    return f"⚠️ <b>Не получилось</b>\n\n{body}"


API_ERROR_MESSAGES = {
    "invalid_bot_token": (
        "Этот токен не прошёл проверку Telegram. Проверьте его в @BotFather "
        "и отправьте корректный токен."
    ),
    "bot_already_registered": (
        "Этот Telegram-бот уже зарегистрирован. Отправьте токен другого бота "
        "из @BotFather."
    ),
    "business_creation_failed": (
        "Не удалось создать бизнес в системе. Попробуйте позже, отправив тот же "
        "токен бота."
    ),
    "backend_service_error": (
        "Сервис бизнеса временно недоступен. Данные подключения сохранены; "
        "попробуйте позже, отправив тот же токен."
    ),
    "bot_registration_failed": (
        "Не удалось зарегистрировать Telegram-бота. Попробуйте позже, отправив "
        "тот же токен."
    ),
    "gateway_service_error": (
        "Сервис Telegram-ботов временно недоступен. Попробуйте позже, отправив "
        "тот же токен."
    ),
    "business_activation_failed": (
        "Оплата прошла, но Main Backend не смог активировать бизнес. Платёж "
        "подтверждён; нажмите кнопку ниже, чтобы повторить активацию."
    ),
    "bot_activation_failed": (
        "Оплата прошла и бизнес активирован, но Telegram Gateway не смог "
        "запустить бота. Платёж подтверждён; нажмите кнопку ниже, чтобы "
        "повторить активацию."
    ),
    "payment_creation_failed": (
        "Не удалось создать ссылку на оплату. Платёж не подтверждён; попробуйте "
        "создать его ещё раз."
    ),
    "payment_service_error": (
        "Платёжный сервис временно недоступен. Попробуйте запросить оплату позже."
    ),
    "payment_failed": (
        "Платёж отклонён или не завершён. Проверьте способ оплаты и попробуйте "
        "оплатить ещё раз."
    ),
    "payment_processing_error": (
        "Платёжный сервис пока не подтвердил результат. Не оплачивайте повторно; "
        "нажмите кнопку ниже, чтобы проверить статус."
    ),
    "database_unavailable": (
        "Сервис временно не может обработать подключение. Данные сохранены; "
        "попробуйте позже."
    ),
    "session_not_found": (
        "Подключение не найдено. Начните подключение заново командой /start."
    ),
    "payment_not_found": (
        "Не удалось найти платёж этого подключения. Попробуйте запросить оплату "
        "ещё раз."
    ),
    "invalid_status": (
        "Это действие сейчас недоступно на текущем этапе подключения. Попробуйте "
        "позже; если ошибка повторится, обратитесь в поддержку."
    ),
    "invalid_payment_status": (
        "Платёж находится в неподходящем состоянии. Не оплачивайте повторно; "
        "попробуйте проверить его статус позже."
    ),
    "payment_already_processed": (
        "Этот платёж уже обработан. Попробуйте обновить состояние подключения "
        "позже."
    ),
    "forbidden": "Это подключение принадлежит другому пользователю.",
    "invalid_working_hours": (
        "Время окончания рабочего дня должно быть позже времени начала. "
        "Проверьте часы работы и попробуйте снова."
    ),
    "invalid_plan": "Выбранный тариф недоступен. Начните подключение заново.",
}


def _api_error_message(exc: OnboardingAPIError, *, action: str) -> str:
    if exc.error_code in API_ERROR_MESSAGES:
        return API_ERROR_MESSAGES[exc.error_code]
    if exc.status in {502, 503, 504}:
        return (
            "Сервис временно недоступен. Данные подключения сохранены; "
            f"попробуйте {action} позже."
        )
    if exc.status == 422:
        return "Не удалось проверить переданные данные. Проверьте их и попробуйте снова."
    if exc.status == 401:
        return "Не удалось авторизовать запрос. Попробуйте позже."
    return f"Не удалось {action}. Попробуйте позже."


async def _start_flow(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(OnboardingStates.entering_business_name)
    flow_message = await message.answer(
        _onboarding_welcome_text(),
        reply_markup=get_cancel_keyboard(),
    )
    await _remember_flow_message(state, flow_message)


def _onboarding_welcome_text() -> str:
    return (
        "<b>Подключение бизнеса</b>\n\n"
        "Настроим онлайн-запись клиентов через Telegram.\n"
        "Подготовьте название, часы работы и токен бота из @BotFather.\n\n"
        f"{_step(1)}\n"
        "⌂ Как называется ваш бизнес?"
    )


async def _remember_flow_message(state: FSMContext, message: Message) -> None:
    if isinstance(message.message_id, int) and isinstance(message.chat.id, int):
        await state.update_data(
            flow_message_id=message.message_id,
            flow_chat_id=message.chat.id,
        )


async def _edit_flow_screen(
    message: Message,
    state: FSMContext,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    data = await state.get_data()
    message_id = data.get("flow_message_id")
    chat_id = data.get("flow_chat_id")

    if isinstance(message_id, int) and isinstance(chat_id, int):
        await message.bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            reply_markup=reply_markup,
        )
        return

    sent_message = await message.answer(text, reply_markup=reply_markup)
    await _remember_flow_message(state, sent_message)


def _business_name_prompt(*, editing: bool = False) -> str:
    prompt = "Введите новое название бизнеса:" if editing else "Как называется ваш бизнес?"
    return f"{_step(1)}\n🏢 {prompt}"


def _bot_token_prompt() -> str:
    return (
        f"{_step(7)}\n"
        "🤖 Отправьте токен Telegram-бота, созданного через @BotFather.\n\n"
        "ℹ️ Токен используется только для регистрации — я удалю ваше "
        "сообщение с токеном сразу после обработки, он не останется в "
        "истории переписки."
    )


async def _get_submitted_bot_tg_id(bot_token: str) -> int:
    async with Bot(token=bot_token) as submitted_bot:
        bot_user = await submitted_bot.get_me()
    return bot_user.id


async def _edit_activation_retry_failure(
    callback: CallbackQuery,
    text: str,
    reply_markup: InlineKeyboardMarkup,
) -> bool:
    if callback.message is None:
        return True

    try:
        await callback.message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest as exc:
        if "message is not modified" not in exc.message:
            raise
        await callback.answer(
            "Активация пока не завершена. Проверьте Gateway и попробуйте ещё раз.",
            show_alert=True,
        )
        return False
    return True


async def _request_payment(
    message: Message,
    state: FSMContext,
    onboarding_id: UUID,
    owner_tg_id: int,
    *,
    manage_state: bool = True,
) -> None:
    try:
        bot_user = await message.bot.get_me()
        if not bot_user.username:
            raise RuntimeError("Telegram bot username is unavailable")
        result = await onboarding_api.create_payment(
            onboarding_id,
            f"https://t.me/{bot_user.username}",
            owner_tg_id=owner_tg_id,
        )
    except (OnboardingAPIError, TelegramAPIError, RuntimeError) as exc:
        logger.warning(
            "Payment link creation failed for onboarding %s: %s",
            onboarding_id,
            exc,
        )
        user_message = (
            _api_error_message(exc, action="выполнить запрос к внешнему сервису")
            if isinstance(exc, OnboardingAPIError)
            else "Не удалось связаться с сервисом оплаты. Попробуйте запросить "
            "ссылку позже."
        )
        if manage_state:
            await state.set_state(OnboardingStates.waiting_for_payment)
            await state.update_data(onboarding_id=str(onboarding_id))
        keyboard = (
            get_retry_activation_keyboard(str(onboarding_id))
            if isinstance(exc, OnboardingAPIError)
            and exc.error_code in {
                "business_activation_failed",
                "bot_activation_failed",
            }
            else get_retry_payment_keyboard(str(onboarding_id))
        )
        await _edit_flow_screen(
            message,
            state,
            _error_text(user_message),
            keyboard,
        )
        return

    status = result.get("status")
    if status == "paid":
        await _edit_flow_screen(
            message,
            state,
            "🎉 <b>Оплата подтверждена!</b>\n\n"
            "Подключение завершено — ваш бизнес готов принимать записи "
            "клиентов через Telegram. Добро пожаловать! 🚀",
        )
        if manage_state:
            await state.clear()
        return

    confirmation_url = result.get("confirmation_url")
    payment_id = result.get("provider_payment_id")

    if not isinstance(confirmation_url, str) or not confirmation_url.startswith(
        ("https://", "http://")
    ) or not isinstance(payment_id, str) or not payment_id:
        logger.error(
            "Payment API response for onboarding %s has no valid confirmation URL "
            "or provider payment ID",
            onboarding_id,
        )
        if manage_state:
            await state.set_state(OnboardingStates.waiting_for_payment)
            await state.update_data(onboarding_id=str(onboarding_id))
        await _edit_flow_screen(
            message,
            state,
            _error_text(
                "Платёж создан, но сервис не вернул корректную ссылку для "
                "оплаты. Попробуйте повторить запрос позже."
            ),
            get_retry_payment_keyboard(str(onboarding_id)),
        )
        return

    try:
        await _edit_flow_screen(
            message,
            state,
            "✅ <b>Бизнес и Telegram-бот подключены</b>\n\n"
            f"{_step(8)}\n"
            "💳 Остался последний шаг — оплатите тариф по ссылке ниже, и "
            "подключение будет завершено.\n\n"
            "Если в течение 1–2 минут после оплаты бот не активируется, "
            "напишите в поддержку — поможем разобраться.",
            reply_markup=get_payment_keyboard(
                str(onboarding_id),
                confirmation_url,
                payment_id,
                owner_tg_id,
            ),
        )
    except (TelegramAPIError, RuntimeError):
        logger.exception(
            "Failed to send payment link message for onboarding %s",
            onboarding_id,
        )
        raise

    if manage_state:
        await state.clear()
    logger.info("Payment link message sent for onboarding %s", onboarding_id)


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    user = message.from_user
    try:
        await onboarding_api.get_or_create_user(
            owner_tg_id=user.id,
            username=user.username,
            first_name=user.first_name,
            last_name=user.last_name,
        )
    except OnboardingAPIError as exc:
        logger.warning("Could not get or create Telegram user %s: %s", user.id, exc)
        await message.answer(
            "Не удалось загрузить профиль. Попробуйте ещё раз командой /start.",
        )
        return

    await _show_dashboard(message, user)


@router.message(F.text == "Подключиться")
async def connect_from_menu(message: Message, state: FSMContext) -> None:
    await _start_flow(message, state)


@router.message(F.text == "Профиль")
async def profile(message: Message, state: FSMContext) -> None:
    await _clear_payment_history_cache(state)
    await _show_dashboard(message, message.from_user)


def _telegram_display_name(user: object) -> str:
    first_name = getattr(user, "first_name", None)
    last_name = getattr(user, "last_name", None)
    username = getattr(user, "username", None)
    name = " ".join(
        value.strip()
        for value in (first_name, last_name)
        if isinstance(value, str) and value.strip()
    )
    if name:
        return name
    if isinstance(username, str) and username.strip():
        return f"@{username.lstrip('@')}"
    return "владелец"


async def _dashboard_text(owner_tg_id: int, display_name: str) -> str:
    summary = await onboarding_api.get_business_account_dashboard(
        owner_tg_id=owner_tg_id,
    )
    business_count = summary.get("business_count")
    active_subscriptions = summary.get("active_subscription_count")
    if (
        not isinstance(business_count, int)
        or business_count < 0
        or not isinstance(active_subscriptions, int)
        or active_subscriptions < 0
    ):
        raise OnboardingAPIError(
            "Onboarding API returned invalid dashboard statistics"
        )

    next_end_value = summary.get("next_subscription_end")
    next_end = None
    if next_end_value is not None:
        try:
            next_end = datetime.fromisoformat(
                str(next_end_value).replace("Z", "+00:00")
            )
        except ValueError as exc:
            raise OnboardingAPIError(
                "Onboarding API returned an invalid subscription end date"
            ) from exc

    display_name = html.escape(display_name)
    text = (
        "<b>AppointMe</b>\n"
        "Онлайн-запись для вашего бизнеса\n\n"
        f"Добро пожаловать, <b>{display_name}</b>\n\n"
        f"▦ Бизнесы: <b>{business_count}</b>\n"
        f"↻ Активные подписки: <b>{active_subscriptions}</b>"
    )
    if next_end is not None:
        nearest_end = next_end.astimezone(timezone.utc)
        text += (
            "\n◷ Ближайшее окончание: "
            f"<b>{nearest_end.strftime('%d.%m.%Y')}</b>"
        )
    return text


async def _show_dashboard(
    target: Message | CallbackQuery,
    user: object,
) -> None:
    owner_tg_id = target.from_user.id
    try:
        text = await _dashboard_text(
            owner_tg_id,
            _telegram_display_name(user),
        )
    except OnboardingAPIError as exc:
        logger.warning("Could not load dashboard for Telegram user %s: %s", owner_tg_id, exc)
        error_text = _api_error_message(exc, action="загрузить кабинет")
        if isinstance(target, CallbackQuery):
            await target.answer(error_text, show_alert=True)
        else:
            await target.answer(error_text)
        return

    if isinstance(target, CallbackQuery):
        if target.message:
            await target.message.edit_text(
                text,
                reply_markup=get_main_menu_keyboard(),
            )
        await target.answer()
    else:
        await target.answer(
            text,
            reply_markup=get_main_menu_keyboard(),
        )


async def _show_business_accounts(
    target: Message | CallbackQuery,
    owner_tg_id: int,
) -> None:
    try:
        result = await onboarding_api.list_business_accounts(
            owner_tg_id=owner_tg_id,
        )
        accounts = result.get("business_accounts")
        if not isinstance(accounts, list):
            raise OnboardingAPIError(
                "Onboarding API returned an invalid business account list"
            )
        if any(
            not isinstance(account, dict)
            or not isinstance(account.get("id"), str)
            for account in accounts
        ):
            raise OnboardingAPIError(
                "Onboarding API returned an invalid business account"
            )
    except OnboardingAPIError as exc:
        logger.warning("Could not load business accounts: %s", exc)
        text = _api_error_message(exc, action="загрузить список бизнесов")
        if isinstance(target, CallbackQuery):
            await target.answer(text, show_alert=True)
        else:
            await target.answer(
                text,
                reply_markup=get_main_menu_keyboard(),
            )
        return

    if not accounts:
        text = (
            "<b>Мои бизнесы</b>\n\n"
            "Здесь появятся подключённые вами бизнесы."
        )
        keyboard = get_business_list_keyboard()
    else:
        text = (
            f"<b>Мои бизнесы</b>\n\n"
            f"Всего: <b>{len(accounts)}</b>\n"
            "Выберите бизнес, чтобы открыть тариф и срок подписки."
        )
        keyboard = get_business_accounts_keyboard(accounts)

    if isinstance(target, CallbackQuery):
        if target.message:
            await target.message.edit_text(text, reply_markup=keyboard)
        await target.answer()
    else:
        await target.answer(text, reply_markup=keyboard)


@router.callback_query(F.data == "cabinet:list")
async def cabinet_list(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    await _clear_payment_history_cache(state)
    await _show_business_accounts(callback, callback.from_user.id)


@router.callback_query(F.data == "cabinet:connect")
async def cabinet_connect(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    if not isinstance(callback.message, Message):
        await callback.answer("Не удалось начать подключение.", show_alert=True)
        return
    await _clear_payment_history_cache(state)
    await state.clear()
    await state.set_state(OnboardingStates.entering_business_name)
    flow_message = await callback.message.edit_text(
        _onboarding_welcome_text(),
        reply_markup=get_cancel_keyboard(),
    )
    await _remember_flow_message(state, flow_message)
    await callback.answer()


@router.callback_query(F.data == "cabinet:about")
async def cabinet_about(callback: CallbackQuery) -> None:
    if callback.message:
        await callback.message.edit_text(
            "<b>О сервисе</b>\n\n"
            "AppointMe помогает бизнесу принимать онлайн-записи через "
            "Telegram.\n\n"
            "Подключите своего бота, настройте рабочее время и управляйте "
            "подпиской в личном кабинете.",
            reply_markup=get_section_back_keyboard(),
        )
    await callback.answer()


@router.callback_query(F.data == "cabinet:history")
async def cabinet_payment_accounts(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    await _clear_payment_history_cache(state)
    try:
        result = await onboarding_api.list_business_accounts(
            owner_tg_id=callback.from_user.id,
        )
        accounts = result.get("business_accounts")
        if not isinstance(accounts, list) or any(
            not isinstance(account, dict)
            or not isinstance(account.get("id"), str)
            for account in accounts
        ):
            raise OnboardingAPIError(
                "Onboarding API returned an invalid business account list"
            )
    except OnboardingAPIError as exc:
        logger.warning("Could not load businesses for payment history: %s", exc)
        await callback.answer(
            _api_error_message(exc, action="загрузить список бизнесов"),
            show_alert=True,
        )
        return

    if not accounts:
        text = (
            "<b>История платежей</b>\n\n"
            "Платежей пока нет: сначала подключите бизнес."
        )
        keyboard = get_business_list_keyboard()
    elif len(accounts) == 1:
        account_id = _callback_account_id(accounts[0]["id"])
        if account_id is None:
            await callback.answer("Некорректный идентификатор бизнеса.", show_alert=True)
            return
        await _show_payment_history_page(
            callback,
            state,
            account_id,
            offset=0,
            reset_cache=True,
        )
        return
    else:
        text = (
            "<b>История платежей</b>\n\n"
            "Выберите бизнес, чтобы посмотреть его платежи."
        )
        keyboard = get_business_payment_accounts_keyboard(accounts)

    if callback.message:
        await callback.message.edit_text(text, reply_markup=keyboard)
    await callback.answer()


@router.callback_query(F.data.in_({"cabinet:home", "cabinet:menu"}))
async def cabinet_menu(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    await _clear_payment_history_cache(state)
    await _show_dashboard(callback, callback.from_user)


def _callback_account_id(value: str) -> UUID | None:
    try:
        return UUID(value)
    except ValueError:
        return None


def _decode_compact_uuid(value: str) -> UUID:
    padding = "=" * (-len(value) % 4)
    decoded = base64.urlsafe_b64decode(value + padding)
    return UUID(bytes=decoded)


def _business_details_text(details: dict) -> tuple[str, UUID | None]:
    account = details.get("business_account")
    if not isinstance(account, dict):
        raise OnboardingAPIError("Onboarding API returned invalid business details")

    name = account.get("business_name") or "Бизнес без названия"
    bot_username = account.get("bot_username")
    if isinstance(bot_username, str) and bot_username.strip():
        bot_line = f'<a href="https://t.me/{html.escape(bot_username.lstrip("@"))}">@{html.escape(bot_username.lstrip("@"))}</a>'
    else:
        bot_line = "Не подключён"

    subscription = details.get("subscription")
    plan = details.get("plan")
    if not isinstance(subscription, dict):
        text = (
            f"<b>{html.escape(str(name))}</b>\n\n"
            f"Бот: {bot_line}\n"
            "Тариф: не найден\n"
            f"Статус бизнеса: {_business_status_text(account.get('status'))}\n"
            "Подписка: не оформлена"
        )
        return text, None

    if not isinstance(plan, dict):
        raise OnboardingAPIError("Onboarding API returned invalid plan details")
    plan_name = plan.get("name") or "неизвестен"
    subscription_status = subscription.get("status")
    period_end = subscription.get("current_period_end")
    renewal_key = None
    status_text = _subscription_status_text(subscription_status, period_end)
    period_text = "не указана"
    period_token = period_end or subscription.get("started_at") or subscription.get("created_at") or "unknown"
    try:
        subscription_id = UUID(subscription["id"])
        account_id = UUID(account["id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise OnboardingAPIError(
            "Onboarding API returned invalid subscription identifiers"
        ) from exc
    renewal_key = uuid5(
        NAMESPACE_URL,
        f"appointme-renewal:{account_id}:{subscription_id}:{period_token}",
    )

    if period_end:
        try:
            end_date = datetime.fromisoformat(
                str(period_end).replace("Z", "+00:00")
            )
        except ValueError as exc:
            raise OnboardingAPIError(
                "Onboarding API returned an invalid subscription end date"
            ) from exc
        period_text = end_date.strftime("%d.%m.%Y")

    return (
        f"<b>{html.escape(str(name))}</b>\n\n"
        f"Бот: {bot_line}\n"
        f"Тариф: <b>{html.escape(str(plan_name))}</b>\n"
        f"Статус бизнеса: {_business_status_text(account.get('status'))}\n"
        f"Подписка: {status_text}\n"
        f"Действует до: {period_text}",
        renewal_key if plan.get("price") not in (None, "0", "0.00", 0, 0.0) else None,
    )


def _business_status_text(status: object) -> str:
    return {
        "active": "Активен",
        "provisioning": "Подключается",
        "suspended": "Приостановлен",
        "disconnected": "Отключён",
        "failed": "Ошибка подключения",
    }.get(str(status).lower(), "Неизвестный статус")


def _subscription_status_text(status: object, period_end: object) -> str:
    if period_end:
        try:
            end_date = datetime.fromisoformat(
                str(period_end).replace("Z", "+00:00")
            )
        except ValueError as exc:
            raise OnboardingAPIError(
                "Onboarding API returned an invalid subscription end date"
            ) from exc
        now = datetime.now(timezone.utc)
        if end_date.tzinfo is None:
            end_date = end_date.replace(tzinfo=timezone.utc)
        if end_date <= now and status == "active":
            return "Истекла"

    return {
        "active": "Активна",
        "pending": "Ожидает оплаты",
        "expired": "Истекла",
        "failed": "Не удалось активировать",
        "cancelled": "Отменена",
        "canceled": "Отменена",
    }.get(str(status).lower(), "Неизвестный статус")


@router.callback_query(F.data.startswith("cabinet:business:"))
async def cabinet_business(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    await _clear_payment_history_cache(state)
    account_id = _callback_account_id(
        (callback.data or "").removeprefix("cabinet:business:")
    )
    if account_id is None:
        await callback.answer("Некорректный идентификатор бизнеса.", show_alert=True)
        return
    try:
        details = await onboarding_api.get_business_account(
            account_id,
            owner_tg_id=callback.from_user.id,
        )
        text, renewal_key = _business_details_text(details)
    except OnboardingAPIError as exc:
        logger.warning("Could not load business account %s: %s", account_id, exc)
        await callback.answer(
            _api_error_message(exc, action="загрузить данные бизнеса"),
            show_alert=True,
        )
        return

    if callback.message:
        await callback.message.edit_text(
            text,
            reply_markup=get_business_account_keyboard(account_id, renewal_key),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("cabinet:payments:"))
async def cabinet_payments(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    account_id = _callback_account_id(
        (callback.data or "").removeprefix("cabinet:payments:")
    )
    if account_id is None:
        await callback.answer("Некорректный идентификатор бизнеса.", show_alert=True)
        return

    await _show_payment_history_page(
        callback,
        state,
        account_id,
        offset=0,
        reset_cache=True,
    )


@router.callback_query(F.data.startswith("cabinet:payments-page:"))
async def cabinet_payment_history_page(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    parts = (callback.data or "").split(":")
    try:
        if len(parts) != 4 or parts[:2] != ["cabinet", "payments-page"]:
            raise ValueError
        account_id = UUID(parts[2])
        offset = int(parts[3])
        if offset < 0 or offset % PAYMENT_HISTORY_PAGE_SIZE != 0:
            raise ValueError
    except ValueError:
        await callback.answer(
            "Некорректная страница истории платежей.",
            show_alert=True,
        )
        return

    await _show_payment_history_page(
        callback,
        state,
        account_id,
        offset=offset,
    )


async def _clear_payment_history_cache(state: FSMContext) -> None:
    await state.update_data(**{PAYMENT_HISTORY_CACHE_KEY: None})


async def _show_payment_history_page(
    callback: CallbackQuery,
    state: FSMContext,
    account_id: UUID,
    *,
    offset: int,
    reset_cache: bool = False,
) -> None:
    state_data = await state.get_data()
    cache = state_data.get(PAYMENT_HISTORY_CACHE_KEY)
    if (
        reset_cache
        or not isinstance(cache, dict)
        or cache.get("account_id") != str(account_id)
        or not isinstance(cache.get("pages"), dict)
    ):
        cache = {"account_id": str(account_id), "pages": {}}

    page_key = str(offset)
    payments = cache["pages"].get(page_key)
    if payments is None:
        try:
            result = await onboarding_api.get_business_account_payments(
                account_id,
                owner_tg_id=callback.from_user.id,
                offset=offset,
                limit=PAYMENT_HISTORY_PAGE_SIZE,
            )
            payments = result.get("payments")
            if not isinstance(payments, list) or any(
                not isinstance(payment, dict) for payment in payments
            ):
                raise OnboardingAPIError(
                    "Onboarding API returned invalid payment history"
                )
        except OnboardingAPIError as exc:
            logger.warning(
                "Could not load payment history page for %s at offset %s: %s",
                account_id,
                offset,
                exc,
            )
            await callback.answer(
                _api_error_message(exc, action="загрузить историю платежей"),
                show_alert=True,
            )
            return

        cache["pages"][page_key] = payments
        await state.update_data(**{PAYMENT_HISTORY_CACHE_KEY: cache})

    try:
        page_payments = payments[:PAYMENT_HISTORY_PAGE_SIZE]
        if payments:
            rows = []
            for payment in page_payments:
                created_at = payment.get("created_at")
                date_text = datetime.fromisoformat(
                    str(created_at).replace("Z", "+00:00")
                ).strftime("%d.%m.%Y")
                amount = format_plan_price(
                    str(payment.get("amount", "0")),
                    str(payment.get("currency", "RUB")),
                )
                payment_type = {
                    "initial": "Подключение",
                    "renewal": "Продление",
                }.get(str(payment.get("payment_type")), "Платёж")
                payment_status = {
                    "paid": "Оплачен",
                    "pending": "Ожидает оплаты",
                    "processing": "Обрабатывается",
                    "canceled": "Отменён",
                    "failed": "Ошибка",
                }.get(str(payment.get("status")), "Неизвестен")
                rows.append(
                    f"<b>{date_text}</b>\n"
                    f"{payment_type} — {amount}\n"
                    f"Статус: {payment_status}"
                )
            text = (
                f"<b>Платежи</b>\n"
                f"Страница {offset // PAYMENT_HISTORY_PAGE_SIZE + 1}\n\n"
                + "\n".join(rows)
            )
        else:
            text = (
                "<b>История платежей</b>\n\n"
                "На этой странице платежей нет."
            )
    except (InvalidOperation, ValueError):
        logger.exception("Invalid payment history fields for business %s", account_id)
        await callback.answer(
            "Не удалось отобразить историю платежей. Попробуйте позже.",
            show_alert=True,
        )
        return

    if callback.message:
        await callback.message.edit_text(
            text,
            reply_markup=get_payment_history_keyboard(
                account_id,
                offset=offset,
                has_next=len(payments) >= PAYMENT_HISTORY_PAGE_SIZE,
            ),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("cabinet:renew:"))
async def cabinet_renew(callback: CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    try:
        if len(parts) != 4 or parts[:2] != ["cabinet", "renew"]:
            raise ValueError
        account_id = _decode_compact_uuid(parts[2])
        idempotency_key = str(_decode_compact_uuid(parts[3]))
    except (ValueError, binascii.Error):
        await callback.answer("Некорректная команда продления.", show_alert=True)
        return

    try:
        bot_user = await callback.bot.get_me()
        if not bot_user.username:
            raise RuntimeError("Telegram bot username is unavailable")
        result = await onboarding_api.renew_subscription(
            account_id,
            f"https://t.me/{bot_user.username}",
            owner_tg_id=callback.from_user.id,
            idempotency_key=idempotency_key,
        )
    except OnboardingAPIError as exc:
        logger.warning("Could not renew subscription for %s: %s", account_id, exc)
        await callback.answer(
            _api_error_message(exc, action="создать платёж на продление"),
            show_alert=True,
        )
        return
    except RuntimeError:
        logger.exception("Telegram bot username is unavailable for renewal")
        await callback.answer(
            "Не удалось подготовить ссылку для возврата. Попробуйте позже.",
            show_alert=True,
        )
        return

    payment = result.get("payment_response")
    if not isinstance(payment, dict):
        logger.error("Renewal API returned no payment response for %s", account_id)
        await callback.answer(
            "Не удалось получить данные платежа. Попробуйте позже.",
            show_alert=True,
        )
        return

    status_text = {
        "pending": "Платёж создан. Завершите оплату по ссылке ниже.",
        "processing": "Платёж обрабатывается. Проверьте историю платежей чуть позже.",
        "paid": "Оплата подтверждена. Подписка продлена.",
        "canceled": "Платёж отменён. Вернитесь к бизнесу, чтобы начать продление заново.",
        "failed": "Не удалось провести платёж. Попробуйте начать продление заново.",
    }.get(str(payment.get("status")), "Платёж создан.")
    confirmation_url = payment.get("confirmation_url")

    payment_status = payment.get("status")
    if payment_status == "pending":
        if not isinstance(confirmation_url, str) or not confirmation_url.startswith(
            ("https://", "http://")
        ):
            logger.error("Renewal payment %s has no valid confirmation URL", account_id)
            await callback.answer(
                "Платёж создан, но ссылка оплаты недоступна. Попробуйте позже.",
                show_alert=True,
            )
            return
        keyboard = get_renewal_payment_keyboard(confirmation_url, account_id)
    elif payment_status in {"canceled", "failed"}:
        keyboard = get_retry_renewal_keyboard(account_id, uuid4())
    else:
        keyboard = get_payment_history_keyboard(account_id)

    if callback.message:
        await callback.message.edit_text(
            f"<b>Продление подписки</b>\n\n{status_text}",
            reply_markup=keyboard,
        )
    await callback.answer()


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    await _edit_flow_screen(
        message,
        state,
        "Отменить подключение? Введённые данные будут удалены.",
        get_cancel_confirmation_keyboard(),
    )


@router.callback_query(F.data == "onboarding:cancel")
async def cancel_flow(callback: CallbackQuery, state: FSMContext) -> None:
    if callback.message:
        await callback.message.edit_text(
            "Отменить подключение? Введённые данные будут удалены.",
            reply_markup=get_cancel_confirmation_keyboard(),
        )
    await callback.answer()



@router.callback_query(F.data == "onboarding:cancel:confirm")
async def confirm_cancel_flow(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if callback.message:
        await callback.message.edit_text(
            "🚫 <b>Подключение отменено.</b>\n\nЧтобы начать заново, отправьте /start.",
            reply_markup=None,
        )
    await callback.answer()


@router.callback_query(F.data == "onboarding:cancel:keep")
async def keep_onboarding_flow(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    if callback.message:
        current_state = await state.get_state()
        data = await state.get_data()
        prompt: str
        keyboard: InlineKeyboardMarkup
        if current_state == OnboardingStates.entering_business_name.state:
            editing_name = bool(data.get("working_hours_start"))
            prompt = _business_name_prompt(editing=editing_name)
            keyboard = (
                get_back_cancel_keyboard()
                if editing_name
                else get_cancel_keyboard()
            )
        elif current_state == OnboardingStates.selecting_working_hours_start_hour.state:
            prompt, keyboard = _time_hour_prompt("start", data)
        elif current_state == OnboardingStates.selecting_working_hours_start_minute.state:
            hour = data["selected_time_hour"]
            prompt = f"{_step(2)}\nВыберите минуты для {hour:02d}:"
            keyboard = get_time_minute_keyboard("start", hour)
        elif current_state == OnboardingStates.selecting_working_hours_end_hour.state:
            prompt, keyboard = _time_hour_prompt("end", data)
        elif current_state == OnboardingStates.selecting_working_hours_end_minute.state:
            hour = data["selected_time_hour"]
            start = data["working_hours_start"]
            first_minute = int(start[3:]) + 1 if hour == int(start[:2]) else 0
            prompt = f"{_step(3)}\nВыберите минуты для {hour:02d}:"
            keyboard = get_time_minute_keyboard(
                "end",
                hour,
                first_allowed_minute=first_minute,
            )
        elif current_state == OnboardingStates.selecting_weekend_days.state:
            prompt, keyboard = _weekend_prompt(data)
        elif current_state == OnboardingStates.selecting_plan.state:
            plan_prompt = await _plan_prompt_for_callback(callback, state)
            if plan_prompt is None:
                return
            prompt, keyboard = plan_prompt
        elif current_state == OnboardingStates.confirming_business.state:
            prompt, keyboard = _summary_text(data), get_confirmation_keyboard()
        elif current_state == OnboardingStates.entering_bot_token.state:
            prompt, keyboard = _bot_token_prompt(), get_back_cancel_keyboard()
        else:
            await callback.answer(
                "Подключение продолжается. Используйте последнее сообщение бота."
            )
            return
        await callback.message.edit_text(prompt, reply_markup=keyboard)
    await callback.answer()


@router.callback_query(F.data == "onboarding:restart")
async def restart_flow(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if callback.message:
        flow_message = await callback.message.edit_text(
            f"🔄 Начинаем заново!\n\n{_business_name_prompt()}",
            reply_markup=get_cancel_keyboard(),
        )
        await _remember_flow_message(state, flow_message)
    await state.set_state(OnboardingStates.entering_business_name)
    await callback.answer()


@router.callback_query(F.data == "onboarding:back")
async def go_to_previous_step(callback: CallbackQuery, state: FSMContext) -> None:
    current_state = await state.get_state()
    data = await state.get_data()
    if not callback.message:
        await callback.answer()
        return

    if current_state == OnboardingStates.selecting_working_hours_start_hour.state:
        if data.get("return_to_summary"):
            await state.update_data(return_to_summary=False)
            await state.set_state(OnboardingStates.confirming_business)
            await callback.message.edit_text(
                _summary_text(data),
                reply_markup=get_confirmation_keyboard(),
            )
        else:
            await state.set_state(OnboardingStates.entering_business_name)
            await callback.message.edit_text(
                _business_name_prompt(),
                reply_markup=get_cancel_keyboard(),
            )
    elif current_state == OnboardingStates.selecting_working_hours_start_minute.state:
        await state.set_state(OnboardingStates.selecting_working_hours_start_hour)
        prompt, keyboard = _time_hour_prompt("start", data)
        await callback.message.edit_text(prompt, reply_markup=keyboard)
    elif current_state in {
        OnboardingStates.selecting_working_hours_end_hour.state,
        OnboardingStates.selecting_working_hours_end_minute.state,
    }:
        if data.get("return_to_summary"):
            await state.update_data(return_to_summary=False)
            await state.set_state(OnboardingStates.confirming_business)
            await callback.message.edit_text(
                _summary_text(data),
                reply_markup=get_confirmation_keyboard(),
            )
        else:
            await state.set_state(OnboardingStates.selecting_working_hours_start_hour)
            prompt, keyboard = _time_hour_prompt("start", data)
            await callback.message.edit_text(prompt, reply_markup=keyboard)
    elif current_state == OnboardingStates.selecting_weekend_days.state:
        if data.get("return_to_summary"):
            await state.update_data(return_to_summary=False)
            await state.set_state(OnboardingStates.confirming_business)
            await callback.message.edit_text(
                _summary_text(data),
                reply_markup=get_confirmation_keyboard(),
            )
        else:
            await state.set_state(OnboardingStates.selecting_working_hours_end_hour)
            prompt, keyboard = _time_hour_prompt("end", data)
            await callback.message.edit_text(prompt, reply_markup=keyboard)
    elif current_state == OnboardingStates.selecting_plan.state:
        if data.get("return_to_summary"):
            await state.update_data(return_to_summary=False)
            await state.set_state(OnboardingStates.confirming_business)
            await callback.message.edit_text(
                _summary_text(data),
                reply_markup=get_confirmation_keyboard(),
            )
        else:
            await state.set_state(OnboardingStates.selecting_weekend_days)
            prompt, keyboard = _weekend_prompt(data)
            await callback.message.edit_text(prompt, reply_markup=keyboard)
    elif current_state == OnboardingStates.confirming_business.state:
        await state.set_state(OnboardingStates.selecting_plan)
        plan_prompt = await _plan_prompt_for_callback(callback, state)
        if plan_prompt is None:
            await state.set_state(OnboardingStates.confirming_business)
            return
        prompt, keyboard = plan_prompt
        await callback.message.edit_text(prompt, reply_markup=keyboard)
    elif current_state == OnboardingStates.entering_bot_token.state:
        await state.set_state(OnboardingStates.confirming_business)
        await callback.message.edit_text(
            _summary_text(data),
            reply_markup=get_confirmation_keyboard(),
        )
    elif current_state == OnboardingStates.entering_business_name.state:
        if not data.get("return_to_summary"):
            await callback.answer("Это первый шаг подключения.")
            return
        await state.update_data(return_to_summary=False)
        await state.set_state(OnboardingStates.confirming_business)
        await callback.message.edit_text(
            _summary_text(data),
            reply_markup=get_confirmation_keyboard(),
        )
    else:
        await callback.answer("Это первый шаг подключения.")
        return
    await callback.answer()


@router.message(OnboardingStates.entering_business_name)
async def process_business_name(message: Message, state: FSMContext) -> None:
    name = (message.text or "").strip()
    if not name or len(name) > 100:
        data = await state.get_data()
        keyboard = (
            get_back_cancel_keyboard()
            if data.get("working_hours_start")
            else get_cancel_keyboard()
        )
        await _edit_flow_screen(
            message,
            state,
            f"{_error_text('Название должно содержать от 1 до 100 символов.')}\n\n"
            f"{_business_name_prompt()}",
            keyboard,
        )
        return

    try:
        await message.delete()
    except TelegramAPIError as exc:
        logger.info("Could not delete submitted business name message: %s", exc)

    await state.update_data(business_name=name)
    if (await state.get_data()).get("return_to_summary"):
        await state.update_data(return_to_summary=False)
        await state.set_state(OnboardingStates.confirming_business)
        await _edit_flow_screen(
            message,
            state,
            _summary_text(await state.get_data()),
            get_confirmation_keyboard(),
        )
        return
    await state.set_state(OnboardingStates.selecting_working_hours_start_hour)
    prompt, keyboard = _time_hour_prompt("start", await state.get_data())
    await _edit_flow_screen(
        message,
        state,
        f"✅ Бизнес «{html.escape(name)}» принят.\n\n"
        f"{prompt}",
        keyboard,
    )


@router.callback_query(F.data.startswith("onboarding:time:hour:"))
async def select_working_hour(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        _, _, _, target, value = (callback.data or "").split(":")
        hour = int(value)
        if target not in {"start", "end"} or not 0 <= hour <= 23:
            raise ValueError
    except ValueError:
        await callback.answer("Некорректный час.", show_alert=True)
        return

    current_state = await state.get_state()
    expected = {
        "start": OnboardingStates.selecting_working_hours_start_hour.state,
        "end": OnboardingStates.selecting_working_hours_end_hour.state,
    }
    if current_state != expected[target]:
        await callback.answer("Этот шаг уже завершён. Продолжите с текущего экрана.")
        return

    data = await state.get_data()
    if target == "end" and hour < int(data["working_hours_start"][:2]):
        await callback.answer("Время окончания должно быть позже начала.", show_alert=True)
        return

    first_allowed_minute = 0
    if target == "end" and hour == int(data["working_hours_start"][:2]):
        first_allowed_minute = int(data["working_hours_start"][3:]) + 1
    if first_allowed_minute > 45:
        await callback.answer("Для этого часа нет доступного времени окончания.", show_alert=True)
        return
    await state.update_data(selected_time_target=target, selected_time_hour=hour)
    await state.set_state(
        OnboardingStates.selecting_working_hours_start_minute
        if target == "start"
        else OnboardingStates.selecting_working_hours_end_minute
    )

    if callback.message:
        await callback.message.edit_text(
            f"{_step(2 if target == 'start' else 3)}\n"
            f"Выберите минуты для {hour:02d}:",
            reply_markup=get_time_minute_keyboard(
                target,
                hour,
                first_allowed_minute=first_allowed_minute,
            ),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("onboarding:time:minute:"))
async def select_working_minute(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        _, _, _, target, hour_value, minute_value = (callback.data or "").split(":")
        hour = int(hour_value)
        minute = int(minute_value)
        if (
            target not in {"start", "end"}
            or not 0 <= hour <= 23
            or minute not in {0, 15, 30, 45}
        ):
            raise ValueError
    except ValueError:
        await callback.answer("Некорректное время.", show_alert=True)
        return

    data = await state.get_data()
    expected_state = (
        OnboardingStates.selecting_working_hours_start_minute.state
        if target == "start"
        else OnboardingStates.selecting_working_hours_end_minute.state
    )
    if (
        await state.get_state() != expected_state
        or data.get("selected_time_target") != target
        or data.get("selected_time_hour") != hour
    ):
        await callback.answer("Этот шаг уже завершён. Продолжите с текущего экрана.")
        return

    selected_time = f"{hour:02d}:{minute:02d}"
    if target == "start":
        if hour == 23 and minute == 45:
            await callback.answer(
                "Выберите более раннее начало, чтобы осталось время работы.",
                show_alert=True,
            )
            return
        await state.update_data(
            working_hours_start=selected_time,
            working_hours_end=None,
        )
        await state.set_state(OnboardingStates.selecting_working_hours_end_hour)
        prompt, keyboard = _time_hour_prompt("end", await state.get_data())
    else:
        if selected_time <= data["working_hours_start"]:
            await callback.answer(
                "Время окончания должно быть позже начала.",
                show_alert=True,
            )
            return
        await state.update_data(
            working_hours_end=selected_time,
            weekend_days=data.get("weekend_days", []),
        )
        current_data = await state.get_data()
        if current_data.get("return_to_summary"):
            await state.update_data(return_to_summary=False)
            await state.set_state(OnboardingStates.confirming_business)
            prompt, keyboard = _summary_text(await state.get_data()), get_confirmation_keyboard()
        else:
            await state.set_state(OnboardingStates.selecting_weekend_days)
            prompt, keyboard = _weekend_prompt(current_data)

    if callback.message:
        await callback.message.edit_text(prompt, reply_markup=keyboard)
    await callback.answer(f"Выбрано {selected_time}")


@router.callback_query(
    F.data == "onboarding:time:back-hour",
)
async def return_to_working_hour(callback: CallbackQuery, state: FSMContext) -> None:
    current_state = await state.get_state()
    if current_state == OnboardingStates.selecting_working_hours_start_minute.state:
        target = "start"
    elif current_state == OnboardingStates.selecting_working_hours_end_minute.state:
        target = "end"
    else:
        await callback.answer("Этот шаг уже завершён.")
        return
    await state.set_state(
        OnboardingStates.selecting_working_hours_start_hour
        if target == "start"
        else OnboardingStates.selecting_working_hours_end_hour
    )
    prompt, keyboard = _time_hour_prompt(target, await state.get_data())
    if callback.message:
        await callback.message.edit_text(prompt, reply_markup=keyboard)
    await callback.answer()


@router.callback_query(
    OnboardingStates.selecting_weekend_days,
    F.data.startswith("onboarding:weekend:toggle:"),
)
async def toggle_weekend_day(callback: CallbackQuery, state: FSMContext) -> None:
    value = callback.data.rsplit(":", maxsplit=1)[-1] if callback.data else ""
    try:
        day = int(value)
        if not 0 <= day <= 6:
            raise ValueError
    except ValueError:
        await callback.answer("Некорректный день недели.", show_alert=True)
        return

    data = await state.get_data()
    selected_days = set(data.get("weekend_days", []))
    if day in selected_days:
        selected_days.remove(day)
    else:
        selected_days.add(day)
    weekend_days = sorted(selected_days)
    await state.update_data(weekend_days=weekend_days)

    if callback.message:
        await callback.message.edit_reply_markup(
            reply_markup=get_weekend_days_keyboard(weekend_days)
        )
    await callback.answer()


@router.callback_query(
    OnboardingStates.selecting_weekend_days,
    F.data == "onboarding:weekend:none",
)
async def clear_weekend_days(callback: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(weekend_days=[])
    if callback.message:
        await callback.message.edit_reply_markup(
            reply_markup=get_weekend_days_keyboard([])
        )
    await callback.answer("Выбрано: без выходных")


@router.callback_query(
    OnboardingStates.selecting_weekend_days,
    F.data == "onboarding:weekend:done",
)
async def finish_weekend_days(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    return_to_summary = bool(data.get("return_to_summary"))
    await state.set_state(
        OnboardingStates.confirming_business
        if return_to_summary
        else OnboardingStates.selecting_plan
    )
    if callback.message:
        if return_to_summary:
            await state.update_data(return_to_summary=False)
            prompt, keyboard = _summary_text(await state.get_data()), get_confirmation_keyboard()
        else:
            plan_prompt = await _plan_prompt_for_callback(callback, state)
            if plan_prompt is None:
                await state.set_state(OnboardingStates.selecting_weekend_days)
                return
            prompt, keyboard = plan_prompt
        await callback.message.edit_text(
            prompt,
            reply_markup=keyboard,
        )
    await callback.answer()


@router.callback_query(
    OnboardingStates.selecting_plan,
    F.data.startswith("onboarding:plan:"),
)
async def process_plan(callback: CallbackQuery, state: FSMContext) -> None:
    plan_id = callback.data.rsplit(":", maxsplit=1)[-1] if callback.data else ""
    data = await state.get_data()
    available_plans = data.get("available_plans")
    selected_plan = next(
        (
            plan
            for plan in available_plans
            if isinstance(plan, dict) and plan.get("id") == plan_id
        ),
        None,
    ) if isinstance(available_plans, list) else None
    if selected_plan is None:
        await callback.answer("Неизвестный тариф.", show_alert=True)
        return

    await state.update_data(
        plan=selected_plan["code"],
        plan_id=selected_plan["id"],
        plan_name=selected_plan["name"],
        plan_price=selected_plan["price"],
        plan_currency=selected_plan["currency"],
    )
    await state.set_state(OnboardingStates.confirming_business)
    await state.update_data(return_to_summary=False)
    data = await state.get_data()
    if callback.message:
        await callback.message.edit_text(
            _summary_text(data),
            reply_markup=get_confirmation_keyboard(),
        )
    await callback.answer()


@router.callback_query(
    OnboardingStates.confirming_business,
    F.data.startswith("onboarding:edit:"),
)
async def edit_business_details(callback: CallbackQuery, state: FSMContext) -> None:
    field = callback.data.rsplit(":", maxsplit=1)[-1] if callback.data else ""
    data = await state.get_data()
    if not callback.message:
        await callback.answer()
        return

    if field == "name":
        await state.update_data(return_to_summary=True)
        await state.set_state(OnboardingStates.entering_business_name)
        await callback.message.edit_text(
            _business_name_prompt(editing=True),
            reply_markup=get_back_cancel_keyboard(),
        )
    elif field == "hours":
        await state.update_data(return_to_summary=True)
        await state.set_state(OnboardingStates.selecting_working_hours_start_hour)
        prompt, keyboard = _time_hour_prompt("start", data)
        await callback.message.edit_text(prompt, reply_markup=keyboard)
    elif field == "weekends":
        await state.update_data(return_to_summary=True)
        await state.set_state(OnboardingStates.selecting_weekend_days)
        prompt, keyboard = _weekend_prompt(data)
        await callback.message.edit_text(prompt, reply_markup=keyboard)
    elif field == "plan":
        await state.update_data(return_to_summary=True)
        await state.set_state(OnboardingStates.selecting_plan)
        plan_prompt = await _plan_prompt_for_callback(callback, state)
        if plan_prompt is None:
            await state.set_state(OnboardingStates.confirming_business)
            await state.update_data(return_to_summary=False)
            return
        prompt, keyboard = plan_prompt
        await callback.message.edit_text(prompt, reply_markup=keyboard)
    else:
        await callback.answer("Неизвестное поле.", show_alert=True)
        return
    await callback.answer()


@router.callback_query(
    OnboardingStates.confirming_business,
    F.data == "onboarding:confirm",
)
async def confirm_business(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(OnboardingStates.entering_bot_token)
    if callback.message:
        await callback.message.edit_text(
            _bot_token_prompt(),
            reply_markup=get_back_cancel_keyboard(),
        )
    await callback.answer()


@router.message(OnboardingStates.entering_bot_token)
async def process_bot_token(message: Message, state: FSMContext) -> None:
    bot_token = (message.text or "").strip()
    if not bot_token or any(character.isspace() for character in bot_token):
        await _edit_flow_screen(
            message,
            state,
            f"{_error_text('Не удалось распознать токен. Отправьте токен из @BotFather.')}"
            f"\n\n{_bot_token_prompt()}",
            get_back_cancel_keyboard(),
        )
        return

    try:
        await message.delete()
    except TelegramAPIError as exc:
        logger.info("Could not delete submitted bot token message: %s", exc)

    try:
        bot_tg_id = await _get_submitted_bot_tg_id(bot_token)
    except (TelegramUnauthorizedError, TokenValidationError):
        logger.info("Submitted Telegram bot token was rejected by Telegram")
        await state.set_state(OnboardingStates.entering_bot_token)
        await _edit_flow_screen(
            message,
            state,
            f"{_error_text(API_ERROR_MESSAGES['invalid_bot_token'])}\n\n"
            f"{_bot_token_prompt()}",
            get_back_cancel_keyboard(),
        )
        return
    except TelegramAPIError:
        logger.warning("Could not validate submitted Telegram bot token with Telegram")
        await state.set_state(OnboardingStates.entering_bot_token)
        await _edit_flow_screen(
            message,
            state,
            f"{_error_text('Не удалось проверить токен через Telegram. Попробуйте позже.')}\n\n"
            f"{_bot_token_prompt()}",
            get_back_cancel_keyboard(),
        )
        return

    data = await state.get_data()
    onboarding_id_value = data.get("onboarding_id")
    try:
        if onboarding_id_value:
            onboarding_id = UUID(onboarding_id_value)
        else:
            result = await onboarding_api.create_session(
                owner_tg_id=message.from_user.id,
                business_name=data["business_name"],
                working_hours_start=data["working_hours_start"],
                working_hours_end=data["working_hours_end"],
                weekend_days=data.get("weekend_days", []),
                plan=data["plan"],
                username=message.from_user.username,
                first_name=message.from_user.first_name,
                last_name=message.from_user.last_name,
            )
            onboarding_id = UUID(result["id"])
            await state.update_data(onboarding_id=str(onboarding_id))

        await onboarding_api.provision_business(
            onboarding_id,
            bot_token,
            owner_tg_id=message.from_user.id,
            bot_tg_id=bot_tg_id,
        )
    except (OnboardingAPIError, KeyError, ValueError) as exc:
        logger.warning("Business provisioning failed: %s", exc)
        await state.set_state(OnboardingStates.entering_bot_token)
        if isinstance(exc, OnboardingAPIError):
            user_message = _api_error_message(exc, action="повторить подключение")
        else:
            user_message = (
                "Не удалось обработать данные подключения. Проверьте состояние "
                "заполненных полей и попробуйте снова."
            )
        await _edit_flow_screen(
            message,
            state,
            f"{_error_text(user_message)}\n\n"
            "🤖 Проверьте токен и отправьте его ещё раз.",
            get_back_cancel_keyboard(),
        )
        return

    await _edit_flow_screen(
        message,
        state,
        "✅ Бизнес и Telegram-бот зарегистрированы.\n\n"
        f"{_step(8)}\n💳 Готовлю ссылку на оплату…",
    )
    await _request_payment(
        message,
        state,
        onboarding_id,
        owner_tg_id=message.from_user.id,
    )


@router.callback_query(F.data.startswith("onboarding:retry-payment:"))
async def retry_payment(callback: CallbackQuery, state: FSMContext) -> None:
    value = callback.data.rsplit(":", maxsplit=1)[-1] if callback.data else ""
    try:
        onboarding_id = UUID(value)
        session = await onboarding_api.get_session(
            onboarding_id,
            owner_tg_id=callback.from_user.id,
        )
    except (ValueError, OnboardingAPIError) as exc:
        logger.warning("Could not load onboarding session for payment retry: %s", exc)
        await callback.answer(
            (
                _api_error_message(exc, action="загрузить подключение")
                if isinstance(exc, OnboardingAPIError)
                else "Идентификатор подключения некорректен. Откройте последнее "
                "сообщение с подключением и повторите действие."
            ),
            show_alert=True,
        )
        return

    if callback.from_user.id != session.get("owner_tg_id"):
        await callback.answer("Это подключение принадлежит другому пользователю.", show_alert=True)
        return

    if callback.message:
        await state.update_data(
            flow_message_id=callback.message.message_id,
            flow_chat_id=callback.message.chat.id,
        )
        await _request_payment(
            callback.message,
            state,
            onboarding_id,
            owner_tg_id=callback.from_user.id,
            manage_state=False,
        )
    await callback.answer()


@router.callback_query(F.data.startswith("onboarding:cancel-payment:"))
async def cancel_payment(callback: CallbackQuery) -> None:
    value = callback.data.rsplit(":", maxsplit=1)[-1] if callback.data else ""
    try:
        onboarding_id = UUID(value)
    except ValueError:
        await callback.answer(
            "Идентификатор подключения некорректен.",
            show_alert=True,
        )
        return

    try:
        result = await onboarding_api.cancel_payment(
            onboarding_id,
            owner_tg_id=callback.from_user.id,
        )
    except OnboardingAPIError as exc:
        logger.warning(
            "Could not cancel payment for onboarding %s: %s",
            onboarding_id,
            exc,
        )
        await callback.answer(
            _api_error_message(exc, action="отменить платёж"),
            show_alert=True,
        )
        return

    if not callback.message:
        await callback.answer()
        return

    if result.get("cancelled") is True:
        await callback.message.edit_text(
            "✅ <b>Платёж отменён.</b>\n\n"
            "Если передумали, можно запросить новую ссылку на оплату.",
            reply_markup=get_cancelled_payment_keyboard(str(onboarding_id)),
        )
        await callback.answer("Платёж отменён")
    elif result.get("status") == "paid":
        await callback.message.edit_text(
            "✅ <b>Этот платёж уже прошёл.</b>\n\n"
            "Отменить его нельзя. Подключение продолжит обрабатываться.",
            reply_markup=None,
        )
        await callback.answer("Платёж уже оплачен")
    elif result.get("status") == "pending":
        current_markup = callback.message.reply_markup
        pending_markup = None
        if current_markup:
            rows = [
                [
                    button
                    for button in row
                    if not (
                        button.callback_data
                        and button.callback_data.startswith(
                            "onboarding:cancel-payment:"
                        )
                    )
                ]
                for row in current_markup.inline_keyboard
            ]
            pending_markup = InlineKeyboardMarkup(
                inline_keyboard=[row for row in rows if row]
            )
        await callback.message.edit_text(
            "⏳ <b>Платёж ещё ожидает оплаты.</b>\n\n"
            "ЮKassa пока не позволяет отменить эту попытку. Ссылка на оплату "
            "остаётся действующей. Чтобы избежать двойного списания, не "
            "создавайте новый платёж; если не хотите оплачивать, просто не "
            "переходите по ссылке.",
            reply_markup=pending_markup,
        )
        await callback.answer(
            "Платёж ожидает оплаты. Новая попытка не создавалась.",
            show_alert=True,
        )
    else:
        await callback.answer(
            "Платёж не отменён. Попробуйте ещё раз или обратитесь в поддержку.",
            show_alert=True,
        )


@router.callback_query(
    F.data.startswith("oc:r:")
)
@router.callback_query(
    F.data.startswith("onboarding:cancel-session:request:")
)
async def request_session_cancellation(callback: CallbackQuery) -> None:
    value = callback.data.rsplit(":", maxsplit=1)[-1] if callback.data else ""
    try:
        onboarding_id = UUID(value)
    except ValueError:
        await callback.answer(
            "Идентификатор подключения некорректен.",
            show_alert=True,
        )
        return

    if callback.message is None:
        await callback.answer()
        return

    await callback.message.edit_text(
        "Отменить подключение?\n\n"
        "Сессия будет закрыта, но YooKassa может оставить платёжную ссылку "
        "действующей. Если по ней всё же внести оплату, подключение завершится "
        "автоматически.",
        reply_markup=get_cancel_session_confirmation_keyboard(
            str(onboarding_id),
            callback.message.message_id,
        ),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("oc:k:"))
@router.callback_query(F.data.startswith("onboarding:cancel-session:keep:"))
async def keep_session(callback: CallbackQuery) -> None:
    value = callback.data.rsplit(":", maxsplit=1)[-1] if callback.data else ""
    try:
        onboarding_id = UUID(value)
    except ValueError:
        await callback.answer(
            "Идентификатор подключения некорректен.",
            show_alert=True,
        )
        return

    if callback.message:
        await callback.message.edit_text(
            "✅ Подключение оставлено. Платёжная ссылка по-прежнему активна.\n\n"
            "Нажмите кнопку ниже, чтобы снова открыть оплату.",
            reply_markup=get_retry_payment_keyboard(
                str(onboarding_id),
                button_text="💳 Вернуться к оплате",
            ),
        )
    await callback.answer("Подключение продолжается")


@router.callback_query(F.data.startswith("oc:c:"))
@router.callback_query(F.data.startswith("onboarding:cancel-session:confirm:"))
async def confirm_session_cancellation(callback: CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    try:
        if parts[:2] == ["oc", "c"] and len(parts) == 4:
            onboarding_id = UUID(hex=parts[2])
            payment_message_id = int(parts[3])
        elif parts[:3] == ["onboarding", "cancel-session", "confirm"] and len(parts) == 5:
            onboarding_id = UUID(parts[3])
            payment_message_id = int(parts[4])
        else:
            raise ValueError
        if payment_message_id <= 0:
            raise ValueError
    except ValueError:
        await callback.answer(
            "Идентификатор подключения некорректен.",
            show_alert=True,
        )
        return

    if callback.message is None:
        await callback.answer()
        return

    try:
        result = await onboarding_api.cancel_session(
            onboarding_id,
            owner_tg_id=callback.from_user.id,
        )
    except OnboardingAPIError as exc:
        logger.warning(
            "Could not cancel onboarding session %s: %s",
            onboarding_id,
            exc,
        )
        await callback.answer(
            _api_error_message(exc, action="отменить подключение"),
            show_alert=True,
        )
        return

    if result.get("status") != "CANCELED":
        await callback.answer(
            "Подключение не отменено. Проверьте его статус и попробуйте снова.",
            show_alert=True,
        )
        return

    try:
        await callback.bot.edit_message_reply_markup(
            chat_id=callback.message.chat.id,
            message_id=payment_message_id,
            reply_markup=None,
        )
    except TelegramAPIError:
        logger.warning(
            "Could not remove payment controls for canceled onboarding %s",
            onboarding_id,
            exc_info=True,
        )

    if callback.message:
        await callback.message.edit_text(
            "🚫 <b>Сессия подключения отменена.</b>\n\n"
            "Старая ссылка YooKassa может оставаться активной. Если по ней "
            "поступит оплата, подключение будет завершено автоматически."
        )
    await callback.answer("Сессия отменена")


@router.callback_query(F.data.startswith("onboarding:retry-activation:"))
async def retry_activation(callback: CallbackQuery) -> None:
    value = callback.data.rsplit(":", maxsplit=1)[-1] if callback.data else ""
    try:
        onboarding_id = UUID(value)
    except ValueError:
        await callback.answer(
            "Идентификатор подключения некорректен. Начните подключение заново.",
            show_alert=True,
        )
        return

    try:
        session = await onboarding_api.get_session(
            onboarding_id,
            owner_tg_id=callback.from_user.id,
        )
    except OnboardingAPIError as exc:
        await callback.answer(
            _api_error_message(exc, action="загрузить подключение"),
            show_alert=True,
        )
        return

    if callback.from_user.id != session.get("owner_tg_id"):
        await callback.answer(
            "Это подключение принадлежит другому пользователю.",
            show_alert=True,
        )
        return

    try:
        bot_user = await callback.bot.get_me()
        if not bot_user.username:
            raise RuntimeError("Telegram bot username is unavailable")
        await onboarding_api.retry(
            onboarding_id,
            f"https://t.me/{bot_user.username}",
            owner_tg_id=callback.from_user.id,
        )
    except OnboardingAPIError as exc:
        logger.warning("Activation retry failed for %s: %s", onboarding_id, exc)
        response_text = (
            activation_failure_message(exc.error_code)
            if exc.error_code
            in {"business_activation_failed", "bot_activation_failed"}
            else _error_text(
                _api_error_message(exc, action="повторить активацию")
            )
        )
        if not await _edit_activation_retry_failure(
            callback,
            response_text,
            get_support_keyboard(
                _activation_support_message(
                    onboarding_id,
                    callback.from_user.id,
                    session,
                ),
                str(onboarding_id),
            ),
        ):
            return
    except (TelegramAPIError, RuntimeError) as exc:
        logger.warning("Could not prepare activation retry for %s: %s", onboarding_id, exc)
        if not await _edit_activation_retry_failure(
            callback,
            activation_failure_message(None),
            get_support_keyboard(
                _activation_support_message(
                    onboarding_id,
                    callback.from_user.id,
                    session,
                ),
                str(onboarding_id),
            ),
        ):
            return
    else:
        if callback.message:
            await callback.message.edit_text(
                "🎉 <b>Подключение завершено.</b>\n\n"
                "Бизнес активирован, Telegram-бот запущен.",
                reply_markup=None,
            )
    await callback.answer()


def _activation_support_message(
    onboarding_id: UUID,
    owner_tg_id: int,
    session: dict[str, object],
) -> str:
    details = [
        "Здравствуйте! Оплата прошла, но подключение не удалось завершить.",
        "",
        "Мои данные:",
        f"Onboarding session ID: {onboarding_id}",
        f"Telegram ID: {owner_tg_id}",
    ]
    for field, label in (
        ("bot_id", "Telegram Bot ID"),
        ("business_id", "Business ID"),
    ):
        value = session.get(field)
        if value is not None:
            details.append(f"{label}: {value}")
    return "\n".join(details)

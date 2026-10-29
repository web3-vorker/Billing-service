import os
from decimal import Decimal
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit
from uuid import UUID

from aiogram.enums import ButtonStyle
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)

from bot.config.config import bot_config


WEEKDAY_NAMES = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье")
WEEKDAY_SHORT = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")

def format_plan_price(price: str, currency: str) -> str:
    amount = Decimal(price)
    if amount == 0:
        return "Бесплатно"
    formatted = f"{amount:,.2f}".replace(",", " ").replace(".", ",")
    if formatted.endswith(",00"):
        formatted = formatted[:-3]
    currency_label = "₽" if currency.upper() == "RUB" else currency.upper()
    return f"{formatted} {currency_label}"


def _support_url(
    payload: str | None = None,
    message: str | None = None,
) -> str:
    support_url = bot_config.support_url
    parsed = urlsplit(support_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise RuntimeError("SUPPORT must be configured as an absolute HTTP(S) URL")
    if payload is None and message is None:
        return support_url

    query = parse_qsl(parsed.query, keep_blank_values=True)
    if payload is not None:
        query.append(("start", payload))
    if message is not None:
        query.append(("text", message))
    return urlunsplit(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            urlencode(query, quote_via=quote, safe=""),
            parsed.fragment,
        )
    )


def get_cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Отменить",
                    callback_data="onboarding:cancel",
                    style=ButtonStyle.DANGER,
                )
            ]
        ]
    )


def get_cancel_confirmation_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Да, отменить",
                    callback_data="onboarding:cancel:confirm",
                    style=ButtonStyle.DANGER,
                ),
                InlineKeyboardButton(
                    text="Продолжить",
                    callback_data="onboarding:cancel:keep",
                    style=ButtonStyle.PRIMARY,
                ),
            ]
        ]
    )


def get_cancel_session_confirmation_keyboard(
    onboarding_id: str,
    payment_message_id: int,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Да, отменить подключение",
                    callback_data=(
                        f"oc:c:{onboarding_id.replace('-', '')}:"
                        f"{payment_message_id}"
                    ),
                    style=ButtonStyle.DANGER,
                ),
                InlineKeyboardButton(
                    text="Нет, вернуться",
                    callback_data=f"oc:k:{onboarding_id.replace('-', '')}",
                    style=ButtonStyle.PRIMARY,
                ),
            ]
        ]
    )


def get_main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="＋ Подключиться",
                    callback_data="cabinet:connect",
                    style=ButtonStyle.PRIMARY,
                )
            ],
            [
                InlineKeyboardButton(
                    text="⌂ Мои бизнесы",
                    callback_data="cabinet:list",
                ),
                InlineKeyboardButton(
                    text="₽ История платежей",
                    callback_data="cabinet:history",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="ⓘ О сервисе",
                    callback_data="cabinet:about",
                ),
                InlineKeyboardButton(
                    text="? Поддержка",
                    url=_support_url(),
                ),
            ],
        ]
    )


def _compact_uuid(value: UUID) -> str:
    import base64

    return base64.urlsafe_b64encode(value.bytes).decode("ascii").rstrip("=")


def get_business_accounts_keyboard(
    business_accounts: list[dict[str, str]],
) -> InlineKeyboardMarkup:
    buttons = [
        [
            InlineKeyboardButton(
                text=(
                    f"⌂ {(account.get('business_name') or 'Бизнес без названия')[:42]}"
                    f"  ·  {_business_status_label(account.get('status'))}"
                ),
                callback_data=f"cabinet:business:{account['id']}",
            )
        ]
        for account in business_accounts
    ]
    buttons.append(
        [
            InlineKeyboardButton(
                text="‹ В кабинет",
                callback_data="cabinet:home",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def _business_status_label(status: str | None) -> str:
    return {
        "active": "Активен",
        "provisioning": "Подключается",
        "suspended": "Приостановлен",
        "disconnected": "Отключён",
        "failed": "Ошибка",
    }.get((status or "").lower(), "Неизвестен")


def get_business_payment_accounts_keyboard(
    business_accounts: list[dict[str, str]],
) -> InlineKeyboardMarkup:
    buttons = [
        [
            InlineKeyboardButton(
                text=f"₽ {(account.get('business_name') or 'Бизнес без названия')[:50]}",
                callback_data=f"cabinet:payments:{account['id']}",
            )
        ]
        for account in business_accounts
    ]
    buttons.append(
        [
            InlineKeyboardButton(
                text="‹ В кабинет",
                callback_data="cabinet:home",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_section_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="‹ В кабинет",
                    callback_data="cabinet:home",
                )
            ]
        ]
    )


def get_business_account_keyboard(
    account_id: UUID,
    renewal_key: UUID | None,
) -> InlineKeyboardMarkup:
    buttons = [
        [
            InlineKeyboardButton(
                text="₽ История платежей",
                callback_data=f"cabinet:payments:{account_id}",
            )
        ]
    ]
    if renewal_key is not None:
        buttons.insert(
            0,
            [
                InlineKeyboardButton(
                    text="↻ Продлить",
                    callback_data=(
                        f"cabinet:renew:{_compact_uuid(account_id)}:"
                        f"{_compact_uuid(renewal_key)}"
                    ),
                    style=ButtonStyle.PRIMARY,
                )
            ],
        )
    buttons.append(
        [
            InlineKeyboardButton(
                text="‹ К бизнесам",
                callback_data="cabinet:list",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_business_list_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="＋ Подключиться",
                    callback_data="cabinet:connect",
                    style=ButtonStyle.PRIMARY,
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ В кабинет",
                    callback_data="cabinet:home",
                )
            ]
        ]
    )


def get_payment_history_keyboard(
    account_id: UUID,
    *,
    offset: int = 0,
    has_next: bool = False,
) -> InlineKeyboardMarkup:
    navigation = []
    if offset > 0:
        navigation.append(
            InlineKeyboardButton(
                text="← Назад",
                callback_data=f"cabinet:payments-page:{account_id}:{offset - 5}",
            )
        )
    if has_next:
        navigation.append(
            InlineKeyboardButton(
                text="Дальше →",
                callback_data=f"cabinet:payments-page:{account_id}:{offset + 5}",
            )
        )

    rows = [navigation] if navigation else []
    rows.extend(
        [
            [
                InlineKeyboardButton(
                    text="← К бизнесу",
                    callback_data=f"cabinet:business:{account_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="← К списку бизнесов",
                    callback_data="cabinet:list",
                )
            ],
        ]
    )
    return InlineKeyboardMarkup(
        inline_keyboard=rows
    )


def get_renewal_payment_keyboard(
    confirmation_url: str,
    account_id: UUID,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="₽ Перейти к оплате",
                    url=confirmation_url,
                    style=ButtonStyle.PRIMARY,
                )
            ],
            [
                InlineKeyboardButton(
                    text="← К бизнесу",
                    callback_data=f"cabinet:business:{account_id}",
                )
            ],
        ]
    )


def get_retry_renewal_keyboard(
    account_id: UUID,
    idempotency_key: UUID,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="↻ Повторить оплату",
                    callback_data=(
                        f"cabinet:renew:{_compact_uuid(account_id)}:"
                        f"{_compact_uuid(idempotency_key)}"
                    ),
                    style=ButtonStyle.PRIMARY,
                )
            ],
            [
                InlineKeyboardButton(
                    text="← К бизнесу",
                    callback_data=f"cabinet:business:{account_id}",
                )
            ],
        ]
    )


def get_back_keyboard() -> list[InlineKeyboardButton]:
    return [
        InlineKeyboardButton(
            text="← Назад",
            callback_data="onboarding:back",
            style=ButtonStyle.PRIMARY,
        ),
        InlineKeyboardButton(
            text="Отменить",
            callback_data="onboarding:cancel",
            style=ButtonStyle.DANGER,
        ),
    ]


def get_back_cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[get_back_keyboard()])


def get_time_hour_keyboard(
    target: str,
    *,
    first_allowed_hour: int = 0,
) -> InlineKeyboardMarkup:
    hour_buttons = [
        InlineKeyboardButton(
            text=f"{hour:02d}",
            callback_data=f"onboarding:time:hour:{target}:{hour}",
        )
        for hour in range(first_allowed_hour, 24)
    ]
    rows = [hour_buttons[index:index + 4] for index in range(0, len(hour_buttons), 4)]
    rows.append(get_back_keyboard())
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_time_minute_keyboard(
    target: str,
    hour: int,
    *,
    first_allowed_minute: int = 0,
) -> InlineKeyboardMarkup:
    minute_buttons = [
        InlineKeyboardButton(
            text=f":{minute:02d}",
            callback_data=f"onboarding:time:minute:{target}:{hour}:{minute}",
        )
        for minute in (0, 15, 30, 45)
        if minute >= first_allowed_minute
        and not (target == "start" and hour == 23 and minute == 45)
    ]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            minute_buttons,
            [
                InlineKeyboardButton(
                    text="← К выбору часа",
                    callback_data="onboarding:time:back-hour",
                    style=ButtonStyle.PRIMARY,
                ),
                InlineKeyboardButton(
                    text="Отменить",
                    callback_data="onboarding:cancel",
                    style=ButtonStyle.DANGER,
                ),
            ],
        ]
    )


def get_weekend_days_keyboard(selected_days: list[int]) -> InlineKeyboardMarkup:
    day_buttons = [
        InlineKeyboardButton(
            text=f"{'✅' if day in selected_days else '⬜'} {name}",
            callback_data=f"onboarding:weekend:toggle:{day}",
        )
        for day, name in enumerate(WEEKDAY_SHORT)
    ]
    # Компактная сетка 2 в ряд вместо 7 строк подряд
    rows = [day_buttons[i:i + 2] for i in range(0, len(day_buttons), 2)]
    rows.extend(
        [
            [
                InlineKeyboardButton(
                    text="✅ Нет выходных" if not selected_days else "Нет выходных",
                    callback_data="onboarding:weekend:none",
                )
            ],
            [
                InlineKeyboardButton(
                    text="Продолжить",
                    callback_data="onboarding:weekend:done",
                    style=ButtonStyle.PRIMARY,
                )
            ],
            get_back_keyboard(),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_plan_keyboard(plans: list[dict[str, str]]) -> InlineKeyboardMarkup:
    plan_buttons = []
    for plan in plans:
        price = format_plan_price(plan["price"], plan["currency"])
        suffix = f" — {price}"
        name = plan["name"]
        max_name_length = 64 - len(suffix)
        if len(name) > max_name_length:
            name = name[:max_name_length - 1] + "…"
        plan_buttons.append(
            InlineKeyboardButton(
                text=f"{name}{suffix}",
                callback_data=f"onboarding:plan:{plan['id']}",
                style=ButtonStyle.PRIMARY,
            )
        )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [button] for button in plan_buttons
        ] + [get_back_keyboard()]
    )


def get_confirmation_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Подтвердить подключение",
                    callback_data="onboarding:confirm",
                    style=ButtonStyle.SUCCESS,
                )
            ],
            [
                InlineKeyboardButton(
                    text="Изменить название",
                    callback_data="onboarding:edit:name",
                ),
                InlineKeyboardButton(
                    text="Изменить часы",
                    callback_data="onboarding:edit:hours",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="Изменить выходные",
                    callback_data="onboarding:edit:weekends",
                ),
                InlineKeyboardButton(
                    text="Изменить тариф",
                    callback_data="onboarding:edit:plan",
                ),
            ],
            get_back_keyboard(),
        ]
    )


def get_payment_keyboard(
    onboarding_id: str,
    confirmation_url: str,
    payment_id: str,
    telegram_id: int,
) -> InlineKeyboardMarkup:
    cloudflare_url = os.getenv("MOCK_PAYMENT_PUBLIC_URL")
    if confirmation_url.startswith("http://127.0.0.1"):
        if cloudflare_url:
            confirmation_url = confirmation_url.replace(
                "http://127.0.0.1", cloudflare_url.rstrip("/"),
            )
    else:
        confirmation_url = confirmation_url.replace(
            "http://localhost:8010", cloudflare_url.rstrip("/") if cloudflare_url else "http://localhost:8010"
        )

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="💳 Перейти к оплате",
                    url=confirmation_url,
                    style=ButtonStyle.PRIMARY,
                )
            ],
            [
                InlineKeyboardButton(
                    text="Отменить подключение",
                    callback_data=f"oc:r:{onboarding_id.replace('-', '')}",
                    style=ButtonStyle.DANGER,
                )
            ],
            [
                InlineKeyboardButton(
                    text="🆘 Написать в поддержку",
                    url=_support_url(
                        message=(
                            "Здравствуйте! Нужна помощь подключением.\n"
                            "[Опишите вашу проблему здесь]\n\n"
                            "Мои данные:\n"
                            f"Onboarding session ID: {onboarding_id}\n"
                            f"Payment ID: {payment_id}\n"
                            f"Telegram ID: {telegram_id}"
                        )
                    ),
                )
            ],
        ]
    )


def get_retry_payment_keyboard(
    onboarding_id: str,
    *,
    button_text: str = "🔄 Повторить попытку",
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=button_text,
                    callback_data=f"onboarding:retry-payment:{onboarding_id}",
                    style=ButtonStyle.PRIMARY,
                )
            ]
        ]
    )


def get_retry_activation_keyboard(onboarding_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔄 Повторить активацию",
                    callback_data=f"onboarding:retry-activation:{onboarding_id}",
                    style=ButtonStyle.PRIMARY,
                )
            ]
        ]
    )


def get_cancelled_payment_keyboard(onboarding_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="💳 Оплатить ещё раз",
                    callback_data=f"onboarding:retry-payment:{onboarding_id}",
                    style=ButtonStyle.PRIMARY,
                )
            ]
        ]
    )


def get_support_keyboard(
    support_message: str,
    onboarding_id: str,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔄 Повторить активацию",
                    callback_data=f"onboarding:retry-activation:{onboarding_id}",
                    style=ButtonStyle.PRIMARY,
                )
            ],
            [
                InlineKeyboardButton(
                    text="🆘 Связаться с поддержкой",
                    url=_support_url(message=support_message),
                )
            ]
        ]
    )

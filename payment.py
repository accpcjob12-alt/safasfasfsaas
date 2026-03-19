from aiogram import Router, F
from aiogram.types import CallbackQuery, Message
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from database.db import async_session
from services.shop_service import (
    get_or_create_user, create_payment,
    confirm_payment, get_product
)
from services.crypto import (
    usd_to_crypto, get_wallet_address, check_payment
)
from keyboards.kb import (
    topup_method_kb, topup_amount_kb,
    payment_confirm_kb, main_menu_kb
)
import asyncio
from datetime import datetime

router = Router()

class PaymentStates(StatesGroup):
    waiting_custom_amount = State()
    waiting_custom_amount_purchase = State()

# ================================================
#                 ПОПОЛНЕНИЕ БАЛАНСА
# ================================================

@router.callback_query(F.data == "topup")
async def topup_menu(callback: CallbackQuery):
    await callback.message.edit_text(
        "💰 <b>Пополнение баланса</b>\n\n"
        "Выберите криптовалюту для пополнения:",
        parse_mode="HTML",
        reply_markup=topup_method_kb()
    )

# -------- Выбор монеты --------

@router.callback_query(F.data.in_({"topup_btc", "topup_ltc", "topup_usdt", "topup_usdt_bep20"}))
async def topup_select_amount(callback: CallbackQuery):
    data = callback.data

    if "usdt_bep20" in data:
        currency = "USDT_BEP20"
    elif "usdt" in data:
        currency = "USDT"
    elif "btc" in data:
        currency = "BTC"
    elif "ltc" in data:
        currency = "LTC"
    else:
        currency = "USDT"

    currency_info = {
        "BTC":       ("₿ Bitcoin", "BTC"),
        "LTC":       ("🔵 Litecoin", "LTC"),
        "USDT":      ("💚 USDT TRC20", "USDT"),
        "USDT_BEP20": ("🟡 USDT BEP20", "USDT_BEP20"),
    }
    name, code = currency_info[currency]

    await callback.message.edit_text(
        f"{name} (<b>{code}</b>)\n\n"
        f"Выберите сумму пополнения в USD:",
        parse_mode="HTML",
        reply_markup=topup_amount_kb(currency.lower())
    )

# -------- Фиксированные суммы --------

@router.callback_query(F.data.startswith("topup_amount_"))
async def topup_process_amount(callback: CallbackQuery):
    # topup_amount_{currency}_{amount}
    # Например: topup_amount_usdt_bep20_50 или topup_amount_btc_50
    amount_usd = float(callback.data.split("_")[-1])  # всегда последний
    
    data = callback.data
    if "usdt_bep20" in data:
        currency = "USDT_BEP20"
    elif "usdt" in data:
        currency = "USDT"
    elif "btc" in data:
        currency = "BTC"
    elif "ltc" in data:
        currency = "LTC"
    else:
        currency = "USDT"

    await _create_topup_invoice(callback, currency, amount_usd)

# -------- Своя сумма --------

@router.callback_query(F.data.startswith("topup_custom_"))
async def topup_custom_amount(callback: CallbackQuery, state: FSMContext):
    currency = callback.data.split("_")[2].upper()
    await state.update_data(currency=currency)
    await state.set_state(PaymentStates.waiting_custom_amount)

    await callback.message.edit_text(
        f"✏️ Введите сумму в <b>USD</b> (минимум $1):\n\n"
        f"Например: <code>25</code>",
        parse_mode="HTML"
    )

@router.message(PaymentStates.waiting_custom_amount)
async def topup_custom_amount_input(message: Message, state: FSMContext):
    try:
        amount_usd = float(message.text.strip().replace(",", "."))
        if amount_usd < 1:
            raise ValueError
    except ValueError:
        await message.answer(
            "❌ Неверная сумма. Введите число, например: <code>25</code>",
            parse_mode="HTML"
        )
        return

    data = await state.get_data()
    currency = data["currency"]
    await state.clear()

    # Создаём фейковый callback-like объект через обычное сообщение
    await _create_topup_invoice_from_message(message, currency, amount_usd)

# ================================================
#               ВНУТРЕННИЕ ХЕЛПЕРЫ
# ================================================

async def _create_topup_invoice(callback: CallbackQuery,
                                 currency: str, amount_usd: float):
    """Создаём инвойс на пополнение и отправляем реквизиты"""
    async with async_session() as session:
        user = await get_or_create_user(session, callback.from_user.id)
        crypto_amount = await usd_to_crypto(amount_usd, currency)
        wallet = get_wallet_address(currency)

        payment = await create_payment(
            session=session,
            user_id=user.id,
            amount_usd=amount_usd,
            currency=currency,
            amount_crypto=crypto_amount,
            wallet_address=wallet,
            payment_type="topup"
        )

    await callback.message.edit_text(
        _invoice_text(currency, amount_usd, crypto_amount, wallet, payment.id),
        parse_mode="HTML",
        reply_markup=payment_confirm_kb(payment.id)
    )

    # Запускаем фоновую авто-проверку
    asyncio.create_task(
        _auto_check_payment(
            bot=callback.bot,
            chat_id=callback.from_user.id,
            payment_id=payment.id,
            currency=currency,
            wallet=wallet,
            expected_crypto=crypto_amount,
            created_ts=datetime.utcnow().timestamp(),
            message_id=callback.message.message_id
        )
    )


async def _create_topup_invoice_from_message(message: Message,
                                              currency: str,
                                              amount_usd: float):
    """То же самое, но вызывается из FSM (Message, не CallbackQuery)"""
    async with async_session() as session:
        user = await get_or_create_user(session, message.from_user.id)
        crypto_amount = await usd_to_crypto(amount_usd, currency)
        wallet = get_wallet_address(currency)

        payment = await create_payment(
            session=session,
            user_id=user.id,
            amount_usd=amount_usd,
            currency=currency,
            amount_crypto=crypto_amount,
            wallet_address=wallet,
            payment_type="topup"
        )

    sent = await message.answer(
        _invoice_text(currency, amount_usd, crypto_amount, wallet, payment.id),
        parse_mode="HTML",
        reply_markup=payment_confirm_kb(payment.id)
    )

    asyncio.create_task(
        _auto_check_payment(
            bot=message.bot,
            chat_id=message.from_user.id,
            payment_id=payment.id,
            currency=currency,
            wallet=wallet,
            expected_crypto=crypto_amount,
            created_ts=datetime.utcnow().timestamp(),
            message_id=sent.message_id
        )
    )


def _invoice_text(currency: str, amount_usd: float,
                   crypto_amount: float, wallet: str,
                   payment_id: int) -> str:
    """Генерируем красивый текст инвойса"""
    emoji = {"BTC": "₿", "LTC": "🔵", "USDT": "💚", "USDT_BEP20": "🟡"}.get(currency, "💰")
    network_map = {
        "BTC": "Bitcoin",
        "LTC": "Litecoin",
        "USDT": "TRC20",
        "USDT_BEP20": "BEP20"
    }
    network = network_map.get(currency, currency)

    return (
        f"{emoji} <b>Счёт на оплату #{payment_id}</b>\n\n"
        f"💵 Сумма: <b>${amount_usd:.2f}</b>\n"
        f"🔗 Сеть: <b>{network}</b>\n"
        f"💎 К оплате: <b>{crypto_amount} {currency}</b>\n\n"
        f"📬 Адрес для оплаты:\n"
        f"<code>{wallet}</code>\n\n"
        f"⏳ Счёт действителен <b>30 минут</b>\n"
        f"✅ После оплаты нажмите кнопку ниже\n\n"
        f"⚠️ Отправляйте <b>точную сумму</b>, "
        f"иначе платёж не будет засчитан."
    )

# ================================================
#        РУЧНАЯ ПРОВЕРКА ОПЛАТЫ (кнопка)
# ================================================

@router.callback_query(F.data.startswith("check_payment_"))
async def check_payment_handler(callback: CallbackQuery):
    payment_id = int(callback.data.split("_")[2])

    await callback.answer("🔍 Проверяем платёж...")

    async with async_session() as session:
        from database.models import Payment
        from sqlalchemy import select

        result = await session.execute(
            select(Payment).where(Payment.id == payment_id)
        )
        payment = result.scalar_one_or_none()

        if not payment:
            await callback.message.edit_text("❌ Платёж не найден.")
            return

        if payment.status == "confirmed":
            await callback.message.edit_text(
                "✅ <b>Платёж уже подтверждён!</b>",
                parse_mode="HTML",
                reply_markup=main_menu_kb()
            )
            return

        if payment.status == "expired":
            await callback.message.edit_text(
                "❌ <b>Время платежа истекло.</b>\n"
                "Создайте новый счёт.",
                parse_mode="HTML",
                reply_markup=main_menu_kb()
            )
            return

        # Проверяем блокчейн
        paid = await check_payment(
            currency=payment.currency,
            address=payment.wallet_address,
            expected_amount=payment.amount_crypto,
            created_at=payment.created_at.timestamp()
        )

        if paid:
            result_data = await confirm_payment(session, payment)
            await _send_success(
                callback=callback,
                payment=payment,
                result_data=result_data
            )
        else:
            await callback.answer(
                "⏳ Платёж ещё не поступил.\n"
                "Попробуйте через несколько минут.",
                show_alert=True
            )

# ================================================
#              ОТМЕНА ПЛАТЕЖА
# ================================================

@router.callback_query(F.data.startswith("cancel_payment_"))
async def cancel_payment_handler(callback: CallbackQuery):
    payment_id = int(callback.data.split("_")[2])

    async with async_session() as session:
        from database.models import Payment
        from sqlalchemy import select

        result = await session.execute(
            select(Payment).where(Payment.id == payment_id)
        )
        payment = result.scalar_one_or_none()

        if payment and payment.status == "pending":
            payment.status = "cancelled"
            await session.commit()

    await callback.message.edit_text(
        "❌ <b>Платёж отменён.</b>",
        parse_mode="HTML",
        reply_markup=main_menu_kb()
    )

# ================================================
#        ОПЛАТА ТОВАРА КРИПТОЙ (из shop.py)
# ================================================

@router.callback_query(F.data.regexp(r"^buy_(btc|ltc|usdt|usdt_bep20)_\d+$"))
async def buy_with_crypto(callback: CallbackQuery):
    data = callback.data
    product_id = int(callback.data.split("_")[-1])

    if "usdt_bep20" in data:
        currency = "USDT_BEP20"
    elif "usdt" in data:
        currency = "USDT"
    elif "btc" in data:
        currency = "BTC"
    elif "ltc" in data:
        currency = "LTC"
    else:
        currency = "USDT"

    async with async_session() as session:
        user = await get_or_create_user(session, callback.from_user.id)
        product = await get_product(session, product_id)

        if not product:
            await callback.answer("❌ Товар не найден", show_alert=True)
            return

        # Проверяем наличие товара
        stock = len([i for i in product.items if not i.is_sold])
        if stock == 0:
            await callback.answer("😔 Товар закончился!", show_alert=True)
            return

        crypto_amount = await usd_to_crypto(product.price, currency)
        wallet = get_wallet_address(currency)

        payment = await create_payment(
            session=session,
            user_id=user.id,
            amount_usd=product.price,
            currency=currency,
            amount_crypto=crypto_amount,
            wallet_address=wallet,
            payment_type="purchase",
            product_id=product_id
        )

    emoji = {"BTC": "₿", "LTC": "🔵", "USDT": "💚"}.get(currency, "💰")
    network = "TRC20" if currency == "USDT" else currency

    await callback.message.edit_text(
        f"{emoji} <b>Оплата товара #{payment.id}</b>\n\n"
        f"🛍 Товар: <b>{product.name}</b>\n"
        f"💵 Цена: <b>${product.price:.2f}</b>\n"
        f"🔗 Сеть: <b>{network}</b>\n"
        f"💎 К оплате: <b>{crypto_amount} {currency}</b>\n\n"
        f"📬 Адрес для оплаты:\n"
        f"<code>{wallet}</code>\n\n"
        f"⏳ Счёт действителен <b>30 минут</b>\n"
        f"✅ После оплаты нажмите кнопку ниже",
        parse_mode="HTML",
        reply_markup=payment_confirm_kb(payment.id)
    )

    asyncio.create_task(
        _auto_check_payment(
            bot=callback.bot,
            chat_id=callback.from_user.id,
            payment_id=payment.id,
            currency=currency,
            wallet=wallet,
            expected_crypto=crypto_amount,
            created_ts=datetime.utcnow().timestamp(),
            message_id=callback.message.message_id
        )
    )

# ================================================
#         АВТО-ПРОВЕРКА В ФОНЕ (каждые 60 сек)
# ================================================

async def _auto_check_payment(bot, chat_id: int, payment_id: int,
                               currency: str, wallet: str,
                               expected_crypto: float, created_ts: float,
                               message_id: int):
    """
    Фоновая задача: проверяем блокчейн каждые 60 секунд.
    Таймаут — 30 минут (1800 секунд).
    """
    timeout = 1800  # 30 минут
    interval = 60   # проверка каждую минуту
    elapsed = 0

    while elapsed < timeout:
        await asyncio.sleep(interval)
        elapsed += interval

        async with async_session() as session:
            from database.models import Payment
            from sqlalchemy import select

            res = await session.execute(
                select(Payment).where(Payment.id == payment_id)
            )
            payment = res.scalar_one_or_none()

            # Уже обработан
            if not payment or payment.status in ("confirmed", "cancelled", "expired"):
                return

            paid = await check_payment(
                currency=currency,
                address=wallet,
                expected_amount=expected_crypto,
                created_at=created_ts
            )

            if paid:
                result_data = await confirm_payment(session, payment)

                # Редактируем сообщение с инвойсом
                try:
                    if payment.payment_type == "topup":
                        await bot.edit_message_text(
                            chat_id=chat_id,
                            message_id=message_id,
                            text=(
                                f"✅ <b>Баланс пополнен!</b>\n\n"
                                f"💵 Зачислено: <b>${payment.amount_usd:.2f}</b>\n\n"
                                f"🎉 Спасибо за пополнение!"
                            ),
                            parse_mode="HTML",
                            reply_markup=main_menu_kb()
                        )
                    else:
                        await bot.edit_message_text(
                            chat_id=chat_id,
                            message_id=message_id,
                            text=(
                                f"✅ <b>Оплата получена!</b>\n\n"
                                f"🎁 Ваш товар:\n\n"
                                f"<code>{result_data}</code>\n\n"
                                f"Спасибо за покупку! 🙌"
                            ),
                            parse_mode="HTML",
                            reply_markup=main_menu_kb()
                        )
                except Exception:
                    # Если сообщение удалено — шлём новое
                    await bot.send_message(
                        chat_id=chat_id,
                        text=(
                            f"✅ <b>Платёж подтверждён!</b>\n\n"
                            f"<code>{result_data if isinstance(result_data, str) else ''}</code>"
                        ),
                        parse_mode="HTML",
                        reply_markup=main_menu_kb()
                    )
                return

    # Таймаут истёк
    async with async_session() as session:
        from database.models import Payment
        from sqlalchemy import select

        res = await session.execute(
            select(Payment).where(Payment.id == payment_id)
        )
        payment = res.scalar_one_or_none()
        if payment and payment.status == "pending":
            payment.status = "expired"
            await session.commit()

    try:
        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=(
                "⌛ <b>Время платежа истекло.</b>\n\n"
                "Вы не успели оплатить счёт в течение 30 минут.\n"
                "Создайте новый счёт в магазине."
            ),
            parse_mode="HTML",
            reply_markup=main_menu_kb()
        )
    except Exception:
        pass

# ================================================
#              ВСПОМОГАТЕЛЬНАЯ ФУНКЦИЯ
# ================================================

async def _send_success(callback: CallbackQuery,
                         payment, result_data):
    """Отправляем сообщение об успешной оплате"""
    if payment.payment_type == "topup":
        await callback.message.edit_text(
            f"✅ <b>Баланс пополнен!</b>\n\n"
            f"💵 Зачислено: <b>${payment.amount_usd:.2f}</b>\n\n"
            f"🎉 Спасибо за пополнение!",
            parse_mode="HTML",
            reply_markup=main_menu_kb()
        )
    else:
        await callback.message.edit_text(
            f"✅ <b>Оплата получена!</b>\n\n"
            f"🎁 Ваш товар:\n\n"
            f"<code>{result_data}</code>\n\n"
            f"Спасибо за покупку! 🙌",
            parse_mode="HTML",
            reply_markup=main_menu_kb()
        )

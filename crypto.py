import aiohttp
import asyncio
import logging
import time
from typing import Optional

from config import config

logger = logging.getLogger(__name__)

# ================================================
#              КЭश КУРСОВ ВАЛЮТ
# ================================================

class RatesCache:
    """Кэш курсов с автообновлением каждые 5 минут"""

    def __init__(self):
        self._rates: dict = {}
        self._updated_at: float = 0
        self._ttl: int = 300  # 5 минут
        self._lock = asyncio.Lock()

    def is_expired(self) -> bool:
        return time.time() - self._updated_at > self._ttl

    def get(self) -> dict:
        return self._rates

    def set(self, rates: dict):
        self._rates = rates
        self._updated_at = time.time()

    @property
    def lock(self):
        return self._lock


_cache = RatesCache()

# ================================================
#              ПОЛУЧЕНИЕ КУРСОВ
# ================================================

async def get_crypto_rates() -> dict:
    """
    Получаем актуальные курсы с CoinGecko.
    Используем кэш чтобы не спамить API.
    При ошибке возвращаем fallback курсы.
    """
    async with _cache.lock:
        if not _cache.is_expired():
            return _cache.get()

        rates = await _fetch_rates_coingecko()

        if not rates:
            rates = await _fetch_rates_coinbase()

        if not rates:
            logger.warning("⚠️ Не удалось получить курсы — используем fallback")
            rates = _fallback_rates()

        _cache.set(rates)
        logger.info(f"✅ Курсы обновлены: {rates}")
        return rates


async def _fetch_rates_coingecko() -> Optional[dict]:
    """Основной источник — CoinGecko"""
    try:
        async with aiohttp.ClientSession() as session:
            url = "https://api.coingecko.com/api/v3/simple/price"
            params = {
                "ids": "bitcoin,litecoin,tether",
                "vs_currencies": "usd"
            }
            async with session.get(
                url,
                params=params,
                timeout=aiohttp.ClientTimeout(total=10)
            ) as resp:
                if resp.status != 200:
                    logger.warning(f"CoinGecko вернул статус {resp.status}")
                    return None

                data = await resp.json()
                return {
                    "BTC":  data["bitcoin"]["usd"],
                    "LTC":  data["litecoin"]["usd"],
                    "USDT": data["tether"]["usd"],
                    "USDT_BEP20": data["tether"]["usd"],
                }
    except asyncio.TimeoutError:
        logger.warning("⚠️ CoinGecko timeout")
        return None
    except Exception as e:
        logger.warning(f"⚠️ CoinGecko ошибка: {e}")
        return None


async def _fetch_rates_coinbase() -> Optional[dict]:
    """Резервный источник — Coinbase"""
    try:
        results = {}
        pairs = {
            "BTC":  "BTC-USD",
            "LTC":  "LTC-USD",
            "USDT": "USDT-USD",
            "USDT_BEP20": "USDT-USD"
        }

        async with aiohttp.ClientSession() as session:
            for coin, pair in pairs.items():
                url = f"https://api.coinbase.com/v2/prices/{pair}/spot"
                async with session.get(
                    url,
                    timeout=aiohttp.ClientTimeout(total=10)
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        results[coin] = float(data["data"]["amount"])

        if len(results) == 3:
            return results

        return None

    except Exception as e:
        logger.warning(f"⚠️ Coinbase ошибка: {e}")
        return None


def _fallback_rates() -> dict:
    """Fallback курсы если все API недоступны"""
    return {
        "BTC":  85000.0,
        "LTC":  120.0,
        "USDT": 1.0,
        "USDT_BEP20": 1.0,
    }

# ================================================
#              КОНВЕРТАЦИЯ ВАЛЮТ
# ================================================

async def usd_to_crypto(usd_amount: float, currency: str) -> float:
    """
    Конвертируем USD → крипта.
    Добавляем +2% сверху чтобы покрыть комиссии сети.
    """
    rates = await get_crypto_rates()
    rate = rates.get(currency.upper())

    if not rate:
        raise ValueError(f"Неизвестная валюта: {currency}")

    # +2% на комиссию сети
    adjusted_amount = usd_amount * 1.02
    crypto_amount = adjusted_amount / rate

    precision = _get_precision(currency)
    result = round(crypto_amount, precision)

    logger.info(
        f"💱 Конвертация: ${usd_amount} → "
        f"{result} {currency} (курс: ${rate})"
    )
    return result


async def crypto_to_usd(crypto_amount: float, currency: str) -> float:
    """Конвертируем крипта → USD"""
    rates = await get_crypto_rates()
    rate = rates.get(currency.upper())

    if not rate:
        raise ValueError(f"Неизвестная валюта: {currency}")

    return round(crypto_amount * rate, 2)


def _get_precision(currency: str) -> int:
    precision_map = {
        "BTC":        8,
        "LTC":        6,
        "USDT":       2,
        "USDT_BEP20": 2,
    }
    result = precision_map.get(currency.upper())
    if result is None:
        return 6
    return int(result)

# ================================================
#              АДРЕСА КОШЕЛЬКОВ
# ================================================

def get_wallet_address(currency: str) -> str:
    """Возвращаем адрес кошелька для приёма оплаты"""
    wallets = {
        "BTC":  config.BTC_WALLET,
        "LTC":  config.LTC_WALLET,
        "USDT": config.USDT_WALLET,
        "USDT_BEP20": config.USDT_BEP20_WALLET,
    }
    address = wallets.get(currency.upper(), "")

    if not address:
        logger.error(f"❌ Не настроен кошелёк для {currency}")

    return address


def get_network_name(currency: str) -> str:
    """Название сети для отображения"""
    networks = {
        "BTC":  "Bitcoin (BTC)",
        "LTC":  "Litecoin (LTC)",
        "USDT": "USDT TRC20 (Tron)",
         "USDT_BEP20": "USDT BEP20 (BSC)",
    }
    return networks.get(currency.upper(), currency)


def get_min_confirmations(currency: str) -> int:
    """Минимальное количество подтверждений"""
    confirmations = {
        "BTC":  1,
        "LTC":  3,
        "USDT": 1,
    }
    return confirmations.get(currency.upper(), 1)

# ================================================
#         ПРОВЕРКА ТРАНЗАКЦИЙ — BTC
# ================================================

async def check_btc_payment(
    address: str,
    expected_amount: float,
    created_at: float
) -> bool:
    """
    Проверяем поступление BTC через Blockstream API.
    Ищем транзакции после created_at с нужной суммой.
    """
    try:
        async with aiohttp.ClientSession() as session:
            url = f"https://blockstream.info/api/address/{address}/txs"

            async with session.get(
                url,
                timeout=aiohttp.ClientTimeout(total=15)
            ) as resp:
                if resp.status != 200:
                    logger.warning(f"Blockstream вернул {resp.status}")
                    return False

                txs = await resp.json()

                for tx in txs:
                    status = tx.get("status", {})
                    tx_time = status.get("block_time", 0)

                    # Принимаем и неподтверждённые (mempool)
                    # tx_time == 0 значит транзакция в мемпуле
                    if tx_time != 0 and tx_time < created_at:
                        continue

                    # Считаем сколько пришло на наш адрес
                    received = _sum_btc_outputs(tx, address)

                    if received >= expected_amount * 0.99:  # допуск 1%
                        confirmations = tx.get("status", {}).get(
                            "block_height", 0
                        )
                        logger.info(
                            f"✅ BTC платёж найден: {received} BTC "
                            f"на {address}"
                        )
                        return True

        return False

    except asyncio.TimeoutError:
        logger.warning("⚠️ Blockstream timeout")
        return False
    except Exception as e:
        logger.error(f"❌ Ошибка проверки BTC: {e}")
        return False


def _sum_btc_outputs(tx: dict, address: str) -> float:
    """Суммируем все выходы транзакции на наш адрес"""
    total = 0.0
    for vout in tx.get("vout", []):
        if vout.get("scriptpubkey_address") == address:
            total += vout.get("value", 0) / 1e8  # satoshi → BTC
    return total

# ================================================
#         ПРОВЕРКА ТРАНЗАКЦИЙ — LTC
# ================================================

async def check_ltc_payment(
    address: str,
    expected_amount: float,
    created_at: float
) -> bool:
    """
    Проверяем поступление LTC через Blockcypher API.
    """
    try:
        async with aiohttp.ClientSession() as session:

            # Сначала пробуем через Blockcypher
            result = await _check_ltc_blockcypher(
                session, address, expected_amount, created_at
            )
            if result:
                return True

            # Резерв — через Blockchair
            result = await _check_ltc_blockchair(
                session, address, expected_amount, created_at
            )
            return result

    except Exception as e:
        logger.error(f"❌ Ошибка проверки LTC: {e}")
        return False


async def _check_ltc_blockcypher(
    session: aiohttp.ClientSession,
    address: str,
    expected_amount: float,
    created_at: float
) -> bool:
    """Blockcypher — основной источник для LTC"""
    try:
        url = (
            f"https://api.blockcypher.com/v1/ltc/main/addrs/"
            f"{address}/full?limit=10"
        )
        async with session.get(
            url,
            timeout=aiohttp.ClientTimeout(total=15)
        ) as resp:
            if resp.status != 200:
                return False

            data = await resp.json()

            for tx in data.get("txs", []):
                tx_time_str = tx.get("received", "")
                tx_time = _parse_iso_time(tx_time_str)

                if tx_time and tx_time < created_at:
                    continue

                # Считаем входящую сумму
                for output in tx.get("outputs", []):
                    if address in output.get("addresses", []):
                        received = output.get("value", 0) / 1e8
                        if received >= expected_amount * 0.99:
                            logger.info(
                                f"✅ LTC платёж найден: {received} LTC "
                                f"на {address}"
                            )
                            return True

        return False

    except Exception as e:
        logger.warning(f"⚠️ Blockcypher LTC ошибка: {e}")
        return False


async def _check_ltc_blockchair(
    session: aiohttp.ClientSession,
    address: str,
    expected_amount: float,
    created_at: float
) -> bool:
    """Blockchair — резервный источник для LTC"""
    try:
        url = f"https://api.blockchair.com/litecoin/dashboards/address/{address}"
        async with session.get(
            url,
            timeout=aiohttp.ClientTimeout(total=15)
        ) as resp:
            if resp.status != 200:
                return False

            data = await resp.json()
            addr_data = data.get("data", {}).get(address, {})
            addr_info = addr_data.get("address", {})

            # Проверяем баланс (confirmed + unconfirmed)
            balance = (
                addr_info.get("balance", 0) +
                addr_info.get("unconfirmed_balance", 0)
            ) / 1e8

            if balance >= expected_amount * 0.99:
                logger.info(
                    f"✅ LTC платёж найден (Blockchair): "
                    f"{balance} LTC на {address}"
                )
                return True

        return False

    except Exception as e:
        logger.warning(f"⚠️ Blockchair LTC ошибка: {e}")
        return False

# ================================================
#         ПРОВЕРКА ТРАНЗАКЦИЙ — USDT TRC20
# ================================================

async def check_usdt_payment(
    address: str,
    expected_amount: float,
    created_at: float
) -> bool:
    """
    Проверяем поступление USDT TRC20 через Trongrid API.
    """
    try:
        async with aiohttp.ClientSession() as session:

            # Основной — Trongrid
            result = await _check_usdt_trongrid(
                session, address, expected_amount, created_at
            )
            if result:
                return True

            # Резерв — Tronscan
            result = await _check_usdt_tronscan(
                session, address, expected_amount, created_at
            )
            return result

    except Exception as e:
        logger.error(f"❌ Ошибка проверки USDT: {e}")
        return False


async def _check_usdt_trongrid(
    session: aiohttp.ClientSession,
    address: str,
    expected_amount: float,
    created_at: float
) -> bool:
    """Trongrid — основной источник для USDT TRC20"""
    try:
        # Контракт USDT TRC20
        USDT_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"

        url = (
            f"https://api.trongrid.io/v1/accounts/"
            f"{address}/transactions/trc20"
        )
        params = {
            "contract_address": USDT_CONTRACT,
            "limit": 20,
            "only_to": "true"  # только входящие
        }

        headers = {}
        if hasattr(config, "TRONGRID_API_KEY") and config.TRONGRID_API_KEY:
            headers["TRON-PRO-API-KEY"] = config.TRONGRID_API_KEY

        async with session.get(
            url,
            params=params,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=15)
        ) as resp:
            if resp.status != 200:
                logger.warning(f"Trongrid вернул {resp.status}")
                return False

            data = await resp.json()

            for tx in data.get("data", []):
                # Время в миллисекундах
                tx_time = tx.get("block_timestamp", 0) / 1000

                if tx_time < created_at:
                    continue

                to_address = tx.get("to", "")
                if to_address.lower() != address.lower():
                    continue

                # USDT имеет 6 знаков после запятой
                value = float(tx.get("value", 0)) / 1e6

                if value >= expected_amount * 0.99:
                    logger.info(
                        f"✅ USDT платёж найден: {value} USDT "
                        f"на {address}"
                    )
                    return True

        return False

    except Exception as e:
        logger.warning(f"⚠️ Trongrid ошибка: {e}")
        return False


async def _check_usdt_tronscan(
    session: aiohttp.ClientSession,
    address: str,
    expected_amount: float,
    created_at: float
) -> bool:
    """Tronscan — резервный источник для USDT TRC20"""
    try:
        USDT_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"

        url = "https://apilist.tronscanapi.com/api/token_trc20/transfers"
        params = {
            "toAddress": address,
            "tokenAddress": USDT_CONTRACT,
            "limit": 20,
            "start": 0,
        }

        async with session.get(
            url,
            params=params,
            timeout=aiohttp.ClientTimeout(total=15)
        ) as resp:
            if resp.status != 200:
                return False

            data = await resp.json()

            for tx in data.get("token_transfers", []):
                tx_time = tx.get("block_ts", 0) / 1000

                if tx_time < created_at:
                    continue

                amount = float(tx.get("quant", 0)) / 1e6

                if amount >= expected_amount * 0.99:
                    logger.info(
                        f"✅ USDT платёж найден (Tronscan): "
                        f"{amount} USDT на {address}"
                    )
                    return True

        return False

    except Exception as e:
        logger.warning(f"⚠️ Tronscan ошибка: {e}")
        return False
#CHEK BEP20

async def check_usdt_bep20_payment(
    address: str,
    expected_amount: float,
    created_at: float
) -> bool:
    """Проверяем USDT BEP20 через BSCScan"""
    try:
        async with aiohttp.ClientSession() as session:
            url = "https://api.etherscan.io/v2/api"
            params = {
            "chainid": "56",  # ← добавь эту строку (56 = BSC)
            "module": "account",
            "action": "tokentx",
            "contractaddress": "0x55d398326f99059fF775485246999027B3197955",
            "address": address,
            "sort": "desc",
            "apikey": getattr(config, "BSCSCAN_API_KEY", "")
        }
            async with session.get(
                url,
                params=params,
                timeout=aiohttp.ClientTimeout(total=15)
            ) as resp:
                if resp.status != 200:
                    return False

                data = await resp.json()

                for tx in data.get("result", []):
                    tx_time = int(tx.get("timeStamp", 0))
                    if tx_time < created_at:
                        continue
                    if tx.get("to", "").lower() != address.lower():
                        continue
                    value = float(tx.get("value", 0)) / 1e18
                    if value >= expected_amount * 0.99:
                        logger.info(
                            f"✅ USDT BEP20 платёж найден: {value} "
                            f"на {address}"
                        )
                        return True
        return False
    except Exception as e:
        logger.error(f"❌ Ошибка проверки USDT BEP20: {e}")
        return False

# ================================================
#           УНИВЕРСАЛЬНАЯ ПРОВЕРКА
# ================================================

async def check_payment(
    currency: str,
    address: str,
    expected_amount: float,
    created_at: float
) -> bool:
    """
    Универсальная точка входа для проверки любой оплаты.

    Args:
        currency:        BTC / LTC / USDT
        address:         адрес кошелька
        expected_amount: ожидаемая сумма в крипте
        created_at:      unix timestamp создания платежа

    Returns:
        True если оплата найдена, False если нет
    """
    currency = currency.upper()

    checkers = {
        "BTC":  check_btc_payment,
        "LTC":  check_ltc_payment,
        "USDT": check_usdt_payment,
        "USDT_BEP20": check_usdt_bep20_payment,
    }

    checker = checkers.get(currency)

    if not checker:
        logger.error(f"❌ Нет обработчика для валюты: {currency}")
        return False

    logger.info(
        f"🔍 Проверяем {currency} платёж: "
        f"ожидаем {expected_amount} {currency} "
        f"на адрес {address}"
    )

    return await checker(address, expected_amount, created_at)

# ================================================
#           ВСПОМОГАТЕЛЬНЫЕ УТИЛИТЫ
# ================================================

def _parse_iso_time(time_str: str) -> Optional[float]:
    """Парсим ISO время в unix timestamp"""
    if not time_str:
        return None
    try:
        from datetime import datetime, timezone
        # Пример: "2024-01-15T12:30:00.000Z"
        time_str = time_str.replace("Z", "+00:00")
        dt = datetime.fromisoformat(time_str)
        return dt.timestamp()
    except Exception:
        return None


def format_crypto_amount(amount: float, currency: str) -> str:
    """Форматируем сумму для отображения"""
    precision = _get_precision(currency)
    return f"{amount:.{precision}f} {currency.upper()}"


async def get_current_rate(currency: str) -> float:
    """Получаем текущий курс одной монеты"""
    rates = await get_crypto_rates()
    return rates.get(currency.upper(), 0.0)


def get_explorer_link(currency: str, address: str) -> str:
    """Ссылка на блок-эксплорер для адреса"""
    explorers = {
        "BTC":  f"https://blockstream.info/address/{address}",
        "LTC":  f"https://blockchair.com/litecoin/address/{address}",
        "USDT": f"https://tronscan.org/#/address/{address}",
         "USDT_BEP20": f"https://bscscan.com/address/{address}",
    }
    return explorers.get(currency.upper(), "")

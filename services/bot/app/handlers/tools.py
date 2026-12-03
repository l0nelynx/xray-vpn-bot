import time
import uuid

from remnawave_client import api as rem
# import app.marzban.marzban as mz  # DISABLED: Marzban removed, Remnawave is primary API
import app.database.requests as rq
from app.database.models import async_session
from common_db.repo import subscriptions as _repo_subscriptions
from common_db.repo import users as _repo_users

from aiogram.types import Message, CallbackQuery

from app.settings import bot, secrets
import app.keyboards as kb

# import app.marzban.templates as templates  # DISABLED: Marzban removed
from app.handlers.events import main_menu
from app.handlers.subscription_service import deliver_subscription, SubscriptionType
from app.locale.utils import get_user_lang
from app.notify_log import esc, notify_log
from app.keyboards.localized import (
    # get_main_marzban_pro_localized, get_main_marzban_free_localized,  # DISABLED: Marzban removed
    get_connect_localized,
)
from aiogram import Bot
from aiogram.enums.chat_member_status import ChatMemberStatus

import logging

logger = logging.getLogger(__name__)


def time_to_unix(days: int):
    return int(days * 24 * 60 * 60)


async def resolve_user(tg_id: int, username: str) -> tuple[str, dict | int]:
    """
    Resolve the user's API provider and fetch their data with minimal lookups.
    Remnawave is the only active provider.

    Returns:
        A pair (api_provider, user_info). user_info is a dictionary or 404.
    """
    # 1. Check the database.
    api_provider = await rq.get_user_api_provider(username)

    # Query Remnawave, the active provider.
    info = await get_user_info(username, api="remnawave")
    if info != 404:
        await rq.update_user_api_info(
            tg_id=tg_id,
            username=username,
            api_provider="remnawave",
            rw_id=info.get("rw_id"),
        )
        return "remnawave", info

    # DISABLED: Marzban fallback removed — Remnawave is the only API
    # if api_provider == "marzban" or api_provider is None:
    #     try:
    #         async with mz.MarzbanAsync() as marz:
    #             marz_info = await marz.get_user(name=username)
    #             if marz_info and marz_info != 404 and not isinstance(marz_info, int):
    #                 if not api_provider:
    #                     await rq.update_user_api_info(tg_id, username, api_provider="marzban")
    #                 return "marzban", marz_info
    #     except Exception:
    #         pass

    return "none", 404


async def get_user_days(user_nfo):
    """
    Calculate the remaining subscription days from user_nfo['expire'], a Unix timestamp.
    Return a nonnegative integer.
    """
    expire = user_nfo.get("expire")

    # A missing expiry can indicate an unlimited subscription or unavailable data.
    if expire is None:
        return 999999  # Represent an unlimited subscription with a large day count.

    # Calculate remaining days from a numeric expiry.
    try:
        days_left = round((expire - time.time()) / (24 * 60 * 60))
        return max(0, days_left)  # Clamp the remaining days to zero.
    except (TypeError, ValueError) as e:
        logger.error(f"Error calculating days from expire value: {expire}, error: {e}")
        return 0


async def get_user_info(username, api: str = "remnawave"):
    """
    Look up username using the specified API provider (marzban or remnawave).
    Return the user's details or 404 if the user was not found.
    """
    try:
        # DISABLED: Marzban branch removed — Remnawave is the only API
        # if api == "marzban":
        #     async with mz.MarzbanAsync() as marz:
        #         user_info = await marz.get_user(name=username)
        #     return user_info
        if api == "remnawave" or api == "marzban":
            # Stable resolver: rw_id, exact email, then guarded username.
            db_user = await rq.get_full_username_info(username)
            tg_id = db_user.get("tg_id") if db_user else None
            email = await rq.get_user_email(tg_id) if tg_id else None
            user_info = await rem.resolve_remnawave_user(
                rw_id=(db_user or {}).get("rw_id"), email=email,
                username=username, expected_telegram_id=tg_id,
            )
            if user_info:
                # Convert a datetime expiry to a Unix timestamp.
                expire = user_info.get("expire")
                if expire is not None:
                    # Convert a datetime value to a Unix timestamp.
                    if hasattr(expire, 'timestamp'):
                        expire = int(expire.timestamp())
                    else:
                        # Keep numeric timestamps as supplied.
                        expire = int(expire) if expire else None

                # Normalize the response for compatibility.
                return {
                    "rw_id": user_info.get("rw_id"),
                    "status": user_info.get("status", "active"),
                    "expire": expire,
                    "subscription_url": user_info.get("subscription_url"),
                    "data_limit": user_info.get("data_limit"),
                    # "last_updated":
                }
            return 404
        else:
            logger.warning(f"Unknown API provider: {api}")
            return 404
    except Exception as e:
        logger.error(f"Error getting user info from {api}: {e}")
        return 404


async def resolve_remnawave_account(
    tg_id: int,
    username: str,
) -> tuple[int | None, dict | None]:
    """Resolve by stable local ownership; username is only a guarded fallback."""
    async with async_session() as session:
        db_user = await _repo_users.get_user_by_tg_id(session, tg_id)
        if db_user is None:
            return None, None
        primary = await _repo_subscriptions.get_primary(session, db_user.id)
        canonical_rw_id = primary.rw_id if primary else db_user.rw_id
        db_user_id = db_user.id
        email = db_user.email

    info = await rem.resolve_remnawave_user(
        rw_id=canonical_rw_id,
        email=email,
        username=username,
        expected_telegram_id=tg_id,
    )
    if info and info.get("rw_id") is not None:
        rw_id = info.get("rw_id")
        link = None
        is_primary = True
        async with async_session() as session:
            if rw_id is not None:
                try:
                    link = await _repo_subscriptions.attach(
                        session,
                        user_id=db_user_id,
                        rw_id=int(rw_id),
                        source="legacy_resolver",
                    )
                except ValueError:
                    await session.rollback()
                    await notify_log(
                        f"🚨 <b>Remnawave ownership conflict</b>\n"
                        f"DB user: <code>{db_user_id}</code>\n"
                        f"rw_id: <code>{rw_id}</code>"
                    )
                    return None, None
                # The bot sessionmaker uses SQLAlchemy's default
                # expire_on_commit=True.  Keep the scalar decision while the
                # ORM instance is still attached; reading link.is_primary
                # after commit/session close raises DetachedInstanceError.
                is_primary = bool(link.is_primary)
            await session.commit()
        if link is None or is_primary:
            await rq.update_user_api_info(
                tg_id=tg_id,
                username=username,
                api_provider="remnawave",
                rw_id=rw_id,
            )
        return int(rw_id), _normalize_info(info)

    # An identically named profile is not ownership evidence. Surface the
    # legacy collision, then let provisioning create a DB-id-qualified name.
    if username:
        by_name = await rem.get_user_from_username(username, strict=True)
        if by_name:
            await notify_log(
                f"⚠️ <b>legacy_username_collision</b>\n"
                f"DB user: <code>{db_user_id}</code>\n"
                f"TG: <code>{tg_id}</code> @{esc(username)}\n"
                f"matched rw_id: <code>{by_name.get('rw_id') or '—'}</code>"
            )
    return None, None


def _normalize_info(info: dict) -> dict:
    """Bring a raw remnawave_client dict into the same shape get_user_info
    returns (numeric rw_id + expire as int timestamp). Mirrors the normalization in
    `get_user_info` so resolve_remnawave_account is interchangeable with it."""
    expire = info.get("expire")
    if expire is not None:
        if hasattr(expire, "timestamp"):
            expire = int(expire.timestamp())
        else:
            expire = int(expire) if expire else None
    return {
        "rw_id": info.get("rw_id"),
        "status": info.get("status", "active"),
        "expire": expire,
        "subscription_url": info.get("subscription_url"),
        "data_limit": info.get("data_limit"),
        "username": info.get("username"),
        "description": info.get("description"),
        "tag": info.get("tag"),
    }


async def add_new_user_info(
    name: str,
    userid: int,
    limit: int = 0,
    res_strat: str = "no_reset",
    expire_days: int = 30,
    template: dict = None,  # DISABLED: Marzban templates removed
    api: str = "remnawave",
    email: str = None,
    description: str = "created by backend v2",
    squad_id: str = secrets.get('rw_free_id'),
    external_squad_id: str = None
):
    """
    Create a user with the specified API provider.

    Args:
        name: Username.
        userid: Telegram user ID.
        limit: Traffic limit in GB (0 for unlimited).
        res_strat: Traffic reset strategy (Marzban accepts no_reset, day, week, month or year).
        expire_days: Subscription duration in days.
        template: Marzban configuration template.
        api: API provider (marzban or remnawave).
        email: User email for Remnawave.
        description: User description.
        squad_id: Remnawave user squad ID.
        external_squad_id: Optional external squad ID displayed in Remnawave.

    Returns:
        A dictionary with the new user's details.
    """
    try:
        # Handle callers that pass a Unix timestamp in place of a day count.
        # Values above ten years (3,650 days)
        # are likely Unix timestamps.
        if expire_days > 10000:
            # Convert the Unix timestamp back to a day count.
            current_time = time.time()
            expire_days = max(1, round((expire_days - current_time) / (24 * 60 * 60)))
            logger.warning(f"Warning: expire_days was UNIX timestamp, converted to {expire_days} days")

        # DISABLED: Marzban branch removed — Remnawave is the only API
        # if api == "marzban":
        #     async with mz.MarzbanAsync() as marz:
        #         buyer_nfo = await marz.add_user(
        #             template=template, name=f"{name}", usrid=f"{userid}",
        #             limit=limit, res_strat=res_strat,
        #             expire=(int(time.time() + time_to_unix(expire_days)))
        #         )
        #     await rq.update_user_api_info(username=name, api_provider="marzban")
        #     return buyer_nfo

        if api == "remnawave" or api == "marzban":
            # Remnawave integration with extended parameters
            if email is None:
                email = f"{name}@marzban.ru"

            buyer_nfo = await rem.create_user(
                username=name,
                days=expire_days,
                limit_gb=limit,
                descr=description,
                email=email,
                squad_id=squad_id,
                telegram_id=userid,
                external_squad_id=external_squad_id
            )

            if buyer_nfo and buyer_nfo.get("rw_id") is not None:
                await rq.update_user_api_info(
                    tg_id=userid,
                    username=name,
                    api_provider="remnawave",
                    rw_id=buyer_nfo.get("rw_id"),
                )
                logger.info(f"DB updated with RemnaWave user info for {name}")

            return buyer_nfo
        else:
            logger.warning(f"Unknown API provider: {api}")
            return None

    except Exception as e:
        logger.error(f"Error adding new user to {api}: {e}")
        return None


async def set_user_info(
    name: str,
    limit: int = 0,
    res_strat: str = "no_reset",
    expire_days: int = 30,
    template: dict = None,  # DISABLED: Marzban templates removed
    api: str = "remnawave",
    description: str = "updated by backend v2",
    squad_id: str = secrets.get('rw_free_id'),
    external_squad_id: str = None
):
    """
    Update an existing user's subscription details.

    Args:
        name: Username.
        limit: Traffic limit in GB (0 for unlimited).
        res_strat: Marzban traffic reset strategy.
        expire_days: Subscription duration in days.
        template: Marzban configuration template.
        api: API provider (marzban or remnawave).
        description: User description.
        squad_id: Internal Remnawave squad ID.
        external_squad_id: Optional external squad ID displayed in Remnawave.

    Returns:
        A dictionary with the updated user details.
    """
    try:
        # Handle callers that pass a Unix timestamp in place of a day count.
        # Values above ten years (3,650 days)
        # are likely Unix timestamps.
        if expire_days > 10000:
            # Convert the Unix timestamp back to a day count.
            current_time = time.time()
            expire_days = max(1, round((expire_days - current_time) / (24 * 60 * 60)))
            logger.warning(f"Warning: expire_days was UNIX timestamp, converted to {expire_days} days")

        # DISABLED: Marzban branch removed — Remnawave is the only API
        # if api == "marzban":
        #     async with mz.MarzbanAsync() as marz:
        #         buyer_nfo = await marz.set_user(
        #             template=template, name=f"{name}", limit=limit,
        #             res_strat=res_strat, expire=(int(time.time() + time_to_unix(expire_days)))
        #         )
        #     return buyer_nfo

        if api == "remnawave" or api == "marzban":
            # REMNAWAVE INTEGRATION
            db_userdata = await rq.get_full_username_info(name)

            if not db_userdata or db_userdata.get("rw_id") is None:
                logger.warning(f"User {name} not found in database or missing rw_id")
                return None

            rw_id = int(db_userdata["rw_id"])
            logger.debug(f"Updating RemnaWave user rw_id={rw_id}")

            buyer_nfo = await rem.update_user_by_id(
                rw_id,
                days=expire_days,
                limit_gb=limit,
                username=name,
                descr=description,
                squad_id=squad_id,
                external_squad_id=external_squad_id,
                status="active",
            )
            return buyer_nfo
        else:
            logger.warning(f"Unknown API provider: {api}")
            return None

    except Exception as e:
        logger.error(f"Error updating user in {api}: {e}")
        return None


async def detect_user_api_provider(tg_id: int,username: str) -> str:
    """
    Find the API provider for the given Telegram username.
    Return the provider name (marzban or remnawave), or None.
    """
    # Check the database first.
    api_provider = await rq.get_user_api_provider(username)
    if api_provider:
        return api_provider

    # If the database has no match, use the same resolver that verifies ownership.
    try:
        _, user_info = await resolve_remnawave_account(tg_id, username)
        if user_info:
            return "remnawave"
    except Exception as e:
        logger.warning("RemnaWave provider detection failed for tg_id=%s: %s", tg_id, e)

    return "none"


async def startup_user_dialog(message):
    username = message.from_user.username
    user_id = message.from_user.id

    lang = await get_user_lang(user_id)

    # Resolve the user's API provider and fetch their data in one pass.
    api_provider, user_info = await resolve_user(user_id, username)
    logger.debug("handler_type:%s, api_provider: %s", type(message).__name__, api_provider)

    if type(message).__name__ != "Message":
        message_func = message.message.edit_text
    else:
        message_func = message.answer

    if user_info == 404:
        logger.debug("User not found - starting main menu for newby")
        await main_menu(message_func, menu_type="new", user_id=user_id)
    else:
        logger.debug("User has been found - decide whats next")
        status = user_info.get("status")
        data_limit = user_info.get("data_limit")
        expire = user_info.get("expire")
        is_pro = status == "active" and data_limit is None

        # DISABLED: Marzban menu branch removed — all users go through RemnaWave flow
        # if api_provider == "marzban":
        #     if is_pro:
        #         text = lang.marzban_user_with_upgrade_option + lang.start_agreement
        #         await message_func(text, reply_markup=get_main_marzban_pro_localized(lang), parse_mode="HTML")
        #     else:
        #         text = lang.marzban_user_with_upgrade_option + lang.start_free + lang.start_agreement
        #         await message_func(text, reply_markup=get_main_marzban_free_localized(lang), parse_mode="HTML")

        if True:  # All users use RemnaWave flow
            # Get the remaining days to show in the menu.
            expire_days = await get_user_days(user_info)
            raw_data_limit = user_info.get("data_limit")

            # Use the numeric rw_id to count devices.
            db_user = await rq.get_full_username_info(username)
            rw_id = db_user.get("rw_id") if db_user else None

            # Show the standard menu for Remnawave users.
            if is_pro:
                logger.debug("User has an active Pro subscription on RemnaWave")
                await main_menu(message_func, menu_type="pro", user_id=user_id,
                                days=expire_days, data_limit=raw_data_limit,
                                link=user_info.get("subscription_url"), rw_id=rw_id)
            else:
                if status == "active":
                    logger.debug("User has an active Free subscription on RemnaWave")
                    await main_menu(message_func, menu_type="free", user_id=user_id,
                                    days=expire_days, data_limit=raw_data_limit,
                                    link=user_info.get("subscription_url"), rw_id=rw_id)
                else:
                    logger.debug("User has no active subscription on RemnaWave")
                    await main_menu(message_func, menu_type="new", user_id=user_id)


async def success_payment_handler(message: Message, callback: Message, tariff_days: int):
    """
    Unified handler for successful payment from any payment method (Stars, Crypto, etc.)
    Uses the subscription service for consistent message formatting and logic.
    """
    await deliver_subscription(
        message=message,
        username=callback.from_user.username,
        user_id=callback.from_user.id,
        days=tariff_days,
        subscription_type=SubscriptionType.PAID,
        payment_method="TG_STARS",
        data_limit_gb=None,  # Unlimited for paid subscription
        reset_strategy="no_reset",
    )


async def free_sub_handler(callback: CallbackQuery, free_days: int, free_limit: int, override: bool = False):
    """
    Unified handler for free subscription delivery.
    Uses the subscription service for consistent message formatting and logic.

    Args:
        callback: Callback query object
        free_days: Number of days for free subscription
        free_limit: Data limit in GB for free subscription
        override: Force override existing subscription
    """
    await deliver_subscription(
        message=callback,
        username=callback.from_user.username,
        user_id=callback.from_user.id,
        days=free_days,
        subscription_type=SubscriptionType.FREE,
        payment_method="FREE",
        data_limit_gb=free_limit,
        reset_strategy="month",
    )


async def subscription_info(callback: CallbackQuery):
    username = callback.from_user.username
    usrid = callback.from_user.id
    lang = await get_user_lang(usrid)
    # Determine the user's API provider.
    api_provider = await detect_user_api_provider(usrid, username)

    user_info = await get_user_info(username, api=api_provider)
    logger.debug("subscription_info for: %s", username)
    logger.debug("user_info: %s", user_info)
    sub_link = user_info["subscription_url"]
    status = user_info["status"]
    limit = user_info.get("data_limit")
    if user_info["expire"] is None:
        expire_day = "Unlimited"
    else:
        expire_day = await get_user_days(user_info)
    if status == "active" and limit is None:
        await callback.message.edit_text(
            lang.msg_pro_active.format(link=sub_link, days=expire_day),
            reply_markup=get_connect_localized(lang, sub_link))
    else:
        await callback.message.edit_text(
            lang.msg_free_active.format(link=sub_link, days=expire_day),
            reply_markup=get_connect_localized(lang, sub_link))


async def check_tg_subscription(bot: Bot, chat_id: int, user_id: int) -> bool:
    """
    Check the channel membership of user_id in chat_id using the supplied Bot instance.
    Return True if the user is subscribed.
    """
    try:
        member = await bot.get_chat_member(chat_id=int(chat_id), user_id=user_id)
        # Treat the 'member' status as a channel subscription.
        # Treat the 'restricted' and 'left' statuses as unsubscribed.
        return (member.status == ChatMemberStatus.MEMBER
                or member.status == ChatMemberStatus.CREATOR
                or member.status == ChatMemberStatus.ADMINISTRATOR)
    except Exception as e:
        logger.error(f"Ошибка при проверке подписки: {e}")
        return False

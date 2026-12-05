"""Aggregate reports for the read-only Dashboard MCP API."""

from datetime import datetime, timedelta

from common_db.models import CrmCampaign, CrmCampaignDelivery, Transaction, User
from common_db.repo import users
from sqlalchemy import and_, case, func, literal, or_, select, union_all

from .currency import NON_REVENUE_PAYMENT_METHODS, PAYMENT_CURRENCY, convert_to_rub
from .routers import stats


_CASH_METHODS = tuple(sorted(PAYMENT_CURRENCY.keys() - NON_REVENUE_PAYMENT_METHODS - {"FREE"}))
_BUCKETS = ("first", "repeat", "other")
_DELIVERY_STATES = ("sent", "partial", "failed", "skipped", "pending", "unknown")


def _cash_purchase():
    return and_(Transaction.payment_method.in_(_CASH_METHODS), Transaction.amount > 0)


async def user_segments(session):
    as_of = datetime.now().replace(microsecond=0)
    # A missing method or amount can obscure a real payment. Free and wallet
    # transactions cannot establish cash history, even if their amount is missing.
    uncertain = and_(
        or_(Transaction.amount.is_(None), Transaction.amount > 0),
        or_(
            Transaction.payment_method.is_(None),
            Transaction.payment_method.not_in((*NON_REVENUE_PAYMENT_METHODS, "FREE")),
        ),
    )
    history = select(
        Transaction.user_id,
        func.max(case((_cash_purchase(), 2), (uncertain, 1), else_=0)).label("evidence"),
    ).where(Transaction.order_status.in_(users.PAID_ORDER_STATUSES)).group_by(Transaction.user_id).subquery()
    active = User.id.in_(users.active_paid_user_ids_subquery(as_of)).label("active_paid")
    evidence = func.coalesce(history.c.evidence, 0).label("cash_evidence")
    query = select(active, evidence, func.count()).select_from(User).outerjoin(
        history, history.c.user_id == User.id
    ).group_by("active_paid", "cash_evidence")
    counts = {(active, level): count for active, level, count in await session.execute(query)}
    return {
        "as_of": as_of.isoformat(),
        "total": sum(counts.values()),
        "segments": [
            {"active_paid": active, "cash_history": label, "users": counts.get((active, level), 0)}
            for active in (True, False)
            for level, label in enumerate(("none_observed", "unknown", "confirmed"))
        ],
    }


def _daily_sales(start, end):
    day = datetime.fromisoformat(start).date()
    last = (datetime.fromisoformat(end) - timedelta(microseconds=1)).date()
    days = {}
    while day <= last:
        days[day.isoformat()] = {bucket: {"orders": 0, "revenue": 0.0} for bucket in _BUCKETS}
        day += timedelta(days=1)
    return days


async def sales_breakdown(session, rates, period):
    start, end = stats._period_range(period)
    prior, _ = stats._prev_range(start, end)
    windows = {"previous": _daily_sales(prior, start), "current": _daily_sales(start, end)}

    # Rank dated cash purchases before restricting the report to either window.
    # Historical orders with no timestamp make the first dated purchase ambiguous.
    tx = Transaction
    ranked = select(
        tx.transaction_id,
        func.row_number().over(
            partition_by=tx.user_id, order_by=(tx.created_at.asc().nulls_last(), tx.transaction_id)
        ).label("position"),
        func.count().filter(tx.created_at.is_(None)).over(partition_by=tx.user_id).label("undated"),
    ).where(
        tx.order_status.in_(users.PAID_ORDER_STATUSES), _cash_purchase(),
        or_(tx.created_at < end, tx.created_at.is_(None)),
    ).subquery()
    category = case(
        (ranked.c.position > 1, "repeat"),
        (and_(ranked.c.position == 1, ranked.c.undated == 0), "first"),
        else_="other",
    )
    window = case((tx.created_at >= start, "current"), else_="previous")
    day = func.substr(tx.created_at, 1, 10)
    query = select(
        window.label("period_window"), day.label("day"), category.label("category"),
        tx.payment_method, func.count(), func.sum(tx.amount),
    ).outerjoin(ranked, ranked.c.transaction_id == tx.transaction_id).where(
        tx.order_status.in_(users.PAID_ORDER_STATUSES), stats._revenue_payment_filter(),
        tx.created_at >= prior, tx.created_at < end,
    ).group_by("period_window", "day", "category", tx.payment_method)
    for window_name, date, bucket, method, count, amount in await session.execute(query):
        record = windows[window_name][date][bucket]
        record["orders"] += count
        record["revenue"] += convert_to_rub(float(amount or 0), method, rates)

    report = {"period": period, "currency": "RUB", "date_field": "created_at"}
    for name, days in windows.items():
        for values in days.values():
            for record in values.values():
                record["revenue"] = round(record["revenue"], 2)
        bounds = (prior, start) if name == "previous" else (start, end)
        report[name] = {
            "from": bounds[0], "to": bounds[1],
            "days": [{"date": date, **values} for date, values in days.items()],
        }
    return report


async def crm_delivery_summary(session, period, event_id):
    start, end = stats._period_range(period)
    query = select(CrmCampaign.id, CrmCampaign.event_id, CrmCampaign.status).where(
        CrmCampaign.created_at >= start, CrmCampaign.created_at < end,
    )
    if event_id is not None:
        query = query.where(CrmCampaign.event_id == event_id)
    campaigns = query.cte("campaigns")
    event = campaigns.c.event_id
    delivery = CrmCampaignDelivery
    # Count campaigns separately so multiple deliveries never multiply run counts.
    runs = select(event, literal("runs"), campaigns.c.status, func.count()).group_by(event, campaigns.c.status)
    outcomes = select(event, literal("deliveries"), delivery.message_status, func.count()).select_from(
        campaigns.join(delivery, delivery.campaign_id == campaigns.c.id)
    ).group_by(event, delivery.message_status)
    groups = {}
    for key, kind, status, count in await session.execute(union_all(runs, outcomes)):
        if key not in groups:
            groups[key] = {"event_id": key, "runs": {}, "deliveries": dict.fromkeys(_DELIVERY_STATES, 0)}
        counts = groups[key][kind]
        if kind == "deliveries" and status not in counts:
            status = "unknown"
        counts[status] = counts.get(status, 0) + count
    for group in groups.values():
        counts = group["deliveries"]
        errors = counts["partial"] + counts["failed"]
        attempts = counts["sent"] + errors
        group.update(attempts=attempts, errors=errors, error_rate=errors / attempts if attempts else None)
    return {
        "period": period, "from": start, "to": end, "date_field": "campaign.created_at",
        "items": [groups[key] for key in sorted(groups, key=lambda key: (key is None, key))],
    }

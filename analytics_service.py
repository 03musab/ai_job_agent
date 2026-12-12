"""
Founder Command Center analytics aggregation engine for AI JobSnap.

Cross-database (SQLite + PostgreSQL) via SQLAlchemy Core with:
- Single `day_bucket(col, dialect_name)` helper (`func.date` on SQLite, `func.date_trunc('day', ...)` on Postgres)
- Dynamic schema introspection (returns None for columns/tables that do not exist — never invents data)
- Zero-filled daily (or weekly for `all` when span > 90 days) UTC timeseries buckets
- Equal-length preceding-period delta percentages for `7d` and `30d` (None for `all`)
- 60-second in-memory TTL cache keyed by `(range, sections)` with `?refresh=1` bypass
- Server-side ATS lead fetch (`ats.jobsnap.me/api/leads`, 3s timeout) with local SQLite fallback
- Formula-injection-safe CSV export and email masking for UI payloads
"""

from __future__ import annotations

import csv
import datetime
import io
import json
import logging
import os
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    MetaData,
    String,
    Table,
    and_,
    asc,
    case,
    cast,
    create_engine,
    desc,
    func,
    inspect as sa_inspect,
    or_,
    select,
)
from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)

VALID_RANGES = ("7d", "30d", "all")
VALID_SECTIONS = ("core", "ats", "social")
CACHE_TTL_SECONDS = 60.0
CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

_CACHE_LOCK = threading.Lock()
_ANALYTICS_CACHE: Dict[Tuple[str, Tuple[str, ...], str], Tuple[float, Dict[str, Any]]] = {}


def clear_analytics_cache() -> None:
    """Clear the in-memory 60s analytics cache (used in tests and admin refresh)."""
    with _CACHE_LOCK:
        _ANALYTICS_CACHE.clear()


def normalize_range(raw: Optional[str]) -> str:
    val = (raw or "30d").strip().lower()
    return val if val in VALID_RANGES else "30d"


def parse_sections(raw: Optional[str]) -> Tuple[str, ...]:
    if not raw or not raw.strip():
        return VALID_SECTIONS
    requested = []
    for token in raw.split(","):
        clean = token.strip().lower()
        if clean in VALID_SECTIONS and clean not in requested:
            requested.append(clean)
    return tuple(requested) if requested else VALID_SECTIONS


def day_bucket(col: Any, dialect_name: str):
    """
    Single cross-DB date-bucketing helper:
    - SQLite: `func.date(col)`
    - PostgreSQL: `func.date_trunc('day', cast(col, DateTime))`
    """
    if (dialect_name or "").startswith("postgres"):
        return func.date_trunc("day", cast(col, DateTime))
    return func.date(col)


def _normalize_day_str(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, datetime.datetime):
        return val.date().isoformat()
    if isinstance(val, datetime.date):
        return val.isoformat()
    s = str(val).strip()
    if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-":
        return s[:10]
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.date().isoformat()
    except ValueError:
        return None


def _parse_utc_dt(val: Any) -> Optional[datetime.datetime]:
    if val is None:
        return None
    if isinstance(val, datetime.datetime):
        return val.astimezone(datetime.timezone.utc) if val.tzinfo else val.replace(tzinfo=datetime.timezone.utc)
    if isinstance(val, datetime.date):
        return datetime.datetime(val.year, val.month, val.day, tzinfo=datetime.timezone.utc)
    s = str(val).strip()
    if not s:
        return None
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.astimezone(datetime.timezone.utc) if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        if len(s) >= 10:
            try:
                d = datetime.date.fromisoformat(s[:10])
                return datetime.datetime(d.year, d.month, d.day, tzinfo=datetime.timezone.utc)
            except ValueError:
                return None
        return None


def mask_email(email: Optional[str]) -> str:
    """Mask an email for UI display as `ab***@domain.com`."""
    raw = (email or "").strip()
    if not raw or "@" not in raw:
        return "—"
    local, domain = raw.split("@", 1)
    if len(local) <= 2:
        prefix = local[:1]
    else:
        prefix = local[:2]
    return f"{prefix}***@{domain}"


def sanitize_csv_cell(value: Any) -> str:
    """Prefix cells starting with = + - @ tab or CR with a single quote to prevent formula injection."""
    if value is None:
        return ""
    text = str(value)
    if text and text[0] in CSV_FORMULA_PREFIXES:
        return "'" + text
    return text


def compute_delta_pct(current: Optional[float], previous: Optional[float], range_key: str) -> Optional[float]:
    """Compute % delta vs equal-length preceding period; None for `all` or when inputs are None."""
    if range_key == "all" or current is None or previous is None:
        return None
    if previous == 0:
        return 0.0 if current == 0 else 100.0
    return round(((current - previous) / float(previous)) * 100.0, 1)


def _window_bounds(
    range_key: str,
    now_utc: datetime.datetime,
) -> Tuple[Optional[datetime.datetime], datetime.datetime, Optional[datetime.datetime], Optional[datetime.datetime]]:
    """
    Returns `(start_utc, end_utc, prev_start_utc, prev_end_utc)` in UTC.
    For `7d` / `30d`: rolling N-day window ending at `now_utc`, with equal-length preceding window.
    For `all`: `start_utc = None`, `prev_start_utc = None`, `prev_end_utc = None`.
    """
    end_utc = now_utc
    if range_key == "7d":
        span = datetime.timedelta(days=7)
        start_utc = end_utc - span
        return start_utc, end_utc, start_utc - span, start_utc
    if range_key == "30d":
        span = datetime.timedelta(days=30)
        start_utc = end_utc - span
        return start_utc, end_utc, start_utc - span, start_utc
    return None, end_utc, None, None


def _build_zero_filled_series(
    daily_counts: Dict[str, int],
    range_key: str,
    now_utc: datetime.datetime,
) -> List[Dict[str, Any]]:
    """
    Zero-fill daily buckets for 7d/30d (and for `all` when span <= 90 days).
    For `all` when span > 90 days, aggregate into zero-filled Monday-aligned weekly buckets.
    """
    today = now_utc.date()
    if range_key == "7d":
        start_day = today - datetime.timedelta(days=6)
        return [
            {"d": (start_day + datetime.timedelta(days=i)).isoformat(), "n": int(daily_counts.get((start_day + datetime.timedelta(days=i)).isoformat(), 0))}
            for i in range(7)
        ]
    if range_key == "30d":
        start_day = today - datetime.timedelta(days=29)
        return [
            {"d": (start_day + datetime.timedelta(days=i)).isoformat(), "n": int(daily_counts.get((start_day + datetime.timedelta(days=i)).isoformat(), 0))}
            for i in range(30)
        ]

    # range_key == "all"
    if not daily_counts:
        return []
    parsed_days = sorted(datetime.date.fromisoformat(k) for k in daily_counts.keys())
    min_day = parsed_days[0]
    max_day = max(parsed_days[-1], today)
    span_days = (max_day - min_day).days

    if span_days > 90:
        # Weekly buckets (ISO Monday start date)
        week_counts: Dict[datetime.date, int] = {}
        for day_str, cnt in daily_counts.items():
            d = datetime.date.fromisoformat(day_str)
            monday = d - datetime.timedelta(days=d.weekday())
            week_counts[monday] = week_counts.get(monday, 0) + int(cnt)
        start_mon = min_day - datetime.timedelta(days=min_day.weekday())
        end_mon = max_day - datetime.timedelta(days=max_day.weekday())
        series: List[Dict[str, Any]] = []
        cur = start_mon
        while cur <= end_mon:
            series.append({"d": cur.isoformat(), "n": int(week_counts.get(cur, 0))})
            cur += datetime.timedelta(days=7)
        return series

    series = []
    cur = min_day
    while cur <= max_day:
        key = cur.isoformat()
        series.append({"d": key, "n": int(daily_counts.get(key, 0))})
        cur += datetime.timedelta(days=1)
    return series


def _reflect_table(engine: Engine, table_name: str) -> Optional[Table]:
    inspector = sa_inspect(engine)
    if not inspector.has_table(table_name):
        return None
    md = MetaData()
    cols = [Column(c["name"], c["type"]) for c in inspector.get_columns(table_name)]
    return Table(table_name, md, *cols)


def _is_native_date_col(col: Any) -> bool:
    return isinstance(getattr(col, "type", None), (DateTime, Date))


def _iso_text_expr(col: Any):
    """Normalize ISO-8601 text timestamps ('YYYY-MM-DD HH:MM:SS' or 'YYYY-MM-DDTHH:MM:SS') without unsafe CAST."""
    return func.replace(func.substr(func.trim(col), 1, 19), " ", "T")


def _valid_iso_text_cond(col: Any):
    return and_(
        col.is_not(None),
        func.substr(func.trim(col), 1, 10).like("____-__-__"),
    )


def _create_engine_for_path_or_url(path_or_url: str) -> Engine:
    raw = (path_or_url or "").strip()
    if raw.startswith("postgres://"):
        raw = raw.replace("postgres://", "postgresql+psycopg2://", 1)
    elif raw.startswith("postgresql://"):
        raw = raw.replace("postgresql://", "postgresql+psycopg2://", 1)
    if raw.startswith(("postgresql+psycopg2://", "postgresql+psycopg://", "sqlite:///")):
        return create_engine(raw, pool_pre_ping=True)
    return create_engine(f"sqlite:///{Path(raw).resolve().as_posix()}", pool_pre_ping=True)


def build_engines(
    jobs_db_path: str = "jobs.db",
    outreach_db_path: str = "outreach.db",
    database_url: Optional[str] = None,
) -> Tuple[Engine, Engine, bool]:
    """Return `(jobs_engine, outreach_engine, owns_engines)` for SQLite or PostgreSQL."""
    url = (database_url if database_url is not None else os.environ.get("DATABASE_URL") or "").strip()
    if url and not url.startswith("sqlite:"):
        eng = _create_engine_for_path_or_url(url)
        return eng, eng, True
    jobs_eng = _create_engine_for_path_or_url(jobs_db_path)
    if os.path.abspath(jobs_db_path) == os.path.abspath(outreach_db_path):
        return jobs_eng, jobs_eng, True
    outreach_eng = _create_engine_for_path_or_url(outreach_db_path)
    return jobs_eng, outreach_eng, True


def _in_range_filter(col: Any, start_utc: Optional[datetime.datetime], end_utc: datetime.datetime, dialect_name: str):
    if _is_native_date_col(col):
        end_v = end_utc.replace(tzinfo=None)
        conds = [col.is_not(None), col <= end_v]
        if start_utc is not None:
            conds.append(col >= start_utc.replace(tzinfo=None))
        return and_(*conds)

    expr = _iso_text_expr(col)
    end_s = end_utc.replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S")
    conds = [_valid_iso_text_cond(col), expr <= end_s]
    if start_utc is not None:
        start_s = start_utc.replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S")
        conds.append(expr >= start_s)
    return and_(*conds)


def _in_prev_range_filter(col: Any, prev_start: datetime.datetime, prev_end: datetime.datetime, dialect_name: str):
    if _is_native_date_col(col):
        return and_(
            col.is_not(None),
            col >= prev_start.replace(tzinfo=None),
            col < prev_end.replace(tzinfo=None),
        )

    expr = _iso_text_expr(col)
    ps = prev_start.replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S")
    pe = prev_end.replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S")
    return and_(_valid_iso_text_cond(col), expr >= ps, expr < pe)


def aggregate_core_section(
    jobs_engine: Engine,
    outreach_engine: Engine,
    range_key: str,
    now_utc: Optional[datetime.datetime] = None,
    mask_emails: bool = True,
) -> Dict[str, Any]:
    """Aggregate core database KPIs, timeseries, breakdowns, referrals, and ops queues."""
    now_utc = now_utc or datetime.datetime.now(datetime.timezone.utc)
    start_utc, end_utc, prev_start, prev_end = _window_bounds(range_key, now_utc)
    j_dialect = jobs_engine.dialect.name
    o_dialect = outreach_engine.dialect.name

    kpis: Dict[str, Dict[str, Any]] = {}
    null_reasons: Dict[str, str] = {}
    signups_series: List[Dict[str, Any]] = []
    roles_breakdown: List[Dict[str, Any]] = []
    auth_breakdown: List[Dict[str, Any]] = []
    app_funnel: List[Dict[str, Any]] = []
    leaderboard: List[Dict[str, Any]] = []
    verification_queue: List[Dict[str, Any]] = []
    recent_bugs: List[Dict[str, Any]] = []
    users_directory: List[Dict[str, Any]] = []
    job_sources: List[Dict[str, Any]] = []
    recent_jobs: List[Dict[str, Any]] = []
    inventory_counts: Dict[str, int] = {}

    users_t = _reflect_table(jobs_engine, "users")
    referrals_t = _reflect_table(jobs_engine, "user_referrals")
    jobs_t = _reflect_table(jobs_engine, "jobs")
    apps_t = _reflect_table(jobs_engine, "job_applications")
    companies_t = _reflect_table(jobs_engine, "companies")
    bugs_t = _reflect_table(jobs_engine, "bug_reports")
    search_profiles_t = _reflect_table(jobs_engine, "search_profiles")
    job_statuses_t = _reflect_table(jobs_engine, "user_job_statuses")
    early_pro_t = _reflect_table(jobs_engine, "early_access_pro_emails")
    outreach_t = _reflect_table(outreach_engine, "outreach_logs")
    contacts_t = _reflect_table(outreach_engine, "contacts")
    global_contacts_t = _reflect_table(outreach_engine, "global_hiring_contacts")
    campaigns_t = _reflect_table(outreach_engine, "campaigns")

    with jobs_engine.connect() as conn:
        # 1. Users KPIs + breakdowns + optional signups timeseries
        if users_t is not None:
            u_cols = set(users_t.c.keys())
            has_created = "created_at" in u_cols
            active_col_name = "last_login_at" if "last_login_at" in u_cols else ("last_seen_at" if "last_seen_at" in u_cols else None)
            has_status = "account_status" in u_cols
            has_pro = "is_pro" in u_cols
            has_google = "google_sub" in u_cols
            has_role = "role" in u_cols

            verified_cond = (
                func.lower(func.coalesce(users_t.c.account_status, "active")) == "active"
                if has_status
                else (users_t.c.id.is_not(None))
            )
            if has_pro:
                is_pro_true = (
                    users_t.c.is_pro.is_(True)
                    if isinstance(getattr(users_t.c.is_pro, "type", None), Boolean)
                    else (func.lower(cast(users_t.c.is_pro, String)).in_(("1", "true", "t")))
                )
                pro_cond = and_(is_pro_true, verified_cond)
            else:
                pro_cond = users_t.c.id < 0

            agg_cols = [
                func.count(users_t.c.id).label("total_users"),
                func.sum(case((verified_cond, 1), else_=0)).label("verified_users"),
                func.sum(case((pro_cond, 1), else_=0)).label("pro_members"),
            ]

            if has_created:
                cur_u_cond = _in_range_filter(users_t.c.created_at, start_utc, end_utc, j_dialect)
                agg_cols.append(func.sum(case((cur_u_cond, 1), else_=0)).label("new_users"))
                if prev_start is not None and prev_end is not None:
                    prev_u_cond = _in_prev_range_filter(users_t.c.created_at, prev_start, prev_end, j_dialect)
                    agg_cols.append(func.sum(case((prev_u_cond, 1), else_=0)).label("prev_new_users"))

            if active_col_name:
                act_cutoff = now_utc - datetime.timedelta(days=7)
                act_cond = _in_range_filter(users_t.c[active_col_name], act_cutoff, now_utc, j_dialect)
                agg_cols.append(func.sum(case((act_cond, 1), else_=0)).label("active_users"))

            u_row = conn.execute(select(*agg_cols)).mappings().one()
            total_users = int(u_row["total_users"] or 0)
            verified_users = int(u_row["verified_users"] or 0)
            pro_members = int(u_row["pro_members"] or 0)
            ver_rate = round((verified_users / total_users) * 100.0, 1) if total_users > 0 else 0.0

            new_users_val = int(u_row["new_users"] or 0) if has_created else None
            prev_new_users_val = int(u_row["prev_new_users"] or 0) if (has_created and prev_start is not None) else None
            if not has_created:
                null_reasons["new_users"] = "users table has no created_at column"
                null_reasons["signups_timeseries"] = "users table has no created_at column"

            active_users_val = int(u_row["active_users"] or 0) if active_col_name else None
            if not active_col_name:
                null_reasons["active_users"] = "users table has neither last_login_at nor last_seen_at column"

            kpis["total_users"] = {"value": total_users, "delta_pct": None}
            kpis["new_users"] = {
                "value": new_users_val,
                "delta_pct": compute_delta_pct(new_users_val, prev_new_users_val, range_key),
                "reason": null_reasons.get("new_users"),
            }
            kpis["active_users"] = {
                "value": active_users_val,
                "delta_pct": None,
                "reason": null_reasons.get("active_users"),
            }
            kpis["verification_rate"] = {"value": ver_rate, "delta_pct": None}
            kpis["pro_members"] = {"value": pro_members, "delta_pct": None}

            # Signups timeseries (single grouped query if created_at exists)
            if has_created:
                b_expr = day_bucket(users_t.c.created_at, j_dialect).label("bucket")
                s_q = (
                    select(b_expr, func.count(users_t.c.id).label("cnt"))
                    .where(_in_range_filter(users_t.c.created_at, start_utc, end_utc, j_dialect))
                    .group_by(b_expr)
                )
                day_map: Dict[str, int] = {}
                for row in conn.execute(s_q):
                    d_str = _normalize_day_str(row[0])
                    if d_str:
                        day_map[d_str] = day_map.get(d_str, 0) + int(row[1] or 0)
                signups_series = _build_zero_filled_series(day_map, range_key, now_utc)

            # Roles breakdown (single grouped query)
            if has_role:
                r_expr = func.lower(func.coalesce(users_t.c.role, "seeker")).label("role")
                r_rows = conn.execute(
                    select(r_expr, func.count(users_t.c.id).label("cnt"))
                    .group_by(r_expr)
                    .order_by(desc("cnt"), asc(r_expr))
                ).all()
                roles_breakdown = [{"label": str(r[0]), "count": int(r[1] or 0)} for r in r_rows]

            # Auth methods breakdown (single grouped query)
            if has_google:
                auth_expr = case(
                    (and_(users_t.c.google_sub.is_not(None), func.length(func.trim(users_t.c.google_sub)) > 0), "google"),
                    else_="email_password",
                ).label("method")
                a_rows = conn.execute(
                    select(auth_expr, func.count(users_t.c.id).label("cnt"))
                    .group_by(auth_expr)
                    .order_by(desc("cnt"))
                ).all()
                auth_breakdown = [{"label": str(r[0]), "count": int(r[1] or 0)} for r in a_rows]
        else:
            for k in ("total_users", "new_users", "active_users", "verification_rate", "pro_members"):
                kpis[k] = {"value": None, "delta_pct": None, "reason": "users table does not exist"}

        # 2. Referrals & Pro via referral (single grouped query)
        if referrals_t is not None and users_t is not None:
            u_referrer = users_t.alias("u_referrer")
            u_referred = users_t.alias("u_referred")
            qualifying_cond = (
                func.lower(func.coalesce(u_referred.c.account_status, "active")) == "active"
                if "account_status" in users_t.c
                else u_referred.c.id.is_not(None)
            )
            tie_col = u_referrer.c.created_at if "created_at" in users_t.c else u_referrer.c.id
            ref_q = (
                select(
                    u_referrer.c.id.label("uid"),
                    u_referrer.c.username.label("name"),
                    func.count(referrals_t.c.id).label("cnt"),
                    tie_col.label("tie_key"),
                )
                .select_from(
                    referrals_t
                    .join(u_referrer, referrals_t.c.referrer_user_id == u_referrer.c.id)
                    .join(u_referred, referrals_t.c.referred_user_id == u_referred.c.id)
                )
                .where(qualifying_cond)
                .group_by(u_referrer.c.id, u_referrer.c.username, tie_col)
                .order_by(desc("cnt"), asc("tie_key"), asc(u_referrer.c.id))
            )
            ref_rows = conn.execute(ref_q).mappings().all()
            pro_via_ref = sum(1 for r in ref_rows if int(r["cnt"] or 0) >= 2)
            kpis["pro_via_referral"] = {"value": pro_via_ref, "delta_pct": None}
            leaderboard = [
                {
                    "name": str(r["name"]),
                    "count": int(r["cnt"] or 0),
                    "progress": round(min(int(r["cnt"] or 0), 2) / 2.0, 2),
                }
                for r in ref_rows[:10]
            ]
        else:
            kpis["pro_via_referral"] = {"value": None, "delta_pct": None, "reason": "user_referrals table does not exist"}

        # 3. Jobs tracked
        if jobs_t is not None:
            has_found = "found_date" in jobs_t.c
            j_cols = [func.count(jobs_t.c.id).label("total_jobs")]
            if has_found and prev_start is not None and prev_end is not None:
                cur_j = _in_range_filter(jobs_t.c.found_date, start_utc, end_utc, j_dialect)
                prev_j = _in_prev_range_filter(jobs_t.c.found_date, prev_start, prev_end, j_dialect)
                j_cols.append(func.sum(case((cur_j, 1), else_=0)).label("cur_jobs"))
                j_cols.append(func.sum(case((prev_j, 1), else_=0)).label("prev_jobs"))
            j_row = conn.execute(select(*j_cols)).mappings().one()
            j_delta = (
                compute_delta_pct(int(j_row["cur_jobs"] or 0), int(j_row["prev_jobs"] or 0), range_key)
                if (has_found and prev_start is not None)
                else None
            )
            kpis["jobs"] = {"value": int(j_row["total_jobs"] or 0), "delta_pct": j_delta}
        else:
            kpis["jobs"] = {"value": None, "delta_pct": None, "reason": "jobs table does not exist"}

        # 4. Applications in range + application funnel (grouped query)
        if apps_t is not None and "applied_date" in apps_t.c:
            cur_a_cond = _in_range_filter(apps_t.c.applied_date, start_utc, end_utc, j_dialect)
            a_cols = [func.sum(case((cur_a_cond, 1), else_=0)).label("cur_apps")]
            if prev_start is not None and prev_end is not None:
                prev_a_cond = _in_prev_range_filter(apps_t.c.applied_date, prev_start, prev_end, j_dialect)
                a_cols.append(func.sum(case((prev_a_cond, 1), else_=0)).label("prev_apps"))
            a_row = conn.execute(select(*a_cols)).mappings().one()
            cur_apps = int(a_row["cur_apps"] or 0)
            prev_apps = int(a_row["prev_apps"] or 0) if prev_start is not None else None
            kpis["applications"] = {
                "value": cur_apps,
                "delta_pct": compute_delta_pct(cur_apps, prev_apps, range_key),
            }

            st_expr = func.lower(func.coalesce(apps_t.c.status, "applied")).label("status")
            f_rows = conn.execute(
                select(st_expr, func.count(apps_t.c.id).label("cnt"))
                .where(cur_a_cond)
                .group_by(st_expr)
                .order_by(desc("cnt"), asc(st_expr))
            ).all()
            app_funnel = [{"label": str(r[0]), "count": int(r[1] or 0)} for r in f_rows]
        else:
            kpis["applications"] = {"value": None, "delta_pct": None, "reason": "job_applications table or applied_date column missing"}

        # 5. Company verification queue & pending count
        if companies_t is not None and "verification_status" in companies_t.c:
            pending_cond = func.lower(func.coalesce(companies_t.c.verification_status, "")).in_(("pending", "pending_review"))
            pend_count = conn.execute(select(func.count(companies_t.c.id)).where(pending_cond)).scalar() or 0
            kpis["pending_verifications"] = {"value": int(pend_count), "delta_pct": None}

            q_cols = [
                companies_t.c.id,
                companies_t.c.recruiter_id,
                companies_t.c.company_name,
                companies_t.c.verification_status,
                companies_t.c.verification_method,
                companies_t.c.work_email,
                companies_t.c.created_at,
            ]
            if users_t is not None:
                vq = (
                    select(*q_cols, users_t.c.username.label("recruiter_username"))
                    .select_from(companies_t.outerjoin(users_t, companies_t.c.recruiter_id == users_t.c.id))
                    .where(pending_cond)
                    .order_by(desc(companies_t.c.id))
                    .limit(5)
                )
            else:
                vq = select(*q_cols).where(pending_cond).order_by(desc(companies_t.c.id)).limit(5)
            for r in conn.execute(vq).mappings().all():
                verification_queue.append({
                    "id": int(r["id"]),
                    "recruiter_id": int(r["recruiter_id"]),
                    "company_name": str(r["company_name"] or ""),
                    "recruiter_username": str(r.get("recruiter_username") or ""),
                    "status": str(r["verification_status"] or "pending_review"),
                    "method": str(r["verification_method"] or ""),
                    "work_email": mask_email(r["work_email"]) if mask_emails else str(r["work_email"] or ""),
                    "created_at": str(r["created_at"] or ""),
                })
        else:
            kpis["pending_verifications"] = {"value": None, "delta_pct": None, "reason": "companies table or verification_status column missing"}

        # 6. Bug reports (open_bugs is null if bug_reports has no status column; still list top 5 recent)
        if bugs_t is not None:
            has_bug_status = "status" in bugs_t.c
            if has_bug_status:
                open_cond = func.lower(func.coalesce(bugs_t.c.status, "open")) != "resolved"
                open_cnt = conn.execute(select(func.count(bugs_t.c.id)).where(open_cond)).scalar() or 0
                kpis["open_bugs"] = {"value": int(open_cnt), "delta_pct": None}
            else:
                null_reasons["open_bugs"] = "bug_reports table has no status column to distinguish resolved vs open bugs"
                kpis["open_bugs"] = {"value": None, "delta_pct": None, "reason": null_reasons["open_bugs"]}

            b_select = [
                bugs_t.c.id,
                bugs_t.c.username,
                bugs_t.c.user_email,
                bugs_t.c.category,
                bugs_t.c.description,
                bugs_t.c.page_url,
                bugs_t.c.created_at,
            ]
            if has_bug_status:
                b_select.append(bugs_t.c.status)
            for r in conn.execute(select(*b_select).order_by(desc(bugs_t.c.id)).limit(5)).mappings().all():
                recent_bugs.append({
                    "id": int(r["id"]),
                    "username": str(r["username"] or "anonymous"),
                    "email": mask_email(r["user_email"]) if mask_emails else str(r["user_email"] or ""),
                    "category": str(r["category"] or "Other"),
                    "description": str(r["description"] or "")[:180],
                    "page_url": str(r["page_url"] or ""),
                    "status": str(r["status"]) if has_bug_status and r.get("status") else None,
                    "created_at": str(r["created_at"] or ""),
                })
        else:
            kpis["open_bugs"] = {"value": None, "delta_pct": None, "reason": "bug_reports table does not exist"}

        # 6b. Full Users Directory (ordered newest first, emails masked in UI JSON / unmasked in CSV)
        if users_t is not None:
            u_cols = set(users_t.c.keys())
            dir_cols = [users_t.c.id, users_t.c.username]
            for opt_col in ("email", "role", "account_status", "is_pro", "onboarding_completed", "google_sub", "referral_code", "created_at", "last_login_at"):
                if opt_col in u_cols:
                    dir_cols.append(users_t.c[opt_col])
            for r in conn.execute(select(*dir_cols).order_by(desc(users_t.c.id)).limit(250)).mappings().all():
                raw_email = str(r.get("email") or "")
                g_sub = str(r.get("google_sub") or "").strip()
                raw_pro = r.get("is_pro")
                is_pro_flag = str(raw_pro).lower() in ("1", "true", "t") if raw_pro is not None else False
                raw_onb = r.get("onboarding_completed")
                onb_flag = str(raw_onb).lower() in ("1", "true", "t") if raw_onb is not None else True
                users_directory.append({
                    "id": int(r["id"]),
                    "username": str(r["username"] or ""),
                    "email": mask_email(raw_email) if mask_emails else raw_email,
                    "role": str(r.get("role") or "seeker"),
                    "auth_method": "google" if g_sub else "email_password",
                    "account_status": str(r.get("account_status") or "active"),
                    "is_pro": is_pro_flag,
                    "onboarding_completed": onb_flag,
                    "referral_code": str(r.get("referral_code") or ""),
                    "created_at": str(r.get("created_at") or ""),
                    "last_login_at": str(r.get("last_login_at") or ""),
                })

        # 6c. Job Sources & Recent Tracked Jobs
        if jobs_t is not None:
            j_cols_set = set(jobs_t.c.keys())
            if "source" in j_cols_set:
                src_expr = func.coalesce(func.nullif(func.trim(jobs_t.c.source), ""), "Unknown").label("src")
                for srow in conn.execute(select(src_expr, func.count(jobs_t.c.id).label("cnt")).group_by(src_expr).order_by(desc("cnt"), asc(src_expr)).limit(8)).all():
                    job_sources.append({"source": str(srow[0]), "count": int(srow[1] or 0)})
            rj_cols = [jobs_t.c.id]
            for opt_col in ("title", "company", "location", "source", "relevance_score", "found_date", "status"):
                if opt_col in j_cols_set:
                    rj_cols.append(jobs_t.c[opt_col])
            for jr in conn.execute(select(*rj_cols).order_by(desc(jobs_t.c.id)).limit(12)).mappings().all():
                rel = jr.get("relevance_score")
                recent_jobs.append({
                    "id": int(jr["id"]),
                    "title": str(jr.get("title") or "Untitled role"),
                    "company": str(jr.get("company") or "Unknown"),
                    "location": str(jr.get("location") or ""),
                    "source": str(jr.get("source") or "Unknown"),
                    "relevance_score": round(float(rel), 1) if rel is not None else None,
                    "found_date": str(jr.get("found_date") or ""),
                    "status": str(jr.get("status") or "new"),
                })

        # 6d. Core Platform Inventory counts
        for label_k, tbl_obj in (
            ("search_profiles", search_profiles_t),
            ("tracked_job_statuses", job_statuses_t),
            ("early_access_pro_whitelist", early_pro_t),
            ("companies", companies_t),
            ("bug_reports", bugs_t),
        ):
            if tbl_obj is not None:
                inventory_counts[label_k] = int(conn.execute(select(func.count(tbl_obj.c.id))).scalar() or 0)

    # 7. Outreach sent (in range, status = 'sent') + Outreach Inventory counts
    if any(t is not None for t in (outreach_t, contacts_t, global_contacts_t, campaigns_t)):
        with outreach_engine.connect() as oconn:
            for label_k, tbl_obj in (
                ("outreach_contacts", contacts_t),
                ("global_hiring_contacts", global_contacts_t),
                ("outreach_campaigns", campaigns_t),
            ):
                if tbl_obj is not None:
                    inventory_counts[label_k] = int(oconn.execute(select(func.count(tbl_obj.c.id))).scalar() or 0)
            if outreach_t is not None and "sent_date" in outreach_t.c and "status" in outreach_t.c:
                sent_cond = func.lower(func.coalesce(outreach_t.c.status, "")) == "sent"
                cur_o_cond = and_(sent_cond, _in_range_filter(outreach_t.c.sent_date, start_utc, end_utc, o_dialect))
                o_cols = [func.sum(case((cur_o_cond, 1), else_=0)).label("cur_sent")]
                if prev_start is not None and prev_end is not None:
                    prev_o_cond = and_(sent_cond, _in_prev_range_filter(outreach_t.c.sent_date, prev_start, prev_end, o_dialect))
                    o_cols.append(func.sum(case((prev_o_cond, 1), else_=0)).label("prev_sent"))
                o_row = oconn.execute(select(*o_cols)).mappings().one()
                cur_sent = int(o_row["cur_sent"] or 0)
                prev_sent = int(o_row["prev_sent"] or 0) if prev_start is not None else None
                kpis["outreach_sent"] = {
                    "value": cur_sent,
                    "delta_pct": compute_delta_pct(cur_sent, prev_sent, range_key),
                }
            else:
                kpis["outreach_sent"] = {"value": None, "delta_pct": None, "reason": "outreach_logs table or sent_date/status column missing"}
    else:
        kpis["outreach_sent"] = {"value": None, "delta_pct": None, "reason": "outreach_logs table or sent_date/status column missing"}

    return {
        "kpis": kpis,
        "timeseries": {"signups": signups_series},
        "breakdowns": {
            "roles": roles_breakdown,
            "auth_methods": auth_breakdown,
            "application_funnel": app_funnel,
        },
        "referrals": {"leaderboard": leaderboard},
        "ops": {
            "verification_queue": verification_queue,
            "bugs": recent_bugs,
        },
        "directory": {
            "users": users_directory,
        },
        "inventory": {
            "counts": inventory_counts,
            "job_sources": job_sources,
            "recent_jobs": recent_jobs,
        },
        "null_reasons": null_reasons,
    }


def _read_db_marketing_leads(engine: Optional[Engine]) -> Tuple[bool, List[Dict[str, Any]]]:
    """Read `marketing_leads` rows directly from the main app's Postgres or SQLite engine."""
    if engine is None:
        return False, []
    try:
        leads_t = _reflect_table(engine, "marketing_leads")
        if leads_t is None:
            return False, []
        col_names = [
            c for c in ("id", "email", "full_name", "target_role", "ats_score", "source", "created_at")
            if c in leads_t.c
        ]
        if "email" not in col_names:
            return False, []
        order_col = leads_t.c.id if "id" in leads_t.c else leads_t.c.email
        with engine.connect() as conn:
            rows = conn.execute(
                select(*[leads_t.c[c] for c in col_names]).order_by(desc(order_col))
            ).mappings().all()
        return True, [dict(r) for r in rows]
    except Exception as exc:
        logger.warning("Shared DB marketing_leads read failed: %s", exc)
        return False, []


def _merge_ats_rows(*sources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Merge ATS lead lists across DB, remote API, and local SQLite, keeping newest entry per email."""
    by_email: Dict[str, Dict[str, Any]] = {}
    no_email: List[Dict[str, Any]] = []
    for rows in sources:
        for r in rows or []:
            email_key = str(r.get("email") or "").strip().lower()
            if not email_key:
                no_email.append(dict(r))
                continue
            existing = by_email.get(email_key)
            if existing is None:
                by_email[email_key] = dict(r)
                continue
            new_dt = _parse_utc_dt(r.get("created_at")) or datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
            old_dt = _parse_utc_dt(existing.get("created_at")) or datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
            if new_dt >= old_dt:
                merged = dict(existing)
                merged.update({k: v for k, v in r.items() if v not in (None, "")})
                by_email[email_key] = merged
    return list(by_email.values()) + no_email


def _validate_http_url(url: str) -> str:
    """Reject non-http(s) URL schemes (e.g. file://, ftp://) before outbound urllib fetches."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Unsupported URL scheme or host for outbound fetch: {parsed.scheme!r}")
    return url


def _fetch_ats_rows(
    remote_url: Optional[str] = None,
    admin_key: Optional[str] = None,
    local_leads_db: Optional[Path] = None,
    db_engine: Optional[Engine] = None,
    timeout_s: float = 6.0,
) -> Tuple[str, List[Dict[str, Any]]]:
    """
    Fetch & merge ATS leads from:
      1. Remote `ats.jobsnap.me/api/leads` (when GROWTH_ADMIN_KEY is configured)
      2. Main app's shared Postgres / SQLite `marketing_leads` table (`db_engine`)
      3. Local `marketing/growth_site/leads.db` fallback
    Returns `(source, merged_rows)` where `source` is `"remote"`, `"database"`, `"local"`, or `"unavailable"`.
    """
    url = (remote_url if remote_url is not None else os.environ.get("ATS_LEADS_API_URL", "https://ats.jobsnap.me/api/leads")).strip()
    key = (admin_key if admin_key is not None else (os.environ.get("GROWTH_ADMIN_KEY") or os.environ.get("ATS_SYNC_SECRET") or "")).strip()

    remote_ok = False
    remote_rows: List[Dict[str, Any]] = []
    if url and key:
        try:
            _validate_http_url(url)
            req = urllib.request.Request(
                url,
                headers={"X-Admin-Key": key, "Accept": "application/json", "User-Agent": "AIJobSnap-AdminAnalytics/1.0"},
            )
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # nosec B310
                if resp.status == 200:
                    payload = json.loads(resp.read().decode("utf-8"))
                    leads = payload.get("leads") if isinstance(payload, dict) else None
                    if isinstance(leads, list):
                        remote_ok = True
                        remote_rows = leads
        except Exception as exc:
            logger.info("Remote ATS leads fetch failed (%s); falling back to shared/local DB.", exc)

    db_ok, db_rows = _read_db_marketing_leads(db_engine)

    local_ok = False
    local_rows: List[Dict[str, Any]] = []
    db_path = local_leads_db or (Path(__file__).resolve().parent / "marketing" / "growth_site" / "leads.db")
    if db_path.is_file():
        try:
            conn = sqlite3.connect(str(db_path), timeout=3)
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    "SELECT id, email, full_name, target_role, ats_score, source, created_at "
                    "FROM marketing_leads ORDER BY id DESC"
                ).fetchall()
                local_ok = True
                local_rows = [dict(r) for r in rows]
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("Local ATS leads DB read failed: %s", exc)

    if remote_ok or db_ok or local_ok:
        merged = _merge_ats_rows(local_rows, db_rows, remote_rows)
        if remote_ok:
            source = "remote"
        elif db_ok:
            source = "database"
        else:
            source = "local"
        return source, merged

    return "unavailable", []


def aggregate_ats_section(
    range_key: str,
    now_utc: Optional[datetime.datetime] = None,
    remote_url: Optional[str] = None,
    admin_key: Optional[str] = None,
    local_leads_db: Optional[Path] = None,
    db_engine: Optional[Engine] = None,
    mask_emails: bool = True,
    max_recent: Optional[int] = 10,
) -> Dict[str, Any]:
    """Aggregate ATS lead magnet KPIs, zero-filled timeseries, top roles, and recent leads."""
    now_utc = now_utc or datetime.datetime.now(datetime.timezone.utc)
    start_utc, end_utc, prev_start, prev_end = _window_bounds(range_key, now_utc)
    source, all_rows = _fetch_ats_rows(
        remote_url=remote_url,
        admin_key=admin_key,
        local_leads_db=local_leads_db,
        db_engine=db_engine,
        timeout_s=6.0,
    )

    if source == "unavailable":
        return {
            "kpis": {
                "ats_leads": {"value": None, "delta_pct": None, "reason": "ATS leads source unreachable and no marketing_leads table or leads.db found"},
                "ats_avg_score": {"value": None, "delta_pct": None, "reason": "ATS leads source unreachable and no marketing_leads table or leads.db found"},
            },
            "timeseries": {"ats_leads": []},
            "ats": {"source": "unavailable", "total_all_time": 0, "top_roles": [], "recent": [], "all_leads": []},
        }

    in_range: List[Dict[str, Any]] = []
    prev_count = 0
    prev_scores: List[float] = []
    daily_counts: Dict[str, int] = {}

    for r in all_rows:
        dt = _parse_utc_dt(r.get("created_at"))
        if dt is None:
            if range_key == "all":
                in_range.append(r)
            continue
        if dt <= end_utc and (start_utc is None or dt >= start_utc):
            in_range.append(r)
            d_key = dt.date().isoformat()
            daily_counts[d_key] = daily_counts.get(d_key, 0) + 1
        elif prev_start is not None and prev_end is not None and prev_start <= dt < prev_end:
            prev_count += 1
            if r.get("ats_score") is not None:
                try:
                    prev_scores.append(float(r["ats_score"]))
                except (TypeError, ValueError):
                    pass

    scores = []
    role_counter: Counter = Counter()
    for r in in_range:
        if r.get("ats_score") is not None:
            try:
                scores.append(float(r["ats_score"]))
            except (TypeError, ValueError):
                pass
        role_name = (str(r.get("target_role") or "").strip() or "Unspecified")
        role_counter[role_name] += 1

    avg_score = round(sum(scores) / len(scores), 1) if scores else None
    prev_avg = round(sum(prev_scores) / len(prev_scores), 1) if prev_scores else None

    recent_sorted = sorted(
        in_range,
        key=lambda x: (_parse_utc_dt(x.get("created_at")) or datetime.datetime.min.replace(tzinfo=datetime.timezone.utc), int(x.get("id") or 0)),
        reverse=True,
    )
    recent_slice = recent_sorted if max_recent is None else recent_sorted[:max_recent]
    def _format_lead(r: Dict[str, Any]) -> Dict[str, Any]:
        raw_email = str(r.get("email") or "")
        return {
            "email": mask_email(raw_email) if mask_emails else raw_email,
            "full_name": str(r.get("full_name") or ""),
            "target_role": str(r.get("target_role") or "Unspecified"),
            "ats_score": int(r["ats_score"]) if r.get("ats_score") is not None else None,
            "source": str(r.get("source") or "free_resume_check"),
            "created_at": str(r.get("created_at") or ""),
        }

    recent_out = [_format_lead(r) for r in recent_slice]
    all_sorted = sorted(
        all_rows,
        key=lambda x: (_parse_utc_dt(x.get("created_at")) or datetime.datetime.min.replace(tzinfo=datetime.timezone.utc), int(x.get("id") or 0)),
        reverse=True,
    )
    all_out = [_format_lead(r) for r in (all_sorted if max_recent is None else all_sorted[:max(max_recent, 200)])]

    return {
        "kpis": {
            "ats_leads": {
                "value": len(in_range),
                "delta_pct": compute_delta_pct(len(in_range), prev_count if prev_start is not None else None, range_key),
            },
            "ats_avg_score": {
                "value": avg_score,
                "delta_pct": compute_delta_pct(avg_score, prev_avg, range_key),
                "reason": "No ATS leads in selected range" if avg_score is None else None,
            },
        },
        "timeseries": {
            "ats_leads": _build_zero_filled_series(daily_counts, range_key, now_utc),
        },
        "ats": {
            "source": source,
            "total_all_time": len(all_rows),
            "top_roles": [{"role": role, "count": cnt} for role, cnt in role_counter.most_common(6)],
            "recent": recent_out,
            "all_leads": all_out,
        },
    }


def aggregate_social_section(
    schedule_path: Optional[Path] = None,
    reddit_emailed_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Read real social/Reddit pipeline state from:
    1. Live Meta Graph API (Instagram / Threads) when IG_ACCESS_TOKEN+IG_USER_ID or THREADS_ACCESS_TOKEN are set.
    2. Local n8n schedule & Reddit radar tracking files if present.
    Returns `{"status": "not_connected", "items": []}` when neither exists (no placeholders).
    """
    repo_root = Path(__file__).resolve().parent
    sched_file = schedule_path or (repo_root / "marketing" / "n8n" / "schedule_week1.json")
    reddit_file = reddit_emailed_path or (repo_root / "marketing" / "reddit" / "emailed_posts.json")

    items: List[Dict[str, Any]] = []
    connected = False

    # 1. Live Instagram Graph API if configured in env
    ig_token = (os.environ.get("IG_ACCESS_TOKEN") or "").strip()
    ig_uid = (os.environ.get("IG_USER_ID") or "").strip()
    if ig_token and ig_uid:
        try:
            url = _validate_http_url(
                f"https://graph.facebook.com/v21.0/{ig_uid}?fields=username,followers_count,media_count&access_token={ig_token}"
            )
            with urllib.request.urlopen(url, timeout=3.0) as resp:  # nosec B310
                if resp.status == 200:
                    ig_data = json.loads(resp.read().decode("utf-8"))
                    followers = int(ig_data.get("followers_count") or 0)
                    media_n = int(ig_data.get("media_count") or 0)
                    uname = str(ig_data.get("username") or "aijobsnap")
                    connected = True
                    items.append({
                        "channel": f"instagram (@{uname})",
                        "published": media_n,
                        "scheduled": 0,
                        "detail": f"{followers} followers · {media_n} posts live",
                    })
        except Exception as exc:
            logger.info("Live IG social fetch skipped: %s", exc)

    # 2. Live Threads API if configured in env
    th_token = (os.environ.get("THREADS_ACCESS_TOKEN") or "").strip()
    if th_token:
        try:
            url = _validate_http_url(
                f"https://graph.threads.net/v1.0/me/threads?fields=id,timestamp&limit=25&access_token={th_token}"
            )
            with urllib.request.urlopen(url, timeout=3.0) as resp:  # nosec B310
                if resp.status == 200:
                    th_data = json.loads(resp.read().decode("utf-8"))
                    posts = th_data.get("data") or []
                    connected = True
                    items.append({
                        "channel": "threads",
                        "published": len(posts),
                        "scheduled": 0,
                        "detail": f"{len(posts)} recent posts live",
                    })
        except Exception as exc:
            logger.info("Live Threads social fetch skipped: %s", exc)

    # 3. Local schedule & Reddit files (when running locally)
    if sched_file.is_file():
        try:
            data = json.loads(sched_file.read_text(encoding="utf-8"))
            schedule = data.get("schedule") if isinstance(data, dict) else []
            if isinstance(schedule, list) and schedule:
                connected = True
                by_platform: Dict[str, Dict[str, int]] = {}
                for entry in schedule:
                    plat = str(entry.get("platform") or "unknown").lower()
                    bucket = by_platform.setdefault(plat, {"published": 0, "scheduled": 0})
                    if entry.get("published"):
                        bucket["published"] += 1
                    else:
                        bucket["scheduled"] += 1
                for plat, counts in sorted(by_platform.items()):
                    items.append({
                        "channel": plat,
                        "published": counts["published"],
                        "scheduled": counts["scheduled"],
                        "detail": f"{counts['published']} published · {counts['scheduled']} queued",
                    })
        except Exception as exc:
            logger.warning("Could not read social schedule file: %s", exc)

    if reddit_file.is_file():
        try:
            rdata = json.loads(reddit_file.read_text(encoding="utf-8"))
            emailed_ids = rdata.get("emailed_ids") if isinstance(rdata, dict) else []
            if isinstance(emailed_ids, list):
                connected = True
                items.append({
                    "channel": "reddit_radar",
                    "published": len(emailed_ids),
                    "scheduled": 0,
                    "detail": f"{len(emailed_ids)} high-intent threads tracked",
                    "updated_at": str(rdata.get("updated_at") or ""),
                })
        except Exception as exc:
            logger.warning("Could not read reddit emailed_posts.json: %s", exc)

    if not connected:
        return {"status": "not_connected", "items": []}
    return {"status": "connected", "items": items}


def get_analytics_payload(
    range_key: str = "30d",
    sections: Sequence[str] = VALID_SECTIONS,
    refresh: bool = False,
    jobs_engine: Optional[Engine] = None,
    outreach_engine: Optional[Engine] = None,
    jobs_db_path: str = "jobs.db",
    outreach_db_path: str = "outreach.db",
    database_url: Optional[str] = None,
    now_utc: Optional[datetime.datetime] = None,
    ats_remote_url: Optional[str] = None,
    ats_admin_key: Optional[str] = None,
    ats_local_db: Optional[Path] = None,
    social_schedule_path: Optional[Path] = None,
    reddit_emailed_path: Optional[Path] = None,
    mask_emails: bool = True,
    max_recent: Optional[int] = 10,
) -> Dict[str, Any]:
    """Assemble requested sections with 60s TTL caching per `(range, sections)`."""
    clean_range = normalize_range(range_key)
    clean_sections = tuple(s for s in VALID_SECTIONS if s in set(sections)) or VALID_SECTIONS
    cache_scope = f"{jobs_db_path}|{outreach_db_path}|{bool(mask_emails)}|{max_recent}"
    cache_key = (clean_range, clean_sections, cache_scope)

    if not refresh and jobs_engine is None and now_utc is None:
        with _CACHE_LOCK:
            hit = _ANALYTICS_CACHE.get(cache_key)
            if hit and (time.monotonic() - hit[0]) < CACHE_TTL_SECONDS:
                return hit[1]

    now = now_utc or datetime.datetime.now(datetime.timezone.utc)
    owns_engines = False
    needs_db_engine = ("core" in clean_sections) or ("ats" in clean_sections and ats_local_db is None)
    if needs_db_engine and (jobs_engine is None or outreach_engine is None):
        j_eng, o_eng, owns_engines = build_engines(
            jobs_db_path=jobs_db_path,
            outreach_db_path=outreach_db_path,
            database_url=database_url,
        )
        jobs_engine = jobs_engine or j_eng
        outreach_engine = outreach_engine or o_eng

    payload: Dict[str, Any] = {
        "range": clean_range,
        "generated_at": now.isoformat().replace("+00:00", "Z"),
        "kpis": {},
        "timeseries": {},
        "breakdowns": {},
        "referrals": {},
        "ats": {},
        "social": {},
        "ops": {},
    }

    try:
        if "core" in clean_sections:
            core = aggregate_core_section(
                jobs_engine,
                outreach_engine,
                clean_range,
                now_utc=now,
                mask_emails=mask_emails,
            )
            payload["kpis"].update(core["kpis"])
            payload["timeseries"].update(core["timeseries"])
            payload["breakdowns"] = core["breakdowns"]
            payload["referrals"] = core["referrals"]
            payload["ops"] = core["ops"]
            payload["directory"] = core["directory"]
            payload["inventory"] = core["inventory"]

        if "ats" in clean_sections:
            ats = aggregate_ats_section(
                clean_range,
                now_utc=now,
                remote_url=ats_remote_url,
                admin_key=ats_admin_key,
                local_leads_db=ats_local_db,
                db_engine=jobs_engine,
                mask_emails=mask_emails,
                max_recent=max_recent,
            )
            payload["kpis"].update(ats["kpis"])
            payload["timeseries"].update(ats["timeseries"])
            payload["ats"] = ats["ats"]

        if "social" in clean_sections:
            payload["social"] = aggregate_social_section(
                schedule_path=social_schedule_path,
                reddit_emailed_path=reddit_emailed_path,
            )
    finally:
        if owns_engines:
            try:
                jobs_engine.dispose()
                if outreach_engine is not jobs_engine:
                    outreach_engine.dispose()
            except Exception:
                pass

    if owns_engines or ("core" not in clean_sections and now_utc is None):
        if now_utc is None:
            with _CACHE_LOCK:
                _ANALYTICS_CACHE[cache_key] = (time.monotonic(), payload)
    elif jobs_engine is not None and now_utc is None:
        with _CACHE_LOCK:
            _ANALYTICS_CACHE[cache_key] = (time.monotonic(), payload)

    return payload


def build_analytics_csv(payload: Dict[str, Any]) -> str:
    """
    Render a formula-safe CSV export containing KPIs, referral leaderboard,
    and full (unmasked) ATS leads for admin download.
    """
    buf = io.StringIO()
    writer = csv.writer(buf)

    writer.writerow(["SECTION", "KEY", "VALUE", "DELTA_PCT", "META"])
    for key, obj in sorted((payload.get("kpis") or {}).items()):
        val = obj.get("value")
        delta = obj.get("delta_pct")
        reason = obj.get("reason") or ""
        writer.writerow([
            "KPI",
            sanitize_csv_cell(key),
            sanitize_csv_cell("" if val is None else val),
            sanitize_csv_cell("" if delta is None else delta),
            sanitize_csv_cell(reason),
        ])

    writer.writerow([])
    writer.writerow(["REFERRAL_LEADERBOARD", "USERNAME", "QUALIFYING_REFERRALS", "PROGRESS", ""])
    for row in (payload.get("referrals") or {}).get("leaderboard", []):
        writer.writerow([
            "REFERRAL",
            sanitize_csv_cell(row.get("name")),
            sanitize_csv_cell(row.get("count")),
            sanitize_csv_cell(row.get("progress")),
            "",
        ])

    writer.writerow([])
    writer.writerow(["USERS_DIRECTORY", "USERNAME", "EMAIL", "ROLE", "AUTH", "STATUS", "IS_PRO", "REFERRAL_CODE", "CREATED_AT", "LAST_LOGIN_AT"])
    for u in (payload.get("directory") or {}).get("users", []):
        writer.writerow([
            "USER",
            sanitize_csv_cell(u.get("username")),
            sanitize_csv_cell(u.get("email")),
            sanitize_csv_cell(u.get("role")),
            sanitize_csv_cell(u.get("auth_method")),
            sanitize_csv_cell(u.get("account_status")),
            sanitize_csv_cell(u.get("is_pro")),
            sanitize_csv_cell(u.get("referral_code")),
            sanitize_csv_cell(u.get("created_at")),
            sanitize_csv_cell(u.get("last_login_at")),
        ])

    writer.writerow([])
    writer.writerow(["ATS_LEADS", "EMAIL", "FULL_NAME", "TARGET_ROLE", "ATS_SCORE", "CREATED_AT"])
    for lead in (payload.get("ats") or {}).get("recent", []):
        writer.writerow([
            "ATS_LEAD",
            sanitize_csv_cell(lead.get("email")),
            sanitize_csv_cell(lead.get("full_name")),
            sanitize_csv_cell(lead.get("target_role")),
            sanitize_csv_cell(lead.get("ats_score")),
            sanitize_csv_cell(lead.get("created_at")),
        ])

    return buf.getvalue()

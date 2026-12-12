"""
Tests for Founder Command Center (/admin/analytics, /api/admin/analytics, analytics_service.py).

Covers:
1. Direct SQL parity for every KPI across 7d, 30d, and all ranges + delta calculations.
2. Zero-filled daily buckets (7d/30d) and weekly buckets (all when span > 90 days).
3. Schema introspection: returns None for missing columns (created_at, last_login_at, bug_reports.status)
   and exact counts when those columns exist.
4. Cross-DB day_bucket() helper + identical results on SQLite and Postgres (when TEST_POSTGRES_URL is set).
5. ATS remote failure fallback -> ats.source == "local", without blocking core sections.
6. Social not_connected vs connected behavior (no placeholder data).
7. Security: non-admin/anonymous get 403 on HTML & 403 JSON on API; email masking in UI JSON;
   unmasked emails + formula-injection sanitization + exact filename in CSV export; Cache-Control headers.
8. Zero raw hex codes in new template, JS, and analytics CSS block.
"""

from __future__ import annotations

import datetime
import os
import re
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import Column, DateTime, MetaData, String, Table, create_engine, text
from sqlalchemy.dialects import postgresql, sqlite as sqlite_dialect
from werkzeug.security import generate_password_hash

import analytics_service as svc


def _seed_fixture_db(engine, now_utc: datetime.datetime, include_optional_cols: bool = True) -> None:
    """Create and seed identical fixture tables/rows on SQLite or PostgreSQL."""
    is_pg = engine.dialect.name.startswith("postgres")
    pk = "SERIAL PRIMARY KEY" if is_pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    bool_true = "TRUE" if is_pg else "1"
    bool_false = "FALSE" if is_pg else "0"

    d_ago = lambda days: (now_utc - datetime.timedelta(days=days)).replace(tzinfo=None).isoformat()

    extra_user_cols = ", created_at TEXT, last_login_at TEXT" if include_optional_cols else ""
    extra_bug_cols = ", status TEXT DEFAULT 'open'" if include_optional_cols else ""

    with engine.begin() as conn:
        for tbl in ("user_referrals", "job_applications", "companies", "bug_reports", "outreach_logs", "jobs", "users"):
            conn.execute(text(f"DROP TABLE IF EXISTS {tbl}"))

        conn.execute(text(f"""
            CREATE TABLE users (
                id {pk},
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'seeker',
                email TEXT,
                is_pro BOOLEAN NOT NULL DEFAULT {bool_false},
                account_status TEXT NOT NULL DEFAULT 'active',
                google_sub TEXT,
                referral_code TEXT
                {extra_user_cols}
            )
        """))
        conn.execute(text(f"""
            CREATE TABLE user_referrals (
                id {pk},
                referrer_user_id INTEGER NOT NULL,
                referred_user_id INTEGER UNIQUE NOT NULL,
                created_at TEXT NOT NULL
            )
        """))
        conn.execute(text(f"""
            CREATE TABLE jobs (
                id {pk},
                title TEXT,
                company TEXT,
                found_date TEXT
            )
        """))
        conn.execute(text(f"""
            CREATE TABLE job_applications (
                id {pk},
                job_id INTEGER NOT NULL,
                applicant_name TEXT NOT NULL,
                applicant_email TEXT,
                status TEXT DEFAULT 'applied',
                applied_date TEXT NOT NULL,
                ai_match_score REAL,
                applicant_user_id INTEGER
            )
        """))
        conn.execute(text(f"""
            CREATE TABLE companies (
                id {pk},
                recruiter_id INTEGER UNIQUE NOT NULL,
                company_name TEXT NOT NULL,
                verification_status TEXT DEFAULT 'unverified',
                verification_method TEXT DEFAULT '',
                work_email TEXT DEFAULT '',
                created_at TEXT
            )
        """))
        conn.execute(text(f"""
            CREATE TABLE bug_reports (
                id {pk},
                user_id INTEGER,
                username TEXT DEFAULT '',
                user_email TEXT DEFAULT '',
                category TEXT DEFAULT 'Other',
                description TEXT NOT NULL,
                page_url TEXT DEFAULT '',
                created_at TEXT NOT NULL
                {extra_bug_cols}
            )
        """))
        conn.execute(text(f"""
            CREATE TABLE outreach_logs (
                id {pk},
                user_id INTEGER NOT NULL,
                campaign_id INTEGER NOT NULL,
                contact_id INTEGER NOT NULL,
                channel TEXT NOT NULL,
                sent_date TEXT NOT NULL,
                status TEXT DEFAULT 'sent'
            )
        """))

        # Seed 5 users:
        # 1: alice (seeker, pro, active, google, 2d ago, active 1d ago)
        # 2: bob (recruiter, not pro, active, email/pw, 10d ago, active 10d ago -> NOT active in 7d)
        # 3: carol (seeker, not pro, active, google, 1d ago, active 1d ago)
        # 4: dave (seeker, not pro, active, email/pw, 3d ago, active 2d ago)
        # 5: eve (seeker, not pro, pending, email/pw, 120d ago -> triggers weekly buckets on 'all')
        users_rows = [
            ("alice", "h", "seeker", "alice@example.com", True, "active", "gsub_1", "JS0001", d_ago(2), d_ago(1)),
            ("bob", "h", "recruiter", "bob@corp.io", False, "active", None, "JS0002", d_ago(10), d_ago(10)),
            ("carol", "h", "seeker", "carol@example.com", False, "active", "gsub_3", "JS0003", d_ago(1), d_ago(1)),
            ("dave", "h", "seeker", "dave@example.com", False, "active", None, "JS0004", d_ago(3), d_ago(2)),
            ("eve", "h", "seeker", "eve@example.com", False, "pending", None, "JS0005", d_ago(120), d_ago(120)),
        ]
        for u in users_rows:
            if include_optional_cols:
                conn.execute(
                    text("""
                        INSERT INTO users (username, password_hash, role, email, is_pro, account_status, google_sub, referral_code, created_at, last_login_at)
                        VALUES (:u, :pw, :r, :e, :p, :s, :g, :rc, :ca, :ll)
                    """),
                    {"u": u[0], "pw": u[1], "r": u[2], "e": u[3], "p": u[4], "s": u[5], "g": u[6], "rc": u[7], "ca": u[8], "ll": u[9]},
                )
            else:
                conn.execute(
                    text("""
                        INSERT INTO users (username, password_hash, role, email, is_pro, account_status, google_sub, referral_code)
                        VALUES (:u, :pw, :r, :e, :p, :s, :g, :rc)
                    """),
                    {"u": u[0], "pw": u[1], "r": u[2], "e": u[3], "p": u[4], "s": u[5], "g": u[6], "rc": u[7]},
                )

        # Referrals: alice referred carol (active), dave (active), and eve (pending -> does NOT qualify!)
        # bob referred dave? No, unique referred_user_id; let's have bob refer nobody, alice has 2 qualifying referrals -> pro_via_referral = 1
        conn.execute(
            text("INSERT INTO user_referrals (referrer_user_id, referred_user_id, created_at) VALUES (1, 3, :d1), (1, 4, :d2), (1, 5, :d3)"),
            {"d1": d_ago(1), "d2": d_ago(3), "d3": d_ago(5)},
        )

        # Jobs: 2 in last 7d, 1 in prior 7d (10d ago) -> total 3
        conn.execute(
            text("INSERT INTO jobs (title, company, found_date) VALUES ('SDE', 'Acme', :d1), ('ML', 'Beta', :d2), ('BE', 'Gamma', :d3)"),
            {"d1": d_ago(1), "d2": d_ago(4), "d3": d_ago(10)},
        )

        # Applications: 2 in last 7d (1 applied, 1 interview), 1 in prior 7d (10d ago, rejected)
        conn.execute(
            text("""
                INSERT INTO job_applications (job_id, applicant_name, applicant_email, status, applied_date, ai_match_score, applicant_user_id)
                VALUES (1, 'Alice', 'alice@example.com', 'applied', :d1, 91.0, 1),
                       (2, 'Carol', 'carol@example.com', 'interview', :d2, 88.0, 3),
                       (3, 'Dave', 'dave@example.com', 'rejected', :d3, 72.0, 4)
            """),
            {"d1": d_ago(2), "d2": d_ago(5), "d3": d_ago(10)},
        )

        # Companies: 1 pending_review, 1 verified
        conn.execute(
            text("""
                INSERT INTO companies (recruiter_id, company_name, verification_status, verification_method, work_email, created_at)
                VALUES (2, 'Orbit Labs', 'pending_review', 'document', 'hr@orbit.io', :d1),
                       (1, 'Verified Co', 'verified', 'domain_otp', 'ops@verified.co', :d2)
            """),
            {"d1": d_ago(1), "d2": d_ago(5)},
        )

        # Bug reports: 1 open, 1 resolved
        if include_optional_cols:
            conn.execute(
                text("""
                    INSERT INTO bug_reports (user_id, username, user_email, category, description, page_url, created_at, status)
                    VALUES (1, 'alice', 'alice@example.com', 'UI', 'Chart overlaps on narrow screen', '/dashboard', :d1, 'open'),
                           (3, 'carol', 'carol@example.com', 'Auth', 'Old login issue', '/login', :d2, 'resolved')
                """),
                {"d1": d_ago(1), "d2": d_ago(4)},
            )
        else:
            conn.execute(
                text("""
                    INSERT INTO bug_reports (user_id, username, user_email, category, description, page_url, created_at)
                    VALUES (1, 'alice', 'alice@example.com', 'UI', 'Chart overlaps on narrow screen', '/dashboard', :d1),
                           (3, 'carol', 'carol@example.com', 'Auth', 'Old login issue', '/login', :d2)
                """),
                {"d1": d_ago(1), "d2": d_ago(4)},
            )

        # Outreach logs: 2 sent in last 7d, 1 draft in last 7d (excluded), 1 sent in prior 7d (10d ago)
        conn.execute(
            text("""
                INSERT INTO outreach_logs (user_id, campaign_id, contact_id, channel, sent_date, status)
                VALUES (1, 1, 1, 'email', :d1, 'sent'),
                       (1, 1, 2, 'email', :d2, 'sent'),
                       (1, 1, 3, 'email', :d2, 'draft'),
                       (1, 1, 4, 'email', :d3, 'sent')
            """),
            {"d1": d_ago(1), "d2": d_ago(3), "d3": d_ago(10)},
        )


def _seed_local_ats_db(db_path: Path, now_utc: datetime.datetime) -> None:
    d_ago = lambda days: (now_utc - datetime.timedelta(days=days)).replace(tzinfo=None).isoformat()
    conn = sqlite3.connect(str(db_path))
    conn.execute("""
        CREATE TABLE marketing_leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            full_name TEXT DEFAULT '',
            target_role TEXT DEFAULT '',
            ats_score INTEGER DEFAULT 0,
            source TEXT DEFAULT 'free_resume_check',
            created_at TEXT NOT NULL
        )
    """)
    conn.executemany(
        "INSERT INTO marketing_leads (email, full_name, target_role, ats_score, source, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("aarav.patel@college.edu", "=CMD|' /C calc'!A0", "React Developer", 84, "free_resume_check", d_ago(1)),
            ("meera@tech.in", "+Meera", "React Developer", 72, "free_resume_check", d_ago(3)),
            ("rohan@old.in", "Rohan", "Data Analyst", 60, "free_resume_check", d_ago(10)),
        ],
    )
    conn.commit()
    conn.close()


def test_day_bucket_compiles_for_sqlite_and_postgres():
    md = MetaData()
    t = Table("events", md, Column("created_at", String))
    sq_sql = str(svc.day_bucket(t.c.created_at, "sqlite").compile(dialect=sqlite_dialect.dialect()))
    pg_sql = str(svc.day_bucket(t.c.created_at, "postgresql").compile(dialect=postgresql.dialect()))
    assert "date(" in sq_sql.lower()
    assert "date_trunc(" in pg_sql.lower()


def test_core_aggregation_matches_direct_sql_and_zero_fills_buckets(tmp_path):
    now = datetime.datetime(2026, 12, 10, 12, 0, 0, tzinfo=datetime.timezone.utc)
    db_file = tmp_path / "fixture.db"
    eng = create_engine(f"sqlite:///{db_file.as_posix()}")
    _seed_fixture_db(eng, now, include_optional_cols=True)

    res_7d = svc.aggregate_core_section(eng, eng, "7d", now_utc=now)
    k = res_7d["kpis"]
    assert k["total_users"]["value"] == 5
    assert k["new_users"]["value"] == 3  # alice, carol, dave
    assert k["new_users"]["delta_pct"] == 200.0  # 3 vs 1 (bob at 10d ago)
    assert k["active_users"]["value"] == 3  # alice, carol, dave in last 7d
    assert k["verification_rate"]["value"] == 80.0  # 4 active / 5 total
    assert k["pro_members"]["value"] == 1
    assert k["pro_via_referral"]["value"] == 1  # alice has 2 active referrals (carol & dave; eve pending excluded)
    assert k["jobs"]["value"] == 3
    assert k["applications"]["value"] == 2
    assert k["applications"]["delta_pct"] == 100.0  # 2 vs 1
    assert k["outreach_sent"]["value"] == 2  # excludes draft
    assert k["outreach_sent"]["delta_pct"] == 100.0  # 2 vs 1
    assert k["pending_verifications"]["value"] == 1
    assert k["open_bugs"]["value"] == 1  # excludes resolved

    # Zero-filled 7 daily buckets
    assert len(res_7d["timeseries"]["signups"]) == 7
    assert sum(p["n"] for p in res_7d["timeseries"]["signups"]) == 3

    # Leaderboard progress = min(count, 2) / 2
    lb = res_7d["referrals"]["leaderboard"]
    assert len(lb) == 1
    assert lb[0] == {"name": "alice", "count": 2, "progress": 1.0}

    # Breakdowns
    roles = {r["label"]: r["count"] for r in res_7d["breakdowns"]["roles"]}
    assert roles == {"seeker": 4, "recruiter": 1}
    auths = {a["label"]: a["count"] for a in res_7d["breakdowns"]["auth_methods"]}
    assert auths == {"email_password": 3, "google": 2}
    funnel = {f["label"]: f["count"] for f in res_7d["breakdowns"]["application_funnel"]}
    assert funnel == {"applied": 1, "interview": 1}

    # Weekly bucketing on 'all' because span is 120 days (> 90 days) and delta is None
    res_all = svc.aggregate_core_section(eng, eng, "all", now_utc=now)
    assert res_all["kpis"]["new_users"]["delta_pct"] is None
    assert res_all["kpis"]["applications"]["delta_pct"] is None
    assert len(res_all["timeseries"]["signups"]) < 30  # weekly, not 120 daily rows
    assert sum(p["n"] for p in res_all["timeseries"]["signups"]) == 5

    eng.dispose()


def test_missing_schema_columns_return_null_never_invented(tmp_path):
    now = datetime.datetime(2026, 12, 10, 12, 0, 0, tzinfo=datetime.timezone.utc)
    db_file = tmp_path / "production_like.db"
    eng = create_engine(f"sqlite:///{db_file.as_posix()}")
    _seed_fixture_db(eng, now, include_optional_cols=False)

    res = svc.aggregate_core_section(eng, eng, "30d", now_utc=now)
    k = res["kpis"]
    assert k["total_users"]["value"] == 5
    assert k["new_users"]["value"] is None
    assert k["active_users"]["value"] is None
    assert k["open_bugs"]["value"] is None
    assert res["timeseries"]["signups"] == []
    assert len(res["ops"]["bugs"]) == 2  # recent bugs list still populated

    eng.dispose()


def test_ats_remote_failure_falls_back_to_local_and_masks_emails(tmp_path):
    now = datetime.datetime(2026, 12, 10, 12, 0, 0, tzinfo=datetime.timezone.utc)
    leads_db = tmp_path / "leads.db"
    _seed_local_ats_db(leads_db, now)

    res = svc.aggregate_ats_section(
        "7d",
        now_utc=now,
        remote_url="http://127.0.0.1:1/unreachable",
        admin_key="test-key",
        local_leads_db=leads_db,
        mask_emails=True,
    )
    assert res["ats"]["source"] == "local"
    assert res["kpis"]["ats_leads"]["value"] == 2
    assert res["kpis"]["ats_leads"]["delta_pct"] == 100.0  # 2 vs 1 in prior 7d
    assert res["kpis"]["ats_avg_score"]["value"] == 78.0
    assert res["ats"]["top_roles"] == [{"role": "React Developer", "count": 2}]
    assert res["ats"]["recent"][0]["email"] == "aa***@college.edu"

    # CSV export unmasked + formula injection escaped
    full_res = svc.aggregate_ats_section(
        "7d",
        now_utc=now,
        remote_url="http://127.0.0.1:1/unreachable",
        admin_key="test-key",
        local_leads_db=leads_db,
        mask_emails=False,
        max_recent=None,
    )
    csv_text = svc.build_analytics_csv({"kpis": full_res["kpis"], "referrals": {"leaderboard": []}, "ats": full_res["ats"]})
    assert "aarav.patel@college.edu" in csv_text
    assert "'=CMD|' /C calc'!A0" in csv_text
    assert "'+Meera" in csv_text


def test_social_section_not_connected_when_files_absent(tmp_path):
    res = svc.aggregate_social_section(
        schedule_path=tmp_path / "missing_sched.json",
        reddit_emailed_path=tmp_path / "missing_reddit.json",
    )
    assert res == {"status": "not_connected", "items": []}


def test_non_core_sections_never_open_sql_engine_and_malformed_dates_ignored(tmp_path, monkeypatch):
    def boom(*a, **kw):
        raise AssertionError("build_engines must not be called for non-core sections")

    monkeypatch.setattr(svc, "build_engines", boom)
    social_res = svc.get_analytics_payload(
        range_key="30d",
        sections=("social",),
        refresh=True,
        social_schedule_path=tmp_path / "none.json",
        reddit_emailed_path=tmp_path / "none2.json",
    )
    assert social_res["social"] == {"status": "not_connected", "items": []}

    # Malformed/empty dates in TEXT columns must never crash aggregation
    now = datetime.datetime(2026, 12, 10, 12, 0, 0, tzinfo=datetime.timezone.utc)
    eng = create_engine(f"sqlite:///{(tmp_path / 'dirty.db').as_posix()}")
    _seed_fixture_db(eng, now, include_optional_cols=False)
    with eng.begin() as conn:
        conn.execute(text("INSERT INTO jobs (title, company, found_date) VALUES ('BadDate', 'X', ''), ('TextDate', 'Y', '2 days ago')"))
        conn.execute(text("INSERT INTO outreach_logs (user_id, campaign_id, contact_id, channel, sent_date, status) VALUES (1, 1, 9, 'email', '', 'sent')"))
    res = svc.aggregate_core_section(eng, eng, "7d", now_utc=now)
    assert res["kpis"]["jobs"]["value"] == 5
    assert res["kpis"]["outreach_sent"]["value"] == 2
    eng.dispose()


def test_admin_analytics_routes_auth_403_and_csv_headers(tmp_path, monkeypatch):
    import app as app_module

    db_file = str(tmp_path / "route_jobs.db")
    outreach_file = str(tmp_path / "route_outreach.db")
    orig_job_db = app_module.JobDatabase
    orig_out_db = app_module.OutreachDatabase
    jdb = orig_job_db(db_path=db_file)
    orig_out_db(db_path=outreach_file)

    monkeypatch.setattr(app_module, "JobDatabase", lambda *a, **kw: orig_job_db(db_path=db_file))
    monkeypatch.setattr(app_module, "OutreachDatabase", lambda *a, **kw: orig_out_db(db_path=outreach_file))
    monkeypatch.setenv("ADMIN_USERNAMES", "boss_admin")
    svc.clear_analytics_cache()

    jdb.add_user("boss_admin", generate_password_hash("Password123!"), role="seeker", email="boss@jobsnap.me", is_pro=True)
    jdb.add_user("regular_user", generate_password_hash("Password123!"), role="seeker", email="reg@jobsnap.me", is_pro=False)

    client = app_module.app.test_client()

    # Anonymous -> 403 on HTML & 403 JSON on API
    assert client.get("/admin/analytics").status_code == 403
    anon_api = client.get("/api/admin/analytics")
    assert anon_api.status_code == 403
    assert anon_api.is_json

    # Logged-in non-admin -> 403 on both routes
    client.post("/login", data={"username": "regular_user", "password": "Password123!"})
    assert client.get("/admin/analytics").status_code == 403
    reg_api = client.get("/api/admin/analytics")
    assert reg_api.status_code == 403
    assert reg_api.is_json
    client.get("/logout")

    # Logged-in admin -> 200 on HTML, JSON API, and CSV export
    client.post("/login", data={"username": "boss_admin", "password": "Password123!"})
    page = client.get("/admin/analytics")
    assert page.status_code == 200
    assert "private" in page.headers.get("Cache-Control", "") and "no-store" in page.headers.get("Cache-Control", "")
    assert b'role="radiogroup"' in page.data

    api_resp = client.get("/api/admin/analytics?range=7d&sections=core")
    assert api_resp.status_code == 200
    assert "no-store" in api_resp.headers.get("Cache-Control", "")
    body = api_resp.get_json()
    assert body["range"] == "7d"
    assert body["kpis"]["total_users"]["value"] == 2
    assert body["kpis"]["pro_members"]["value"] == 1
    assert body["kpis"]["new_users"]["value"] == 2
    assert body["kpis"]["active_users"]["value"] >= 1
    assert body["kpis"]["open_bugs"]["value"] == 0
    assert len(body["directory"]["users"]) == 2
    assert any(u["email"] == "boss@jobsnap.me" for u in body["directory"]["users"])
    assert "counts" in body["inventory"]

    # Social & Content dashboard routes (/admin/social & /api/admin/social)
    social_page = client.get("/admin/social")
    assert social_page.status_code == 200
    assert b"YouTube, Instagram, Threads" in social_page.data
    assert "no-store" in social_page.headers.get("Cache-Control", "")

    monkeypatch.setattr(
        "social_analytics_service.fetch_youtube_analytics",
        lambda **kw: {"status": "connected", "summary": {"videos_count": 2, "total_views": 405, "avg_views": 202.5}, "videos": []},
    )
    import social_analytics_service as ssvc
    ssvc.clear_social_cache()
    social_api = client.get("/api/admin/social?platforms=youtube")
    assert social_api.status_code == 200
    assert social_api.get_json()["youtube"]["summary"]["total_views"] == 405

    # Logout and verify non-admin gets 403 on /admin/social and 403 JSON on /api/admin/social
    client.get("/logout")
    assert client.get("/admin/social").status_code == 403
    anon_soc = client.get("/api/admin/social")
    assert anon_soc.status_code == 403 and anon_soc.is_json
    client.post("/login", data={"username": "boss_admin", "password": "Password123!"})

    csv_resp = client.get("/api/admin/analytics?range=30d&format=csv")
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.content_type
    assert b"boss@jobsnap.me" in csv_resp.data
    today_ymd = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d")
    assert f'filename="jobsnap-analytics-30d-{today_ymd}.csv"' in csv_resp.headers.get("Content-Disposition", "")


def test_zero_raw_hex_in_new_analytics_assets():
    root = Path(__file__).resolve().parents[1]
    hex_pat = re.compile(r"#[0-9a-fA-F]{3,8}\b")

    html_src = (root / "templates" / "admin_analytics.html").read_text(encoding="utf-8")
    js_src = (root / "static" / "js" / "admin_analytics.js").read_text(encoding="utf-8")
    social_html = (root / "templates" / "admin_social.html").read_text(encoding="utf-8")
    social_js = (root / "static" / "js" / "admin_social.js").read_text(encoding="utf-8")
    css_src = (root / "static" / "css" / "input.css").read_text(encoding="utf-8")
    analytics_css = css_src.split("Founder Command Center (/admin/analytics)", 1)[1]

    assert not hex_pat.findall(html_src), f"Raw hex found in admin_analytics.html: {hex_pat.findall(html_src)}"
    assert not hex_pat.findall(js_src), f"Raw hex found in admin_analytics.js: {hex_pat.findall(js_src)}"
    assert not hex_pat.findall(social_html), f"Raw hex found in admin_social.html: {hex_pat.findall(social_html)}"
    assert not hex_pat.findall(social_js), f"Raw hex found in admin_social.js: {hex_pat.findall(social_js)}"
    assert not hex_pat.findall(analytics_css), f"Raw hex found in analytics CSS: {hex_pat.findall(analytics_css)}"


@pytest.mark.skipif(not os.environ.get("TEST_POSTGRES_URL"), reason="Set TEST_POSTGRES_URL to run Postgres parity test")
def test_sqlite_and_postgres_identical_numbers(tmp_path):
    now = datetime.datetime(2026, 12, 10, 12, 0, 0, tzinfo=datetime.timezone.utc)
    sq_eng = create_engine(f"sqlite:///{(tmp_path / 'parity.db').as_posix()}")
    pg_eng = create_engine(os.environ["TEST_POSTGRES_URL"])
    try:
        _seed_fixture_db(sq_eng, now, include_optional_cols=True)
        _seed_fixture_db(pg_eng, now, include_optional_cols=True)
        for rng in ("7d", "30d", "all"):
            sq_res = svc.aggregate_core_section(sq_eng, sq_eng, rng, now_utc=now)
            pg_res = svc.aggregate_core_section(pg_eng, pg_eng, rng, now_utc=now)
            assert sq_res["kpis"] == pg_res["kpis"]
            assert sq_res["timeseries"] == pg_res["timeseries"]
            assert sq_res["breakdowns"] == pg_res["breakdowns"]
            assert sq_res["referrals"] == pg_res["referrals"]
    finally:
        sq_eng.dispose()
        pg_eng.dispose()


def test_ats_lead_sync_endpoint_shows_in_admin_panel(tmp_path, monkeypatch):
    import app as app_module

    db_file = str(tmp_path / "sync_jobs.db")
    outreach_file = str(tmp_path / "sync_outreach.db")
    orig_job_db = app_module.JobDatabase
    orig_out_db = app_module.OutreachDatabase
    jdb = orig_job_db(db_path=db_file)
    orig_out_db(db_path=outreach_file)

    monkeypatch.setattr(app_module, "JobDatabase", lambda *a, **kw: orig_job_db(db_path=db_file))
    monkeypatch.setattr(app_module, "OutreachDatabase", lambda *a, **kw: orig_out_db(db_path=outreach_file))
    monkeypatch.setenv("ADMIN_USERNAMES", "boss_admin")
    monkeypatch.setenv("GROWTH_ADMIN_KEY", "test-sync-secret-999")
    monkeypatch.setenv("ATS_LEADS_API_URL", "http://127.0.0.1:1/unreachable")
    svc.clear_analytics_cache()

    jdb.add_user("boss_admin", generate_password_hash("Password123!"), role="seeker", email="boss@jobsnap.me", is_pro=True)
    client = app_module.app.test_client()

    # Unauthorized sync rejected (401)
    r_unauth = client.post("/api/internal/ats-leads", json={"email": "newlead@college.edu"})
    assert r_unauth.status_code == 401

    # Valid lead pushed from ats.jobsnap.me -> persisted immediately
    r_ok = client.post(
        "/api/internal/ats-leads",
        headers={"X-Admin-Key": "test-sync-secret-999"},
        json={
            "email": "Riya.Dev@college.edu",
            "full_name": "Riya Sharma",
            "target_role": "Backend Engineer",
            "ats_score": 87,
            "source": "ats.jobsnap.me",
        },
    )
    assert r_ok.status_code == 201
    assert r_ok.get_json()["email"] == "riya.dev@college.edu"

    # Admin Panel analytics API immediately returns the synced email
    client.post("/login", data={"username": "boss_admin", "password": "Password123!"})
    resp = client.get("/api/admin/analytics?range=30d&sections=ats&refresh=1")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ats"]["source"] in ("database", "remote")
    assert any(l["email"] == "riya.dev@college.edu" and l["ats_score"] == 87 for l in data["ats"]["all_leads"])
    assert any(l["email"] == "riya.dev@college.edu" for l in data["ats"]["recent"])

    # Admin HTML renders the dedicated ATS Checker Emails section
    html_resp = client.get("/admin/analytics")
    assert html_resp.status_code == 200
    assert b"band-ats-leads-table" in html_resp.data
    assert b"ATS Checker Emails" in html_resp.data

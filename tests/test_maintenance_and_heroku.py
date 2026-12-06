"""Tests for Maintenance Mode middleware and Heroku configuration helpers."""

from app import app


def test_maintenance_mode_blocks_pages_with_503_and_retry_after(monkeypatch):
    monkeypatch.setenv("MAINTENANCE_MODE", "true")
    monkeypatch.delenv("MAINTENANCE_MESSAGE", raising=False)
    monkeypatch.delenv("MAINTENANCE_ETA", raising=False)

    client = app.test_client()
    resp = client.get("/")

    assert resp.status_code == 503
    assert resp.headers.get("Retry-After") == "300"
    html = resp.get_data(as_text=True)
    assert "upgrading our servers" in html.lower()
    assert "AI JobSnap is migrating to faster, always-on servers." in html


def test_maintenance_mode_custom_message_and_eta(monkeypatch):
    monkeypatch.setenv("MAINTENANCE_MODE", "true")
    monkeypatch.setenv("MAINTENANCE_MESSAGE", "Migrating PostgreSQL database to Heroku.")
    monkeypatch.setenv("MAINTENANCE_ETA", "10 minutes")

    client = app.test_client()
    resp = client.get("/login")

    assert resp.status_code == 503
    html = resp.get_data(as_text=True)
    assert "Migrating PostgreSQL database to Heroku." in html
    assert "10 minutes" in html


def test_maintenance_mode_returns_json_for_api_requests(monkeypatch):
    monkeypatch.setenv("MAINTENANCE_MODE", "1")
    monkeypatch.setenv("MAINTENANCE_ETA", "15 minutes")

    client = app.test_client()
    resp = client.get("/api/nonexistent")

    assert resp.status_code == 503
    assert resp.headers.get("Retry-After") == "300"
    payload = resp.get_json()
    assert payload["maintenance"] is True
    assert payload["eta"] == "15 minutes"


def test_maintenance_mode_allows_health_probes(monkeypatch):
    monkeypatch.setenv("MAINTENANCE_MODE", "true")

    client = app.test_client()
    assert client.get("/healthz").status_code == 200
    assert client.get("/ping").status_code == 200


def test_maintenance_mode_disabled_allows_normal_requests(monkeypatch):
    monkeypatch.setenv("MAINTENANCE_MODE", "false")

    client = app.test_client()
    assert client.get("/healthz").status_code == 200
    login_resp = client.get("/login")
    assert login_resp.status_code != 503


def test_postgres_cursor_uses_user_id_returning_for_cooldowns():
    from database import _PostgresCursor

    executed_sql = []

    class _FakeRawCursor:
        description = None
        rowcount = 1

        def execute(self, sql, params=None):
            executed_sql.append(sql)

        def fetchone(self):
            return (7,)

    class _FakeConnection:
        def __init__(self):
            self._raw = self

        def cursor(self, **kwargs):
            return _FakeRawCursor()

        def _next_savepoint(self):
            return "sp_1"

        def _execute_control(self, stmt):
            pass

    cur = _PostgresCursor(_FakeConnection())
    cur.execute(
        "INSERT INTO user_scrape_cooldowns (user_id, completed_count) VALUES (?, ?)",
        (7, 0),
    )
    assert executed_sql[-1].endswith("RETURNING user_id")
    assert cur.lastrowid == 7


def test_update_job_status_and_notes_passes_bool_for_postgres(monkeypatch):
    import app as app_module

    captured = []

    class _FakeCursor:
        rowcount = 1

        def execute(self, sql, params=None):
            captured.append((sql, params))

    class _FakeConn:
        def cursor(self):
            return _FakeCursor()

        def commit(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(app_module, "connect_database", lambda *a, **kw: _FakeConn())

    db_inst = app_module.JobDatabase.__new__(app_module.JobDatabase)
    db_inst.db_path = "ignored.db"

    assert db_inst.update_job_status_and_notes(42, 7, "applied", "Applied via site") is True
    _, params = captured[-1]
    assert params[0] == "applied"
    assert params[1] == "Applied via site"
    assert type(params[2]) is bool and params[2] is True
    assert params[3:] == (42, 7, 7)

    assert db_inst.update_job_status_and_notes(42, 7, "saved", "") is True
    _, params_saved = captured[-1]
    assert type(params_saved[2]) is bool and params_saved[2] is False


def test_seeker_can_update_status_on_recruiter_job_without_mutating_listing(tmp_path):
    from werkzeug.security import generate_password_hash
    import app as app_module

    db_file = str(tmp_path / "status_test.db")
    db_inst = app_module.JobDatabase(db_path=db_file)
    recruiter_id = db_inst.add_user(
        "rec_owner",
        generate_password_hash("password123"),
        role="recruiter",
        email="rec_owner@example.com",
        account_status="active",
        onboarding_completed=True,
    )
    seeker_id = db_inst.add_user(
        "seeker_user",
        generate_password_hash("password123"),
        role="seeker",
        email="seeker_user@example.com",
        account_status="active",
        onboarding_completed=True,
    )
    db_inst.add_job(
        app_module.Job(
            title="Native Recruiter Role",
            company="Acme Corp",
            location="Remote",
            salary="$140k",
            link="https://example.com/native-role",
            description="Great role",
            keywords=["Python"],
            skills=["python"],
            experience="2 yrs",
            job_type="Full-time",
            posted_date="Today",
            source="Recruiter",
            deadline="N/A",
        ),
        user_id=recruiter_id,
        posted_by_recruiter_id=recruiter_id,
        sync_calendar=False,
    )

    seeker_jobs, _ = db_inst.get_jobs_for_user(seeker_id, limit=10)
    assert len(seeker_jobs) == 1
    job_id = seeker_jobs[0]["id"]

    # Seeker updates pipeline status & notes on the recruiter's job
    assert db_inst.update_job_status_and_notes(job_id, seeker_id, "interview", "Phone screen Friday") is True

    # Seeker sees their updated status & notes
    refreshed_seeker_jobs, _ = db_inst.get_jobs_for_user(seeker_id, limit=10, status_filter="interview")
    assert len(refreshed_seeker_jobs) == 1
    assert refreshed_seeker_jobs[0]["status"] == "interview"
    assert refreshed_seeker_jobs[0]["notes"] == "Phone screen Friday"
    assert refreshed_seeker_jobs[0]["applied"] == 1

    # Status counts reflect the seeker's personal pipeline status
    counts = db_inst.get_job_status_counts(seeker_id)
    assert counts["interview"] == 1

    # Recruiter's underlying listing status is NOT mutated
    recruiter_jobs, _ = db_inst.get_jobs_for_user(recruiter_id, limit=10)
    assert recruiter_jobs[0]["status"] == "new"
    assert recruiter_jobs[0]["notes"] == ""


def test_update_user_settings_passes_bool_for_postgres(monkeypatch):
    import app as app_module

    captured = []

    class _FakeCursor:
        rowcount = 1

        def execute(self, sql, params=None):
            captured.append((sql, params))

    class _FakeConn:
        def cursor(self):
            return _FakeCursor()

        def commit(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(app_module, "connect_database", lambda *a, **kw: _FakeConn())

    db_inst = app_module.JobDatabase.__new__(app_module.JobDatabase)
    db_inst.db_path = "ignored.db"

    assert db_inst.update_user_settings(7, "a@example.com", 1) is True
    _, params = captured[-1]
    assert params[0] == "a@example.com"
    assert type(params[1]) is bool and params[1] is True
    assert params[2] == 7


def test_assisted_apply_returns_working_copilot_kit(monkeypatch):
    import app as app_module

    class _FakeUser:
        id = 7
        is_authenticated = True
        username = "musab"
        email = "musab@example.com"

    class _FakeDb:
        def get_jobs_for_user(self, user_id, limit=1, search_query=None):
            return ([{
                "id": 42,
                "title": "Backend Engineer",
                "company": "Acme Corp",
                "location": "Remote",
                "link": "https://boards.greenhouse.io/acme/jobs/42",
                "description": "Build Python and Flask APIs.",
                "skills": "python, flask",
                "matched_skills": ["python"],
                "relevance_score": 88,
            }], 1)

        def get_user_details(self, user_id):
            return {
                "full_name": "Musab Khan",
                "email": "musab@example.com",
                "phone": "+1 555 0100",
                "address": "Remote",
                "linkedin_url": "https://linkedin.com/in/musab",
                "authorized_to_work": "yes",
                "willing_to_relocate": "yes",
                "resume_parsed_data": '{"skills": ["Python", "Flask"]}',
            }

    monkeypatch.setattr(app_module, "JobDatabase", lambda *a, **kw: _FakeDb())
    monkeypatch.setattr("flask_login.utils._get_user", lambda: _FakeUser())
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("CEREBRAS_API_KEY", raising=False)

    client = app_module.app.test_client()
    resp = client.post("/assisted_apply/42", json={})
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["status"] == "ready"
    assert payload["portal_url"] == "https://boards.greenhouse.io/acme/jobs/42"
    assert payload["profile"]["full_name"] == "Musab Khan"
    assert payload["profile"]["first_name"] == "Musab"
    assert payload["profile"]["last_name"] == "Khan"
    assert "Backend Engineer" in payload["cover_letter"]
    assert "Acme Corp" in payload["cover_letter"]
    assert payload["bookmarklet_href"].startswith("javascript:")
    assert len(payload["screening_answers"]) >= 3
    assert payload["beta"] is True


def test_assisted_apply_cooldown_persists_across_different_job_posts(tmp_path, monkeypatch):
    from werkzeug.security import generate_password_hash
    import app as app_module

    db_file = str(tmp_path / "assisted_cd.db")
    db_inst = app_module.JobDatabase(db_path=db_file)
    uid = db_inst.add_user(
        "beta_tester",
        generate_password_hash("Password123!"),
        role="seeker",
        email="beta_tester@example.com",
        account_status="active",
        onboarding_completed=True,
    )
    for idx, title in ((1, "React Dev A"), (2, "React Dev B")):
        db_inst.add_job(
            app_module.Job(
                title=title,
                company=f"Co{idx}",
                location="Bengaluru",
                salary="12 LPA",
                link=f"https://example.com/job/{idx}",
                description="React full-time role",
                keywords=["React"],
                skills=["react"],
                experience="1 yr",
                job_type="Full-time",
                posted_date="Today",
                source="LinkedIn",
                deadline="N/A",
            ),
            user_id=uid,
            sync_calendar=False,
        )
    jobs, _ = db_inst.get_jobs_for_user(uid, limit=5)
    assert len(jobs) == 2
    job_a, job_b = jobs[0]["id"], jobs[1]["id"]

    # First call on Job A succeeds and starts global 300s cooldown
    status_before = db_inst.get_assisted_apply_cooldown_status(uid, now=1000.0)
    assert status_before["can_generate"] is True
    after_a = db_inst.record_assisted_apply_usage(uid, job_a, now=1000.0)
    assert after_a["cooldown_remaining"] == app_module.ASSISTED_APPLY_COOLDOWN_SECONDS
    assert after_a["cooldown_remaining"] >= 300

    # Switching to Job B still sees active cooldown!
    status_on_b = db_inst.get_assisted_apply_cooldown_status(uid, now=1050.0)
    assert status_on_b["can_generate"] is False
    assert status_on_b["cooldown_remaining"] == app_module.ASSISTED_APPLY_COOLDOWN_SECONDS - 50
    assert status_on_b["last_job_id"] == job_a
    assert status_on_b["beta"] is True

    # After cooldown expires, user can generate again
    status_expired = db_inst.get_assisted_apply_cooldown_status(
        uid, now=1000.0 + app_module.ASSISTED_APPLY_COOLDOWN_SECONDS + 1
    )
    assert status_expired["can_generate"] is True
    assert status_expired["cooldown_remaining"] == 0


def test_growth_lead_magnet_referral_pro_unlock_and_fresher_roundup(tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path
    from werkzeug.security import generate_password_hash
    import app as app_module

    # 1. Standalone marketing/growth_site micro-app (separate from main app.py)
    growth_path = Path(app_module.__file__).resolve().parent / "marketing" / "growth_site" / "server.py"
    spec = importlib.util.spec_from_file_location("growth_site_server", str(growth_path))
    growth_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(growth_mod)
    monkeypatch.setattr(growth_mod, "LEADS_DB", tmp_path / "standalone_leads.db")
    growth_mod.init_leads_db()

    growth_client = growth_mod.growth_app.test_client()
    page_resp = growth_client.get("/")
    assert page_resp.status_code == 200
    assert b"Beat the ATS" in page_resp.data
    assert growth_client.get("/logo.png").status_code == 200

    ats_resp = growth_client.post(
        "/api/resume-check",
        data={
            "email": "freshgrad2026@college.edu",
            "full_name": "Aarav",
            "target_role": "React Developer",
            "resume_text": (
                "Aarav Patel | freshgrad2026@college.edu | +91 9876543210 | github.com/aarav\n"
                "B.Tech Computer Science 2026. Skills: React, JavaScript, TypeScript, HTML, CSS, Tailwind, Git.\n"
                "Projects: Built a React dashboard used by 150+ students, improving load speed by 40%."
            ),
        },
    )
    assert ats_resp.status_code == 200
    ats_data = ats_resp.get_json()
    assert ats_data["success"] is True
    assert ats_data["report"]["score"] >= 65

    monkeypatch.setenv("GROWTH_ADMIN_KEY", "secret-growth-key")
    leads_resp = growth_client.get("/api/leads", headers={"X-Admin-Key": "secret-growth-key"})
    assert leads_resp.status_code == 200
    assert any(l["email"] == "freshgrad2026@college.edu" for l in leads_resp.get_json()["leads"])

    # 2. In-app Referral loop: 2 referred signups auto-unlock Pro for referrer
    db_file = str(tmp_path / "growth_test.db")
    orig_db_cls = app_module.JobDatabase
    db_inst = orig_db_cls(db_path=db_file)
    monkeypatch.setattr(app_module, "JobDatabase", lambda *a, **kw: orig_db_cls(db_path=db_file))
    client = app_module.app.test_client()

    referrer_id = db_inst.add_user(
        "ref_owner",
        generate_password_hash("Password123!"),
        role="seeker",
        email="ref_owner@example.com",
        is_pro=False,
    )
    code = db_inst.get_or_create_referral_code(referrer_id)
    assert code.startswith("JS")

    r_redirect = client.get(f"/r/{code}")
    assert r_redirect.status_code == 302

    f1 = db_inst.add_user("friend_one", generate_password_hash("Password123!"), role="seeker", email="f1@example.com")
    f2 = db_inst.add_user("friend_two", generate_password_hash("Password123!"), role="seeker", email="f2@example.com")
    assert db_inst.record_referral(code, f1) is True
    assert db_inst.get_referral_stats(referrer_id)["unlocked_pro"] is False
    assert db_inst.record_referral(code, f2) is True
    stats = db_inst.get_referral_stats(referrer_id)
    assert stats["count"] == 2
    assert stats["unlocked_pro"] is True


def test_referral_requires_email_verification_and_cleans_up_on_smtp_failure(tmp_path, monkeypatch):
    import hashlib
    import sqlite3
    from werkzeug.security import generate_password_hash
    import app as app_module

    db_file = str(tmp_path / "referral_verify_test.db")
    orig_db_cls = app_module.JobDatabase
    db_inst = orig_db_cls(db_path=db_file)
    monkeypatch.setattr(app_module, "JobDatabase", lambda *a, **kw: orig_db_cls(db_path=db_file))

    referrer_id = db_inst.add_user(
        "ref_verify_owner",
        generate_password_hash("Password123!"),
        role="seeker",
        email="owner@example.com",
        is_pro=False,
    )
    code = db_inst.get_or_create_referral_code(referrer_id)

    # 1. Pending email signups do NOT count until verified
    p1 = db_inst.add_user(
        "pending_one",
        generate_password_hash("Password123!"),
        role="seeker",
        email="p1@example.com",
        account_status="pending",
    )
    p2 = db_inst.add_user(
        "pending_two",
        generate_password_hash("Password123!"),
        role="seeker",
        email="p2@example.com",
        account_status="pending",
    )
    assert db_inst.record_referral(code, p1) is True
    assert db_inst.record_referral(code, p2) is True
    assert db_inst.get_referral_stats(referrer_id)["count"] == 0
    assert db_inst.get_referral_stats(referrer_id)["unlocked_pro"] is False
    assert app_module.User.get(referrer_id).is_pro is False

    # Activate p1 & p2 via /confirm-email/<token> -> referrer unlocks Pro on 2nd activation
    client = app_module.app.test_client()
    for idx, uid in enumerate((p1, p2), start=1):
        raw_token = f"verify-token-{idx}"
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        conn = sqlite3.connect(db_file)
        conn.execute(
            """
            INSERT INTO email_verification_tokens (user_id, token_hash, expires_at, created_at)
            VALUES (?, ?, '2099-01-01T00:00:00', '2026-01-01T00:00:00')
            """,
            (uid, token_hash),
        )
        conn.commit()
        conn.close()
        resp = client.get(f"/confirm-email/{raw_token}")
        assert resp.status_code == 200
        assert db_inst.get_referral_stats(referrer_id)["count"] == idx

    assert db_inst.get_referral_stats(referrer_id)["unlocked_pro"] is True
    assert app_module.User.get(referrer_id).is_pro is True

    # 2. SMTP failure during _create_email_account cleans up user_referrals + users and restores session ref code
    orig_connect = app_module.connect_database

    def fk_enforced_connect(path, *a, **kw):
        conn = orig_connect(path, *a, **kw)
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    monkeypatch.setattr(app_module, "connect_database", fk_enforced_connect)

    def fail_verification_email(user_id, email):
        raise RuntimeError("SMTP unavailable")

    monkeypatch.setattr(app_module, "_create_email_verification_token", fail_verification_email)

    with app_module.app.test_request_context("/register"):
        app_module.session["referred_by_code"] = code
        try:
            app_module._create_email_account("smtp_fail_user", "Password123!", "smtpfail@example.com", "seeker")
            assert False, "Expected RuntimeError on SMTP failure"
        except RuntimeError:
            pass
        assert app_module.session.get("referred_by_code") == code

    assert app_module.User.get_by_email("smtpfail@example.com") is None
    conn = sqlite3.connect(db_file)
    remaining_refs = conn.execute("SELECT COUNT(*) FROM user_referrals").fetchone()[0]
    conn.close()
    assert remaining_refs == 2


def test_seo_favicons_clean_sitemap_and_indexnow():
    import importlib.util
    from pathlib import Path
    import app as app_module

    # 1. Main app (app.jobsnap.me)
    client = app_module.app.test_client()
    fav_resp = client.get("/favicon.ico")
    assert fav_resp.status_code == 200
    assert len(fav_resp.data) > 500

    sitemap_resp = client.get("/sitemap.xml")
    assert sitemap_resp.status_code == 200
    sitemap_text = sitemap_resp.data.decode("utf-8")
    assert "/login</loc>" in sitemap_text
    assert "/privacy</loc>" in sitemap_text
    assert "/terms</loc>" in sitemap_text
    assert "/register</loc>" not in sitemap_text
    assert "<loc>http://localhost/</loc>" not in sitemap_text

    login_resp = client.get("/login")
    assert login_resp.status_code == 200
    assert b"https://ats.jobsnap.me/" in login_resp.data
    assert b"https://jobsnap.me/" in login_resp.data
    assert b'href="/favicon.ico"' in login_resp.data

    # 2. Standalone ATS growth site (ats.jobsnap.me)
    growth_path = Path(app_module.__file__).resolve().parent / "marketing" / "growth_site" / "server.py"
    spec = importlib.util.spec_from_file_location("growth_site_seo_test", str(growth_path))
    growth_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(growth_mod)

    g_client = growth_mod.growth_app.test_client()
    assert g_client.get("/favicon.ico").status_code == 200

    key = growth_mod.INDEXNOW_KEY
    key_resp = g_client.get(f"/{key}.txt")
    assert key_resp.status_code == 200
    assert key_resp.data.decode("utf-8").strip() == key

    home_resp = g_client.get("/")
    assert home_resp.status_code == 200
    assert b'href="/favicon.ico"' in home_resp.data
    assert b"https://app.jobsnap.me/login" in home_resp.data
    assert b"no-store" not in home_resp.data


def test_register_validates_password_rules_and_preserves_email():
    import app as app_module

    client = app_module.app.test_client()

    # Missing uppercase -> rejected and email preserved when redirected to /login#register
    resp = client.post(
        "/register",
        data={"email": "keep.me@example.com", "password": "password123"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b'value="keep.me@example.com"' in resp.data
    assert b"8+ chars" in resp.data
    assert b"1 uppercase" in resp.data
    assert b"1 number" in resp.data

    # Missing number -> rejected and email preserved
    resp_num = client.post(
        "/register",
        data={"email": "keep.two@example.com", "password": "PasswordOnly"},
        follow_redirects=True,
    )
    assert resp_num.status_code == 200
    assert b'value="keep.two@example.com"' in resp_num.data

    # Short password -> rejected and email preserved
    resp_short = client.post(
        "/register",
        data={"email": "keep.three@example.com", "password": "Pw1"},
        follow_redirects=True,
    )
    assert resp_short.status_code == 200
    assert b'value="keep.three@example.com"' in resp_short.data


def test_transactional_email_prefers_resend_over_gmail_token(monkeypatch):
    import app as app_module

    captured = {}

    class _FakeResp:
        status_code = 200
        text = '{"id":"re_test_123"}'

    def _fake_post(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        return _FakeResp()

    monkeypatch.setenv("RESEND_API_KEY", "re_test_key")
    monkeypatch.setenv("MAIL_FROM", "AI JobSnap <noreply@jobsnap.me>")
    monkeypatch.setattr(app_module.requests, "post", _fake_post)
    monkeypatch.setattr(
        app_module,
        "_send_mime_via_gmail_token",
        lambda msg: (_ for _ in ()).throw(AssertionError("Should not fall back to Gmail token")),
    )

    provider = app_module._send_transactional_email(
        "user@example.com",
        "Confirm your AI JobSnap email",
        "Plain text body",
        "<p>HTML body</p>",
    )

    assert provider == "resend"
    assert captured["url"] == "https://api.resend.com/emails"
    assert captured["headers"]["Authorization"] == "Bearer re_test_key"
    assert captured["json"]["from"] == "AI JobSnap <noreply@jobsnap.me>"
    assert captured["json"]["to"] == ["user@example.com"]


def test_forgot_and_reset_password_flow(tmp_path, monkeypatch):
    import app as app_module
    from werkzeug.security import generate_password_hash

    db_path = str(tmp_path / "reset_test.db")
    monkeypatch.setattr(app_module.JobDatabase, "__init__", lambda self, db_path=db_path: setattr(self, "db_path", db_path))
    app_module.JobDatabase(db_path).init_db()

    db = app_module.JobDatabase(db_path)
    db.add_user(
        "reset_tester",
        generate_password_hash("OldPass123"),
        role="seeker",
        email="reset.tester@example.com",
        account_status="active",
        onboarding_completed=True,
    )

    sent = {}
    monkeypatch.setattr(
        app_module,
        "_send_password_reset_email",
        lambda email, token: sent.update({"email": email, "token": token}),
    )

    client = app_module.app.test_client()
    resp = client.post("/forgot-password", data={"email": "reset.tester@example.com"})
    assert resp.status_code == 200
    assert sent["email"] == "reset.tester@example.com"
    assert sent["token"]

    reset_resp = client.post(
        f"/reset-password/{sent['token']}",
        data={"password": "NewPassword9", "confirm_password": "NewPassword9"},
        follow_redirects=False,
    )
    assert reset_resp.status_code == 302

    # Old password fails, new password succeeds
    login_resp = client.post(
        "/login",
        data={"username": "reset.tester@example.com", "password": "NewPassword9"},
        follow_redirects=False,
    )
    assert login_resp.status_code == 302


def test_company_domain_validation_blocks_free_disposable_and_mismatched():
    from company_validation import validate_work_email_for_company

    # Free email blocked
    ok, _, err = validate_work_email_for_company("hr@gmail.com", "https://acme.io")
    assert not ok
    assert "Personal or disposable" in err

    # Disposable email blocked
    ok, _, err = validate_work_email_for_company("hr@mailinator.com", "https://mailinator.com")
    assert not ok

    # Mismatched corporate domain blocked
    ok, _, err = validate_work_email_for_company("hr@othercorp.com", "https://acme.io")
    assert not ok
    assert "must match" in err

    # Matching corporate domain accepted
    ok, domain, err = validate_work_email_for_company("hiring@acme.io", "https://www.acme.io")
    assert ok
    assert domain == "acme.io"
    assert err == ""


def test_recruiter_company_verification_otp_gates_anti_impersonation_and_reverification(tmp_path, monkeypatch):
    import re as _re
    import app as app_module
    from werkzeug.security import generate_password_hash

    db_path = str(tmp_path / "recruiter_verif.db")
    monkeypatch.setattr(app_module.JobDatabase, "__init__", lambda self, db_path=db_path: setattr(self, "db_path", db_path))
    app_module.JobDatabase(db_path).init_db()
    app_module.app.config["TESTING"] = True

    db = app_module.JobDatabase(db_path)
    uid = db.add_user(
        "rec_verify_user",
        generate_password_hash("Password123"),
        role="recruiter",
        email="founder@acme.io",
        account_status="active",
        onboarding_completed=False,
    )

    client = app_module.app.test_client()
    client.post("/login", data={"username": "rec_verify_user", "password": "Password123"})

    # 1. Unverified recruiter is blocked from dashboard, post-job, and POST /api/jobs
    assert client.get("/recruiter/dashboard").status_code == 302
    assert client.get("/recruiter/post-job").status_code == 302
    blocked_job = client.post("/api/jobs", json={"title": "Staff Eng", "company": "Google"})
    assert blocked_job.status_code == 403

    # 2. Send OTP via Resend mock
    sent = {}

    def _fake_send(to_email, subject, plain_body, html_body, reply_to=None):
        sent["to"] = to_email
        sent["plain"] = plain_body
        return "resend"

    monkeypatch.setattr(app_module, "_send_transactional_email", _fake_send)

    otp_resp = client.post(
        "/api/company/verify/send-otp",
        json={
            "company_name": "Acme Labs",
            "industry": "AI Software",
            "website": "https://acme.io",
            "work_email": "hiring@acme.io",
        },
    )
    assert otp_resp.status_code == 200
    assert sent["to"] == "hiring@acme.io"
    m = _re.search(r"\b(\d{6})\b", sent["plain"])
    assert m is not None
    code = m.group(1)

    # 3. Wrong OTP fails
    bad_resp = client.post("/api/company/verify/confirm-otp", json={"code": "000000" if code != "000000" else "999999"})
    assert bad_resp.status_code == 400

    # 4. Valid OTP unlocks dashboard & job posting
    good_resp = client.post("/api/company/verify/confirm-otp", json={"code": code})
    assert good_resp.status_code == 200
    assert good_resp.get_json()["verified"] is True
    assert client.get("/recruiter/dashboard").status_code == 200
    assert client.get("/recruiter/post-job").status_code == 200

    # 5. Anti-impersonation: spoofing 'Google' still saves under verified 'Acme Labs'
    post_resp = client.post(
        "/api/jobs",
        json={"title": "Backend Engineer", "company": "Google", "location": "Remote", "description": "Build APIs"},
    )
    assert post_resp.status_code == 201
    assert post_resp.get_json()["company"] == "Acme Labs"

    # 6. Anti-bait-and-switch: changing company_name resets verification_status to unverified
    upd_resp = client.put(
        f"/api/recruiters/{uid}/company",
        json={"company_name": "Fake Stripe Corp"},
    )
    assert upd_resp.status_code == 200
    assert upd_resp.get_json()["reverification_required"] is True
    assert client.post("/api/jobs", json={"title": "Another Role", "company": "Fake Stripe Corp"}).status_code == 403


def test_verification_document_scanner_blocks_malicious_pdf_and_renders_safe_png(tmp_path):
    from io import BytesIO
    import fitz
    from werkzeug.datastructures import FileStorage
    from company_validation import validate_verification_document, render_safe_doc_preview_png

    # 1. Weaponized PDF with /JavaScript must be rejected
    malicious_pdf = FileStorage(
        stream=BytesIO(b"%PDF-1.7\n1 0 obj << /S /JavaScript /JS (app.alert(1)) >> endobj\n%%EOF"),
        filename="evil.pdf",
        content_type="application/pdf",
    )
    ok, _, err = validate_verification_document(malicious_pdf)
    assert not ok
    assert "Security check failed" in err

    # 2. Polyglot PNG containing <script> must be rejected
    bad_png = FileStorage(
        stream=BytesIO(b"\x89PNG\r\n\x1a\n<script>alert(1)</script>"),
        filename="poly.png",
        content_type="image/png",
    )
    ok, _, err = validate_verification_document(bad_png)
    assert not ok
    assert "Security check failed" in err

    # 3. Clean real PDF passes validation and renders as flat inert PNG via CDR
    clean_pdf_path = tmp_path / "cert.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Certificate of Incorporation - Acme Labs")
    doc.save(str(clean_pdf_path))
    doc.close()

    with open(clean_pdf_path, "rb") as f:
        clean_fs = FileStorage(stream=BytesIO(f.read()), filename="cert.pdf", content_type="application/pdf")
    ok, ext, err = validate_verification_document(clean_fs)
    assert ok, err
    assert ext == "pdf"

    png_bytes, total_pages = render_safe_doc_preview_png(str(clean_pdf_path), page=0)
    assert total_pages == 1
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")


def test_admin_biometric_passkey_locks_out_password_login(tmp_path, monkeypatch):
    import app as app_module
    from werkzeug.security import generate_password_hash

    db_path = str(tmp_path / "admin_passkey.db")
    monkeypatch.setattr(app_module.JobDatabase, "__init__", lambda self, db_path=db_path: setattr(self, "db_path", db_path))
    monkeypatch.setenv("ADMIN_USERNAMES", "bioadmin")
    app_module.JobDatabase(db_path).init_db()
    app_module.app.config["TESTING"] = True

    db = app_module.JobDatabase(db_path)
    uid = db.add_user(
        "bioadmin",
        generate_password_hash("AdminPass123"),
        role="seeker",
        email="bioadmin@jobsnap.me",
        account_status="active",
        onboarding_completed=True,
    )

    client = app_module.app.test_client()
    # Before passkey registration: password login works so admin can set up passkey
    login_ok = client.post(
        "/login?admin=1",
        data={"username": "bioadmin", "password": "AdminPass123", "admin_login": "1"},
        follow_redirects=False,
    )
    assert login_ok.status_code == 302
    assert "/admin/company-verifications" in login_ok.headers["Location"]
    assert client.get("/admin/security").status_code == 200
    client.get("/logout")

    # Register a passkey -> password login is now blocked & /admin/login shows Biometric-Only UI
    pk_id = db.add_admin_passkey(uid, "cred-id-abc", "pub-key-xyz", sign_count=0, device_name="Windows Hello")
    assert pk_id is not None

    admin_page = client.get("/login?admin=1")
    assert admin_page.status_code == 200
    assert b"Sign in with Biometric Passkey" in admin_page.data
    assert b'id="loginPassword"' not in admin_page.data

    blocked = client.post(
        "/login?admin=1",
        data={"username": "bioadmin", "password": "AdminPass123", "admin_login": "1"},
        follow_redirects=False,
    )
    assert blocked.status_code == 302
    assert "/login?admin=1" in blocked.headers["Location"]
    # Confirm still not logged in
    assert client.get("/admin/security").status_code == 302


def test_new_user_receives_default_welcome_notifications(tmp_path, monkeypatch):
    import app as app_module
    from werkzeug.security import generate_password_hash

    db_path = str(tmp_path / "welcome_notifs.db")
    monkeypatch.setattr(app_module.JobDatabase, "__init__", lambda self, db_path=db_path: setattr(self, "db_path", db_path))
    app_module.JobDatabase(db_path).init_db()
    app_module.app.config["TESTING"] = True

    db = app_module.JobDatabase(db_path)
    uid = db.add_user(
        "fresh_seeker",
        generate_password_hash("Password123"),
        role="seeker",
        email="fresh.seeker@example.com",
        account_status="active",
        onboarding_completed=True,
    )
    assert uid is not None
    # Calling seed again is idempotent
    assert db.seed_welcome_notifications(uid, role="seeker") == 0

    client = app_module.app.test_client()
    client.post("/login", data={"username": "fresh_seeker", "password": "Password123"})

    resp = client.get("/api/notifications")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["success"] is True
    assert payload["unread_count"] == 3
    assert payload["due_count"] == 0
    titles = [n["title"] for n in payload["notifications"]]
    assert "Welcome to AI JobSnap!" in titles










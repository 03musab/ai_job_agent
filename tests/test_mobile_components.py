"""
Phase 1 Mobile Components & PWA Shell Unit Tests (Flask test client).

Covers:
1. Viewport cover meta, dynamic theme-color meta + pre-paint sync, manifest.json (192/512/maskable),
   and crisp PNG icons including 180x180 apple-touch-icon.
2. Mobile Bottom Tab Bar (#mobile-bottom-nav) & Unified More/Account Sheet (#mobile-more-sheet)
   rendered for authenticated seekers & recruiters, omitted on /login, /register, /onboarding.
3. Authenticated mobile top bar omits #mobile-menu (Account tab vs More sheet conflict resolved),
   while unauthenticated visitors retain #mobile-menu.
4. Adaptive Scan Launchpad on /dashboard:
   - 0 jobs -> renders #mobile-scan-launchpad-full (plus slim fallback)
   - >0 jobs -> renders #mobile-scan-launchpad-slim only (no #mobile-scan-launchpad-full)
   - Always renders #hero-progress-container and strictly ONE #search-form / #search_terms.
"""

from __future__ import annotations

import json
import sqlite3
import struct
from pathlib import Path

import pytest
from werkzeug.security import generate_password_hash


def _png_dimensions(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "Not a valid PNG signature"
    width, height = struct.unpack(">II", data[16:24])
    return width, height


@pytest.fixture()
def isolated_mobile_client(tmp_path, monkeypatch):
    import app as app_module

    jobs_db = str(tmp_path / "mobile_jobs.db")
    outreach_db = str(tmp_path / "mobile_outreach.db")
    orig_job_db = app_module.JobDatabase
    orig_out_db = app_module.OutreachDatabase

    jdb = orig_job_db(db_path=jobs_db)
    orig_out_db(db_path=outreach_db)

    monkeypatch.setattr(app_module, "JobDatabase", lambda *a, **kw: orig_job_db(db_path=jobs_db))
    monkeypatch.setattr(app_module, "OutreachDatabase", lambda *a, **kw: orig_out_db(db_path=outreach_db))

    seeker_id = jdb.add_user(
        "mobile_seeker",
        generate_password_hash("Password123!"),
        role="seeker",
        email="seeker@example.com",
        is_pro=False,
    )
    recruiter_id = jdb.add_user(
        "mobile_recruiter",
        generate_password_hash("Password123!"),
        role="recruiter",
        email="recruiter@corp.io",
        is_pro=True,
    )
    # Mark standard seeded users active; mark pending_user for /onboarding test
    pending_id = jdb.add_user(
        "onboarding_user",
        generate_password_hash("Password123!"),
        role="seeker",
        email="newbie@example.com",
        is_pro=False,
    )
    conn = sqlite3.connect(jobs_db)
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "account_status" in cols:
            conn.execute("UPDATE users SET account_status = 'active' WHERE id IN (?, ?, ?)", (seeker_id, recruiter_id, pending_id))
        if "onboarding_completed" in cols:
            conn.execute("UPDATE users SET onboarding_completed = 1 WHERE id IN (?, ?)", (seeker_id, recruiter_id))
            conn.execute("UPDATE users SET onboarding_completed = 0 WHERE id = ?", (pending_id,))
        conn.commit()
    finally:
        conn.close()

    client = app_module.app.test_client()
    return {
        "client": client,
        "jdb": jdb,
        "app_module": app_module,
        "seeker_id": seeker_id,
        "recruiter_id": recruiter_id,
        "pending_id": pending_id,
    }


def test_pwa_manifest_and_native_icons(isolated_mobile_client):
    client = isolated_mobile_client["client"]

    # Manifest endpoint
    m_resp = client.get("/static/manifest.json")
    assert m_resp.status_code == 200
    manifest = json.loads(m_resp.data.decode("utf-8"))
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == "/dashboard"

    icons = manifest["icons"]
    sizes_and_purposes = {(i["sizes"], i.get("purpose", "any")) for i in icons}
    assert ("192x192", "any") in sizes_and_purposes
    assert ("512x512", "any") in sizes_and_purposes
    assert ("512x512", "maskable") in sizes_and_purposes

    # Verify every PNG icon serves 200 OK with exact pixel dimensions
    expected_icons = {
        "/static/assets/apple-touch-icon.png": (180, 180),
        "/static/assets/jobsnap-logo-192.png": (192, 192),
        "/static/assets/jobsnap-logo-512.png": (512, 512),
        "/static/assets/jobsnap-logo-maskable-512.png": (512, 512),
    }
    for url, dims in expected_icons.items():
        resp = client.get(url)
        assert resp.status_code == 200, f"Icon missing: {url}"
        assert _png_dimensions(resp.data) == dims


def test_unauthenticated_and_auth_pages_omit_mobile_bottom_nav(isolated_mobile_client):
    client = isolated_mobile_client["client"]

    # Public page (/terms) retains #mobile-menu and omits #mobile-bottom-nav
    public_page = client.get("/terms")
    assert public_page.status_code == 200
    assert b"viewport-fit=cover" in public_page.data
    assert b'id="theme-color-meta"' in public_page.data
    assert b"apple-touch-icon.png" in public_page.data
    assert b"manifest.json" in public_page.data
    assert b'id="mobile-menu"' in public_page.data
    assert b'id="mobile-bottom-nav"' not in public_page.data

    # /login and /register omit #mobile-bottom-nav
    for path in ("/login", "/register"):
        r = client.get(path, follow_redirects=True)
        assert r.status_code == 200
        assert b'id="mobile-bottom-nav"' not in r.data
        assert b'id="mobile-more-sheet"' not in r.data

    # /onboarding omits #mobile-bottom-nav even when authenticated
    client.post("/login", data={"username": "onboarding_user", "password": "Password123!"})
    ob = client.get("/onboarding")
    assert ob.status_code == 200
    assert b'id="mobile-bottom-nav"' not in ob.data
    assert b'id="mobile-more-sheet"' not in ob.data


def test_seeker_dashboard_adaptive_launchpad_and_single_search_form(isolated_mobile_client):
    client = isolated_mobile_client["client"]
    jdb = isolated_mobile_client["jdb"]
    app_module = isolated_mobile_client["app_module"]
    seeker_id = isolated_mobile_client["seeker_id"]

    client.post("/login", data={"username": "mobile_seeker", "password": "Password123!"})

    # Case A: First-time user (0 jobs) -> Full Launchpad card present
    r0 = client.get("/dashboard")
    assert r0.status_code == 200
    html0 = r0.data.decode("utf-8")

    assert 'id="mobile-bottom-nav"' in html0
    assert 'id="mobile-top-scan-btn"' in html0
    assert 'id="mobile-tab-scan-btn"' not in html0
    assert 'id="mobile-more-sheet"' in html0
    # Account tab vs More sheet conflict resolved: authenticated navbar omits #mobile-menu
    assert 'id="mobile-menu"' not in html0
    assert 'id="mobile-scan-launchpad-full"' in html0
    assert 'id="mobile-scan-launchpad-slim"' in html0
    assert 'id="hero-progress-container"' in html0
    assert 'window.JobSnapScanStore' in html0
    assert 'window.syncThemeColorMeta' in html0
    # Strictly ONE search form & search_terms input
    assert html0.count('id="search-form"') == 1
    assert html0.count('id="search_terms"') == 1

    # Case B: Returning user (> 0 jobs) -> Slim Status Bar only (no Full Launchpad card)
    job = app_module.Job(
        title="Backend Python Engineer",
        company="Acme AI",
        location="Remote",
        salary="$140k",
        link="https://example.com/jobs/1",
        description="Build scalable Flask and AI services.",
        keywords=["Python", "Flask"],
        skills=["Python", "SQL"],
        experience="2-4 yrs",
        job_type="Full-time",
        posted_date="Today",
        source="JobSnap",
        relevance_score=91.0,
        deadline="",
    )
    jdb.add_job(job, user_id=seeker_id, sync_calendar=False)

    r1 = client.get("/dashboard")
    assert r1.status_code == 200
    html1 = r1.data.decode("utf-8")
    assert 'id="mobile-scan-launchpad-full"' not in html1
    assert 'id="mobile-scan-launchpad-slim"' in html1
    assert 'id="hero-progress-container"' in html1
    assert html1.count('id="search-form"') == 1
    assert html1.count('id="search_terms"') == 1


def test_recruiter_renders_recruiter_bottom_nav_and_more_sheet(isolated_mobile_client):
    client = isolated_mobile_client["client"]
    client.post("/login", data={"username": "mobile_recruiter", "password": "Password123!"})

    resp = client.get("/recruiter/company")
    assert resp.status_code == 200
    html = resp.data.decode("utf-8")

    assert 'id="mobile-bottom-nav"' in html
    assert 'id="mobile-top-post-job-btn"' in html
    assert 'id="mobile-tab-post-job-btn"' not in html
    assert 'id="mobile-more-sheet"' in html
    assert 'id="mobile-menu"' not in html

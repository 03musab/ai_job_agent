"""Regression & verification tests for the overnight QA, security, accuracy, and performance sprint."""

import gzip
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = str(Path(__file__).resolve().parents[1])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("FLASK_ENV", "testing")

import analytics_service
import app as app_mod


class OvernightQAFixesTestCase(unittest.TestCase):
    def setUp(self):
        self.app = app_mod.app
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    # ── Phase 1 & 2: UI Safety & Security ────────────────────────────────────
    def test_01_learning_path_null_analysis_guard_and_no_unsafe_filter(self):
        repo = Path(__file__).resolve().parents[1]
        lp_html = (repo / "templates" / "learning_path.html").read_text(encoding="utf-8")
        self.assertIn("analysis?.strong_skills?.length", lp_html)

        mv_html = (repo / "templates" / "message_vault.html").read_text(encoding="utf-8")
        self.assertNotIn("| safe", mv_html)
        self.assertNotIn("|safe", mv_html)

    def test_02_client_ip_ignores_spoofed_xff_header(self):
        with self.app.test_request_context(
            "/login",
            environ_base={"REMOTE_ADDR": "198.51.100.7"},
            headers={"X-Forwarded-For": "203.0.113.99, 10.0.0.1"},
        ):
            self.assertEqual(app_mod._client_ip(), "198.51.100.7")

    def test_03_security_headers_and_urlopen_scheme_validation(self):
        resp = self.client.get("/login")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(resp.headers.get("X-Frame-Options"), "SAMEORIGIN")
        self.assertIn("camera=()", resp.headers.get("Permissions-Policy", ""))

        self.assertEqual(
            analytics_service._validate_http_url("https://ats.jobsnap.me/api/leads"),
            "https://ats.jobsnap.me/api/leads",
        )
        for bad_url in ("file:///etc/passwd", "ftp://example.com/a", "javascript:alert(1)", "http://"):
            with self.assertRaises(ValueError):
                analytics_service._validate_http_url(bad_url)

    # ── Phase 3: Job-Scan Accuracy, Dedupe & Salary ──────────────────────────
    def test_04_word_boundary_and_domain_gate_block_false_positives(self):
        scraper_java = app_mod.EnhancedJobScraper(["Java"], "Pune", "2-5", "Full-time", user_id=0)
        scraper_java.user_skills = {"java", "spring boot", "kafka", "mysql"}
        scraper_go = app_mod.EnhancedJobScraper(["Go"], "Remote", "3-6", "Full-time", user_id=0)
        scraper_go.user_skills = {"go", "golang", "kubernetes", "grpc"}

        js_trap = app_mod.Job(
            title="Senior JavaScript React Developer",
            company="WebCo",
            location="Pune",
            salary="N/A",
            link="https://example.local/1",
            description="React, JavaScript, TypeScript, CSS, Next.js",
            keywords="",
            skills=["javascript", "react", "typescript"],
            experience="2-4 years",
            job_type="Full-time",
            posted_date="1 day ago",
            source="LinkedIn",
            deadline="",
            min_experience_years=2,
            max_experience_years=4,
            extracted_tools="figma,vercel",
            extracted_soft_skills="communication",
        )
        google_trap = app_mod.Job(
            title="Google Ads & Logistics Manager",
            company="AdCo",
            location="Remote",
            salary="N/A",
            link="https://example.local/2",
            description="Google Ads, MongoDB marketing analytics, logistics operations",
            keywords="",
            skills=["seo", "marketing", "logistics"],
            experience="3-5 years",
            job_type="Full-time",
            posted_date="1 day ago",
            source="LinkedIn",
            deadline="",
            min_experience_years=3,
            max_experience_years=5,
        )
        real_java = app_mod.Job(
            title="Java Backend Developer",
            company="FinCo",
            location="Pune, India",
            salary="N/A",
            link="https://example.local/3",
            description="Microservices in Java, Spring Boot, Kafka, and MySQL.",
            keywords="",
            skills=["java", "spring boot", "kafka", "mysql"],
            experience="2-4 years",
            job_type="Full-time",
            posted_date="1 day ago",
            source="LinkedIn",
            deadline="",
            min_experience_years=2,
            max_experience_years=4,
        )
        stale_java = app_mod.Job(
            title="Java Backend Developer",
            company="GhostCo",
            location="Pune, India",
            salary="N/A",
            link="https://example.local/4",
            description="Java Spring Boot backend role",
            keywords="",
            skills=["java", "spring boot"],
            experience="2-4 years",
            job_type="Full-time",
            posted_date="4 months ago",
            source="LinkedIn",
            deadline="",
            min_experience_years=2,
            max_experience_years=4,
        )

        self.assertLess(scraper_java._calculate_relevance_score(js_trap), 35.0)
        self.assertLess(scraper_go._calculate_relevance_score(google_trap), 35.0)
        self.assertGreaterEqual(scraper_java._calculate_relevance_score(real_java), 85.0)
        self.assertLess(scraper_java._calculate_relevance_score(stale_java), 50.0)

    def test_05_canonical_dedupe_salary_currency_and_honest_enrichment(self):
        pairs = [
            (("Senior Python Developer", "Acme Inc.", "Bengaluru, India"), ("Senior Python Developer", "Acme", "Bangalore, Karnataka, India")),
            (("Software Engineer - Backend", "Razorpay Pvt. Ltd.", "Bengaluru"), ("Software Engineer (Backend)", "Razorpay Technologies Private Limited", "Bengaluru, India")),
            (("Backend Engineer", "CRED Technologies", "Bengaluru"), ("Backend Engineer", "CRED", "BLR")),
            (("DevOps Engineer", "Stripe, Inc.", "Remote - US"), ("DevOps Engineer", "Stripe", "Remote")),
        ]
        for a, b in pairs:
            self.assertEqual(app_mod.canonical_job_hash_parts(*a), app_mod.canonical_job_hash_parts(*b))

        for non_us_loc in ("Coimbatore, India", "Cochin, India", "Calcutta, India", "Sydney, Australia", "Berlin, Germany"):
            self.assertTrue(
                app_mod.format_salary("N/A", title="Software Engineer", min_exp=2, max_exp=4, location=non_us_loc).startswith("₹"),
                f"Expected INR for {non_us_loc}",
            )
        for us_loc in ("Austin, TX", "New York, NY", "San Francisco, CA", "United States (Remote)"):
            self.assertTrue(
                app_mod.format_salary("N/A", title="Software Engineer", min_exp=2, max_exp=4, location=us_loc).startswith("$"),
                f"Expected USD for {us_loc}",
            )

        garbage = {"id": 42, "title": "Truck Driver", "location": "Bengaluru", "salary": "N/A", "skills": "driving", "relevance_score": 10.0}
        enriched = app_mod.enrich_job_data(dict(garbage), user_skills=["python", "fastapi"])
        self.assertEqual(enriched["match_score"], 10)

    # ── Phase 4: DB Indexes, N+1 Fix & Gzip/Caching ──────────────────────────
    def test_06_hot_queries_use_indexes_without_full_scans_or_temp_btrees(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db_path = os.path.join(tmp, "idx_test.db")
            app_mod.JobDatabase(db_path)
            conn = sqlite3.connect(db_path)
            cur = conn.cursor()
            queries = {
                "jobs_by_user_ordered": ("SELECT * FROM jobs WHERE user_id = 1 ORDER BY found_date DESC LIMIT 20", ()),
                "jobs_by_user_score": ("SELECT * FROM jobs WHERE user_id = 1 ORDER BY relevance_score DESC LIMIT 20", ()),
                "jobs_by_user_status": ("SELECT COUNT(*) FROM jobs WHERE user_id = 1 AND status = ?", ("saved",)),
                "existing_hashes": ("SELECT job_hash FROM jobs WHERE user_id = 1", ()),
                "reminders_active": ("SELECT * FROM user_reminders WHERE user_id = 1 AND is_completed = 0 ORDER BY remind_at ASC", ()),
                "apps_by_job": ("SELECT * FROM job_applications WHERE job_id = 1", ()),
                "recruiter_notifs": ("SELECT * FROM recruiter_notifications WHERE recruiter_id = 1 AND is_read = 0 ORDER BY created_at DESC", ()),
                "referrals_by_referrer": ("SELECT COUNT(*) FROM user_referrals WHERE referrer_user_id = 1", ()),
            }
            for name, (sql, params) in queries.items():
                plan = " | ".join(r[3] for r in cur.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall())
                self.assertIn("USING", plan, f"{name} did not use an index: {plan}")
                self.assertNotIn("TEMP B-TREE", plan, f"{name} used TEMP B-TREE: {plan}")
            conn.close()

    def test_07_campaign_analytics_batched_without_n_plus_one(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db_path = os.path.join(tmp, "outreach_test.db")
            odb = app_mod.OutreachDatabase(db_path)
            conn = sqlite3.connect(db_path)
            cur = conn.cursor()
            for i in range(5):
                cur.execute(
                    "INSERT INTO campaigns (user_id, campaign_name, created_date) VALUES (?, ?, ?)",
                    (1, f"Camp {i}", f"2026-12-0{i+1}"),
                )
                cid = cur.lastrowid
                cur.execute(
                    "INSERT INTO outreach_logs (user_id, campaign_id, contact_id, channel, sent_date, status) VALUES (?, ?, ?, 'email', '2026-12-10', 'replied')",
                    (1, cid, i + 1),
                )
                cur.execute(
                    "INSERT INTO outreach_logs (user_id, campaign_id, contact_id, channel, sent_date, status) VALUES (?, ?, ?, 'email', '2026-12-10', 'sent')",
                    (1, cid, i + 100),
                )
            conn.commit()
            conn.close()

            campaigns = odb.get_campaigns_with_analytics(1)
            self.assertEqual(len(campaigns), 5)
            for c in campaigns:
                self.assertEqual(c["analytics"]["total_sent"], 2)
                self.assertEqual(c["analytics"]["replied_count"], 1)
                self.assertEqual(c["analytics"]["reply_rate"], 50.0)

    def test_08_gzip_compression_and_static_cache_control(self):
        resp_login = self.client.get("/login", headers={"Accept-Encoding": "gzip, deflate"})
        self.assertEqual(resp_login.status_code, 200)
        self.assertEqual(resp_login.headers.get("Content-Encoding"), "gzip")
        self.assertIn("Accept-Encoding", resp_login.headers.get("Vary", ""))
        decompressed = gzip.decompress(resp_login.data)
        self.assertGreater(len(decompressed), len(resp_login.data) * 2)
        self.assertIn(b"<!DOCTYPE html", decompressed[:200])

        resp_css = self.client.get("/static/css/output.css", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(resp_css.status_code, 200)
        self.assertEqual(resp_css.headers.get("Content-Encoding"), "gzip")
        self.assertIn("max-age=86400", resp_css.headers.get("Cache-Control", ""))
        self.assertLess(len(resp_css.data), 25000)

    def test_09_global_csrf_blocks_cross_origin_and_missing_token(self):
        from unittest.mock import patch
        from werkzeug.security import generate_password_hash
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db_path = os.path.join(tmp, "csrf_test.db")
            orig_init = app_mod.JobDatabase.__init__

            def _tmp_jdb_init(this, db_path_arg=db_path):
                orig_init(this, db_path)

            orig_enabled = self.app.config.get("CSRF_PROTECT_ENABLED")
            try:
                with patch.object(app_mod.JobDatabase, "__init__", _tmp_jdb_init):
                    jdb = app_mod.JobDatabase()
                    jdb.add_user(
                        "csrf_user",
                        generate_password_hash("StrongPass1!"),
                        role="seeker",
                        email="csrf@example.test",
                        account_status="active",
                        onboarding_completed=True,
                    )
                    self.app.config["CSRF_PROTECT_ENABLED"] = True
                    r_login = self.client.post("/login", data={"username": "csrf_user", "password": "StrongPass1!"})
                    self.assertIn(r_login.status_code, (200, 302))
                    with self.client.session_transaction() as sess:
                        sess["csrf_token"] = "valid-session-csrf-token-123"

                    # 1. Cross-origin Origin header must be blocked with 403
                    r_origin = self.client.post(
                        "/api/notifications/read-all",
                        json={},
                        headers={"Origin": "https://evil.example", "X-CSRFToken": "valid-session-csrf-token-123"},
                    )
                    self.assertEqual(r_origin.status_code, 403)

                    # 2. Cross-site Sec-Fetch-Site must be blocked with 403
                    r_sec = self.client.post(
                        "/api/notifications/read-all",
                        json={},
                        headers={"Sec-Fetch-Site": "cross-site", "X-CSRFToken": "valid-session-csrf-token-123"},
                    )
                    self.assertEqual(r_sec.status_code, 403)

                    # 3. Missing CSRF token when enabled must be blocked with 403
                    r_missing = self.client.post("/api/notifications/read-all", json={})
                    self.assertEqual(r_missing.status_code, 403)

                    # 4. Valid same-origin + matching X-CSRFToken passes CSRF gate (not 403)
                    r_ok = self.client.post(
                        "/api/notifications/read-all",
                        json={},
                        headers={"X-CSRFToken": "valid-session-csrf-token-123", "Origin": "http://localhost"},
                    )
                    self.assertNotEqual(r_ok.status_code, 403)
            finally:
                if orig_enabled is None:
                    self.app.config.pop("CSRF_PROTECT_ENABLED", None)
                else:
                    self.app.config["CSRF_PROTECT_ENABLED"] = orig_enabled

    def test_10_experience_filter_entry_mid_senior_accuracy(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db_path = os.path.join(tmp, "exp_filter.db")
            jdb = app_mod.JobDatabase(db_path)
            uid = 1
            sample_jobs = [
                ("Junior Python Developer", "CoA", "Bengaluru", "0-2 years", 0, 2),
                ("Software Engineering Intern", "CoB", "Bengaluru", "Fresher", None, None),
                ("Software Engineer", "CoC", "Bengaluru", "3-5 years", 3, 5),
                ("Backend Engineer", "CoD", "Bengaluru", "", None, None),
                ("Senior Staff Engineer", "CoE", "Bengaluru", "7+ years", 7, None),
                ("Principal Cloud Architect", "CoF", "Bengaluru", "", None, None),
            ]
            for idx, (title, comp, loc, exp_str, mn, mx) in enumerate(sample_jobs):
                jdb.add_job(
                    app_mod.Job(
                        title=title, company=comp, location=loc, salary="N/A",
                        link=f"https://example.test/{idx}", description="Python SQL",
                        keywords=[], skills=["python"], experience=exp_str,
                        job_type="Full-time", posted_date="Today", source="LinkedIn",
                        deadline="", min_experience_years=mn, max_experience_years=mx,
                    ),
                    user_id=uid,
                    sync_calendar=False,
                )

            entry_jobs, _ = jdb.get_jobs_for_user(uid, experience_filter="entry")
            entry_titles = {j["title"] for j in entry_jobs}
            self.assertIn("Junior Python Developer", entry_titles)
            self.assertIn("Software Engineering Intern", entry_titles)
            self.assertNotIn("Senior Staff Engineer", entry_titles)
            self.assertNotIn("Principal Cloud Architect", entry_titles)
            self.assertNotIn("Software Engineer", entry_titles)

            mid_jobs, _ = jdb.get_jobs_for_user(uid, experience_filter="mid")
            mid_titles = {j["title"] for j in mid_jobs}
            self.assertIn("Software Engineer", mid_titles)
            self.assertIn("Backend Engineer", mid_titles)
            self.assertNotIn("Senior Staff Engineer", mid_titles)
            self.assertNotIn("Principal Cloud Architect", mid_titles)
            self.assertNotIn("Junior Python Developer", mid_titles)

            senior_jobs, _ = jdb.get_jobs_for_user(uid, experience_filter="senior")
            senior_titles = {j["title"] for j in senior_jobs}
            self.assertIn("Senior Staff Engineer", senior_titles)
            self.assertIn("Principal Cloud Architect", senior_titles)
            self.assertNotIn("Junior Python Developer", senior_titles)
            self.assertNotIn("Software Engineering Intern", senior_titles)


if __name__ == "__main__":
    unittest.main()

"""
Automated tests for progressive per-user scraper cooldown (15s -> 30s -> 30s -> 30s...),
search scan reliability, and Saved Preset Play enforcement during cooldown.
"""

import os
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from flask import g
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module
from app import app, JobDatabase, _run_job_hunt_impl, _LocalTaskContext


class CooldownTestDatabase(JobDatabase):
    def __init__(self, db_path="test_scraper_cooldown.db"):
        super().__init__(db_path)


class ScraperCooldownTestCase(unittest.TestCase):
    def setUp(self):
        self.test_db_path = "test_scraper_cooldown.db"
        if os.path.exists(self.test_db_path):
            os.remove(self.test_db_path)

        self.db_patcher = patch("app.JobDatabase", side_effect=CooldownTestDatabase)
        self.db_patcher.start()

        app.config["TESTING"] = True
        app.config["WTF_CSRF_ENABLED"] = False
        app.config["SECRET_KEY"] = "test-cooldown-secret-key"
        app.config["DISABLE_RATE_LIMIT"] = True

        self.client = app.test_client()
        self.app_context = app.app_context()
        self.app_context.push()

        db = CooldownTestDatabase()
        db.init_db()

    def tearDown(self):
        self.db_patcher.stop()
        self.app_context.pop()
        if os.path.exists(self.test_db_path):
            try:
                os.remove(self.test_db_path)
            except OSError:
                pass

    def _create_and_login(self, username, email, password="password123"):
        db = CooldownTestDatabase()
        uid = db.add_user(
            username,
            generate_password_hash(password),
            role="seeker",
            email=email,
            account_status="active",
            onboarding_completed=True,
        )
        g.pop("_login_user", None)
        self.client.get("/logout")
        g.pop("_login_user", None)
        resp = self.client.post("/login", data={"username": username, "password": password})
        self.assertIn(resp.status_code, (200, 302))
        g.pop("_login_user", None)
        return uid

    def test_01_progressive_cooldown_schedule_120_180(self):
        """1st scrape completion triggers 120s cooldown; 2nd, 3rd, 4th each trigger 180s."""
        uid = self._create_and_login("cd_user_1", "cd1@example.com")
        db = CooldownTestDatabase()

        # Before any scrape: ready, next cooldown will be 120s
        initial = db.get_scrape_cooldown_status(uid, now=1000.0)
        self.assertTrue(initial["can_scrape"])
        self.assertEqual(initial["cooldown_remaining"], 0)
        self.assertEqual(initial["completed_count"], 0)
        self.assertEqual(initial["next_cooldown_seconds"], 120)

        # 1st completion -> 120s
        c1 = db.record_scrape_completion(uid, now=1000.0)
        self.assertEqual(c1["completed_count"], 1)
        self.assertEqual(c1["cooldown_seconds"], 120)
        self.assertEqual(c1["cooldown_remaining"], 120)
        self.assertEqual(c1["next_cooldown_seconds"], 180)

        # At t=1100s -> still 20s remaining
        mid1 = db.get_scrape_cooldown_status(uid, now=1100.0)
        self.assertFalse(mid1["can_scrape"])
        self.assertEqual(mid1["cooldown_remaining"], 20)

        # At t=1121s -> unlocked
        after1 = db.get_scrape_cooldown_status(uid, now=1121.0)
        self.assertTrue(after1["can_scrape"])
        self.assertEqual(after1["cooldown_remaining"], 0)

        # 2nd, 3rd, 4th completions -> 180s each
        for expected_count, base_t in ((2, 1200.0), (3, 1400.0), (4, 1600.0)):
            c = db.record_scrape_completion(uid, now=base_t)
            self.assertEqual(c["completed_count"], expected_count)
            self.assertEqual(c["cooldown_seconds"], 180)
            self.assertEqual(c["cooldown_remaining"], 180)
            self.assertEqual(c["next_cooldown_seconds"], 180)

            blocked = db.get_scrape_cooldown_status(uid, now=base_t + 100.0)
            self.assertFalse(blocked["can_scrape"])
            self.assertEqual(blocked["cooldown_remaining"], 80)

            unlocked = db.get_scrape_cooldown_status(uid, now=base_t + 181.0)
            self.assertTrue(unlocked["can_scrape"])
            self.assertEqual(unlocked["cooldown_remaining"], 0)

    def test_02_start_scrape_search_jobs_and_saved_preset_blocked_during_cooldown(self):
        """/start_scrape, /search_jobs, and /apply_profile/<id> all return 429 during cooldown."""
        uid = self._create_and_login("cd_user_2", "cd2@example.com")
        db = CooldownTestDatabase()
        profile_id = db.save_search_profile(uid, "Python Remote", "Python, Flask", "Remote", "2-5 yrs", "Full-time")
        self.assertIsNotNone(profile_id)

        # Before cooldown: saved preset play works (200) and returns profile
        preset_ok = self.client.post(f"/apply_profile/{profile_id}", headers={"Accept": "application/json"})
        self.assertEqual(preset_ok.status_code, 200)
        preset_data = preset_ok.get_json()
        self.assertTrue(preset_data["success"])
        self.assertEqual(preset_data["profile"]["search_terms"], "Python, Flask")

        # Simulate completing 1st scrape via _run_job_hunt_impl (mocking JobHunter.run)
        with patch("app.JobHunter.run", return_value={"new_jobs_count": 3, "total_found": 5}):
            res = _run_job_hunt_impl(
                _LocalTaskContext("task-1"),
                uid,
                ["Python"],
                "Remote",
                "",
                "",
                "fast",
            )
        self.assertEqual(res["cooldown_seconds"], 120)
        self.assertEqual(res["completed_count"], 1)

        # /api/scrape_cooldown reports active 120s cooldown
        cd_api = self.client.get("/api/scrape_cooldown")
        self.assertEqual(cd_api.status_code, 200)
        cd_json = cd_api.get_json()
        self.assertFalse(cd_json["can_scrape"])
        self.assertGreater(cd_json["cooldown_remaining"], 0)
        self.assertLessEqual(cd_json["cooldown_remaining"], 120)

        # /start_scrape blocked with 429
        r_start = self.client.post("/start_scrape", data={"search_terms": "Python", "scan_mode": "fast"})
        self.assertEqual(r_start.status_code, 429)
        self.assertGreater(r_start.get_json()["cooldown_remaining"], 0)

        # /search_jobs blocked with 429
        r_legacy = self.client.post("/search_jobs", data={"search_terms": "Python"})
        self.assertEqual(r_legacy.status_code, 429)
        self.assertGreater(r_legacy.get_json()["cooldown_remaining"], 0)

        # Saved preset Play (/apply_profile/<id>) blocked with 429 during cooldown!
        r_preset = self.client.post(f"/apply_profile/{profile_id}", headers={"Accept": "application/json"})
        self.assertEqual(r_preset.status_code, 429)
        self.assertFalse(r_preset.get_json()["success"])
        self.assertGreater(r_preset.get_json()["cooldown_remaining"], 0)

        # Fast-forward expiry in DB so cooldown is over
        db.record_scrape_completion(uid, now=time.time() - 200.0)
        # Preset Play unlocks again (200) and /start_scrape works cleanly
        r_preset_after = self.client.post(f"/apply_profile/{profile_id}", headers={"Accept": "application/json"})
        self.assertEqual(r_preset_after.status_code, 200)

        with patch("app._dispatch_background_task", return_value=SimpleNamespace(id="mock-task-2")):
            r_start_after = self.client.post(
                "/start_scrape",
                data={"search_terms": "Python, Flask", "location": "Remote", "scan_mode": "deep"},
            )
        self.assertEqual(r_start_after.status_code, 200)
        self.assertEqual(r_start_after.get_json()["task_id"], "mock-task-2")
        self.assertEqual(r_start_after.get_json()["scan_mode"], "deep")

    def test_03_active_scan_blocks_concurrent_start_and_releases_on_error(self):
        """Concurrent scrape/preset blocked while scan is active; crash releases lock cleanly."""
        uid = self._create_and_login("cd_user_3", "cd3@example.com")
        db = CooldownTestDatabase()
        profile_id = db.save_search_profile(uid, "React Jobs", "React", "Remote", "", "")

        # Acquire active slot via /start_scrape
        with patch("app._dispatch_background_task", return_value=SimpleNamespace(id="live-task-1")):
            r1 = self.client.post("/start_scrape", data={"search_terms": "React", "scan_mode": "fast"})
        self.assertEqual(r1.status_code, 200)

        # Second concurrent /start_scrape and preset Play must both be blocked with 429
        r2 = self.client.post("/start_scrape", data={"search_terms": "Node", "scan_mode": "fast"})
        self.assertEqual(r2.status_code, 429)
        self.assertTrue(r2.get_json()["active"])

        r_preset = self.client.post(f"/apply_profile/{profile_id}")
        self.assertEqual(r_preset.status_code, 429)
        self.assertTrue(r_preset.get_json()["active"])

        # Simulated unexpected crash in _run_job_hunt_impl releases the active lock
        with patch("app.JobHunter.run", side_effect=RuntimeError("network blip")):
            with self.assertRaises(RuntimeError):
                _run_job_hunt_impl(_LocalTaskContext("live-task-1"), uid, ["React"], "Remote", "", "", "fast")

        # User is NOT permanently stuck
        status_after_err = db.get_scrape_cooldown_status(uid)
        self.assertTrue(status_after_err["can_scrape"])
        self.assertFalse(status_after_err["active"])

    def test_04_per_user_cooldown_isolation(self):
        """User A's cooldown never blocks User B from scraping or playing saved presets."""
        uid_a = self._create_and_login("cd_user_a", "cda@example.com")
        db = CooldownTestDatabase()
        db.record_scrape_completion(uid_a)  # User A now on 15s cooldown

        # Login as User B
        uid_b = self._create_and_login("cd_user_b", "cdb@example.com")
        prof_b = db.save_search_profile(uid_b, "Go Backend", "Golang", "Remote", "", "")

        self.assertFalse(db.get_scrape_cooldown_status(uid_a)["can_scrape"])
        self.assertTrue(db.get_scrape_cooldown_status(uid_b)["can_scrape"])

        r_preset_b = self.client.post(f"/apply_profile/{prof_b}")
        self.assertEqual(r_preset_b.status_code, 200)

        with patch("app._dispatch_background_task", return_value=SimpleNamespace(id="user-b-task")):
            r_start_b = self.client.post("/start_scrape", data={"search_terms": "Golang", "scan_mode": "fast"})
        self.assertEqual(r_start_b.status_code, 200)

    def test_05_multi_city_experience_and_contract_format_filters(self):
        """Multi-city locations, bare numeric experience ('1'), and contract format ('Full-time') work end-to-end."""
        from app import EnhancedJobScraper, Job

        scraper = EnhancedJobScraper(
            search_terms=["React"],
            location="Mumbai, Hyderabad",
            experience="1",
            job_type="Full-time",
            user_id=1,
            scan_mode="fast",
        )
        self.assertEqual(scraper.locations, ["Mumbai", "Hyderabad"])
        self.assertEqual(scraper.user_exp_range, (1, 1))
        self.assertEqual(scraper._linkedin_experience_filter(), "2,3")
        self.assertEqual(scraper._linkedin_job_type_filter(), "F")

        # Location matching works for both Mumbai and Hyderabad, rejects unrelated cities
        self.assertTrue(scraper._location_matches("Mumbai, Maharashtra, India"))
        self.assertTrue(scraper._location_matches("Hyderabad, Telangana, India"))
        self.assertFalse(scraper._location_matches("Austin, TX"))

        # Experience matching keeps 0-2 yr roles, rejects Senior / 5+ yr roles
        junior_job = scraper._create_job_object_from_raw_data({
            "title": "React Frontend Developer",
            "company": "FinTech Co",
            "location": "Hyderabad, India",
            "link": "https://example.com/1",
            "description": "Looking for 0-2 years of React and TypeScript experience.",
            "job_type": "Full-time",
            "source": "LinkedIn",
        })
        senior_job = scraper._create_job_object_from_raw_data({
            "title": "Senior React Engineer",
            "company": "BigCo",
            "location": "Mumbai, India",
            "link": "https://example.com/2",
            "description": "Requires 6+ years of production React architecture.",
            "job_type": "Full-time",
            "source": "LinkedIn",
        })
        intern_job = scraper._create_job_object_from_raw_data({
            "title": "React Developer Intern",
            "company": "Startup",
            "location": "Mumbai, India",
            "link": "https://example.com/3",
            "description": "6 month paid internship with stipend.",
            "job_type": "",
            "source": "LinkedIn",
        })
        self.assertTrue(scraper._matches_experience_filter(junior_job))
        self.assertFalse(scraper._matches_experience_filter(senior_job))
        self.assertEqual(intern_job.job_type, "Internship")
        self.assertTrue(scraper._matches_job_type_filter(junior_job))
        self.assertFalse(scraper._matches_job_type_filter(intern_job))

    def test_06_admin_has_no_scrape_cooldown(self):
        """Admin users (ADMIN_USERNAMES or role='admin') have 0s cooldown and are never rate-limited by cooldown."""
        admin_uid = self._create_and_login("superadmin_cd", "superadmin_cd@example.com")
        db = CooldownTestDatabase()

        with patch.dict(os.environ, {"ADMIN_USERNAMES": "superadmin_cd"}):
            initial = db.get_scrape_cooldown_status(admin_uid, now=1000.0)
            self.assertTrue(initial["can_scrape"])
            self.assertEqual(initial["cooldown_remaining"], 0)
            self.assertEqual(initial["next_cooldown_seconds"], 0)
            self.assertTrue(initial.get("is_admin_exempt"))

            # Completing a scrape produces 0s cooldown for admin
            c1 = db.record_scrape_completion(admin_uid, now=1000.0)
            self.assertEqual(c1["cooldown_seconds"], 0)
            self.assertEqual(c1["cooldown_remaining"], 0)
            self.assertEqual(c1["next_cooldown_seconds"], 0)
            self.assertTrue(c1["can_scrape"])

            # Admin can immediately start another scrape via /start_scrape
            with patch("app._dispatch_background_task", return_value=SimpleNamespace(id="admin-task-2")):
                resp = self.client.post("/start_scrape", data={"search_terms": "React", "scan_mode": "fast"})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.get_json()["next_cooldown_seconds"], 0)

    def test_07_fuzzy_city_typo_modern_skills_and_jobspy_mapping(self):
        """Typo cities like 'Delhi, banglore' normalize cleanly, modern skills extract accurately, and JobSpy maps params."""
        from app import EnhancedJobScraper

        scraper = EnhancedJobScraper(
            search_terms=["React"],
            location="Delhi, banglore",
            experience="1",
            job_type="Full-time",
            user_id=1,
            scan_mode="fast",
        )
        self.assertEqual(scraper.locations, ["Delhi", "Bengaluru"])
        self.assertEqual(scraper._infer_country_for_city("Bengaluru"), "India")
        self.assertEqual(scraper._infer_country_for_city("Delhi"), "India")
        self.assertEqual(scraper._jobspy_job_type_filter(), "fulltime")
        self.assertTrue(scraper._location_matches("Bangalore Urban, Karnataka, India"))
        self.assertTrue(scraper._location_matches("New Delhi, Delhi, India"))

        job = scraper._create_job_object_from_raw_data({
            "title": "Frontend Developer (React / Next.js)",
            "company": "Razorpay",
            "location": "Bengaluru, Karnataka",
            "link": "https://example.com/react-1",
            "description": "Build web apps with React, Next.js, TypeScript, Tailwind CSS, Vite, Zustand, and Playwright. 1-2 years experience.",
            "job_type": "Full-time",
            "source": "Indeed",
        })
        extracted = {s.lower() for s in job.skills}
        for expected in ("react", "next.js", "typescript", "tailwind css", "vite", "zustand", "playwright"):
            self.assertIn(expected, extracted)
        self.assertNotIn("go", extracted)  # word-boundary guard prevents false match on 'go'


if __name__ == "__main__":
    unittest.main()

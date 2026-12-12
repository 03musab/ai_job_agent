"""
Phase 1 Playwright Mobile Viewport Verification Suite (360x800, 390x844, 430x932).

Boots the Flask app on an ephemeral localhost port backed by an isolated temp SQLite DB
and verifies real browser layout & interaction invariants across iPhone and Android sizes:
1. Zero horizontal overflow (scrollWidth <= innerWidth) across /dashboard, /outreach_studio,
   /learning_path, /profile at 360px, 390px, and 430px.
2. Tapping center Scan opens Scan Jobs Bottom Sheet; focusing #search_terms enforces
   computed fontSize >= 16px and hides #mobile-bottom-nav via html.mobile-keyboard-open.
3. Visiting /dashboard?open_scan=1 opens the Scan Sheet and strips ?open_scan=1 from the URL.
4. Navigating via spaNavigate while a sheet is open resets body scroll lock.
5. Toggling dark mode syncs <meta name="theme-color"> (#faf8f5 <-> #090a0f).
6. Zero bounding-box overlap between #mobile-bottom-nav and #snapDockRoot.
7. Global scanState store reflects cooldown/active status on non-dashboard routes (/profile).
"""

from __future__ import annotations

import os
import site
import socket
import sqlite3
import sys
import threading
import time

# Allow .venv (Python 3.12) to import Playwright from user site-packages when installed there
_user_site = site.getusersitepackages()
if _user_site and os.path.isdir(_user_site) and _user_site not in sys.path:
    sys.path.append(_user_site)

import pytest
from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server

playwright_sync = pytest.importorskip("playwright.sync_api")


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def live_mobile_server(tmp_path_factory):
    import app as app_module

    tmp_dir = tmp_path_factory.mktemp("pw_mobile")
    jobs_db = str(tmp_dir / "pw_jobs.db")
    outreach_db = str(tmp_dir / "pw_outreach.db")

    orig_job_db = app_module.JobDatabase
    orig_out_db = app_module.OutreachDatabase

    jdb = orig_job_db(db_path=jobs_db)
    orig_out_db(db_path=outreach_db)

    seeker_id = jdb.add_user(
        "pw_seeker",
        generate_password_hash("Password123!"),
        role="seeker",
        email="pw_seeker@example.com",
        is_pro=False,
    )
    conn = sqlite3.connect(jobs_db)
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "account_status" in cols:
            conn.execute("UPDATE users SET account_status = 'active' WHERE id = ?", (seeker_id,))
        if "onboarding_completed" in cols:
            conn.execute("UPDATE users SET onboarding_completed = 1 WHERE id = ?", (seeker_id,))
        conn.commit()
    finally:
        conn.close()

    # Seed one sample job so dashboard cards also render realistically
    job = app_module.Job(
        title="Senior Full-Stack AI Engineer",
        company="Stripe Press Labs",
        location="Remote / Bengaluru",
        salary="₹28L - ₹36L",
        link="https://example.com/jobs/101",
        description="Build modern AI products and mobile-first workflows.",
        keywords=["Python", "Flask", "Alpine.js"],
        skills=["Python", "Tailwind", "SQL"],
        experience="2-5 yrs",
        job_type="Full-time",
        posted_date="Today",
        source="JobSnap",
        relevance_score=93.0,
        deadline="",
    )
    jdb.add_job(job, user_id=seeker_id, sync_calendar=False)
    conn = sqlite3.connect(jobs_db)
    try:
        row = conn.execute("SELECT id FROM jobs WHERE user_id = ? LIMIT 1", (seeker_id,)).fetchone()
        job_id = row[0] if row else 1
    finally:
        conn.close()

    app_module.JobDatabase = lambda *a, **kw: orig_job_db(db_path=jobs_db)
    app_module.OutreachDatabase = lambda *a, **kw: orig_out_db(db_path=outreach_db)

    port = _find_free_port()
    server = make_server("127.0.0.1", port, app_module.app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    # Wait until server responds
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                break
        except OSError:
            time.sleep(0.1)

    try:
        yield {"base_url": base_url, "username": "pw_seeker", "password": "Password123!", "job_id": job_id}
    finally:
        server.shutdown()
        app_module.JobDatabase = orig_job_db
        app_module.OutreachDatabase = orig_out_db


@pytest.fixture(scope="module")
def pw_browser():
    with playwright_sync.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            yield browser
        finally:
            browser.close()


def _login_mobile_context(browser, base_url: str, username: str, password: str, width: int, height: int):
    context = browser.new_context(
        viewport={"width": width, "height": height},
        is_mobile=True,
        has_touch=True,
    )
    page = context.new_page()
    page.goto(f"{base_url}/login", wait_until="domcontentloaded")
    page.fill('input[name="username"]', username)
    page.fill('input[name="password"]', password)
    with page.expect_navigation(wait_until="domcontentloaded"):
        page.click('button[type="submit"]')
    page.wait_for_selector("#mobile-bottom-nav", timeout=8000)
    return context, page


@pytest.mark.parametrize("width,height", [(360, 800), (390, 844), (430, 932)])
def test_auth_signin_and_signup_mobile_ergonomics(live_mobile_server, pw_browser, width, height):
    base_url = live_mobile_server["base_url"]
    context = pw_browser.new_context(
        viewport={"width": width, "height": height},
        is_mobile=True,
        has_touch=True,
    )
    page = context.new_page()
    try:
        page.goto(f"{base_url}/login", wait_until="domcontentloaded")
        page.wait_for_timeout(250)

        # Sign In view: zero overflow, 16px inputs, >=44px primary buttons & eye toggle, light theme-color
        signin_metrics = page.evaluate(
            """() => {
                const userInput = document.querySelector('input[name="username"]');
                const passInput = document.getElementById('loginPassword');
                const eyeBtn = document.querySelector('#signInSection .pw-eye-btn');
                const loginBtn = document.getElementById('submitSignInBtn');
                const googleBtn = document.getElementById('googleLoginLink');
                const themeMeta = document.querySelector('meta[name="theme-color"]')?.getAttribute('content');
                return {
                    scrollWidth: document.documentElement.scrollWidth,
                    innerWidth: window.innerWidth,
                    userFont: userInput ? parseFloat(getComputedStyle(userInput).fontSize) : 0,
                    passFont: passInput ? parseFloat(getComputedStyle(passInput).fontSize) : 0,
                    eyeH: eyeBtn ? eyeBtn.getBoundingClientRect().height : 0,
                    loginH: loginBtn ? loginBtn.getBoundingClientRect().height : 0,
                    googleH: googleBtn ? googleBtn.getBoundingClientRect().height : 0,
                    themeMeta
                };
            }"""
        )
        assert signin_metrics["scrollWidth"] <= signin_metrics["innerWidth"], signin_metrics
        assert signin_metrics["userFont"] >= 16.0, signin_metrics
        assert signin_metrics["passFont"] >= 16.0, signin_metrics
        assert signin_metrics["eyeH"] >= 44.0, signin_metrics
        assert signin_metrics["loginH"] >= 44.0, signin_metrics
        assert signin_metrics["googleH"] >= 44.0, signin_metrics
        assert signin_metrics["themeMeta"] == "#ffffff", signin_metrics

        # Switch to Create Account (Sign Up) via mobile segmented tab
        page.click("#mobileBtnRegister")
        page.wait_for_timeout(250)
        signup_metrics = page.evaluate(
            """() => {
                const sec = document.getElementById('signUpSection');
                const emailInput = document.getElementById('registerEmail');
                const passInput = document.getElementById('registerPassword');
                const submitBtn = document.getElementById('submitSignUpBtn');
                return {
                    active: Boolean(sec && sec.classList.contains('auth-panel-active')),
                    scrollWidth: document.documentElement.scrollWidth,
                    innerWidth: window.innerWidth,
                    emailFont: emailInput ? parseFloat(getComputedStyle(emailInput).fontSize) : 0,
                    passFont: passInput ? parseFloat(getComputedStyle(passInput).fontSize) : 0,
                    submitH: submitBtn ? submitBtn.getBoundingClientRect().height : 0
                };
            }"""
        )
        assert signup_metrics["active"] is True, signup_metrics
        assert signup_metrics["scrollWidth"] <= signup_metrics["innerWidth"], signup_metrics
        assert signup_metrics["emailFont"] >= 16.0, signup_metrics
        assert signup_metrics["passFont"] >= 16.0, signup_metrics
        assert signup_metrics["submitH"] >= 44.0, signup_metrics
    finally:
        context.close()


@pytest.mark.parametrize("width,height", [(360, 800), (390, 844), (430, 932)])
def test_zero_horizontal_overflow_across_mobile_viewports(live_mobile_server, pw_browser, width, height):
    base_url = live_mobile_server["base_url"]
    context, page = _login_mobile_context(
        pw_browser, base_url, live_mobile_server["username"], live_mobile_server["password"], width, height
    )
    try:
        routes = ["/dashboard", f"/job/{live_mobile_server['job_id']}", "/outreach_studio", "/learning_path", "/profile"]
        for route in routes:
            page.goto(f"{base_url}{route}", wait_until="domcontentloaded")
            page.wait_for_timeout(350)
            metrics = page.evaluate(
                """() => ({
                    scrollWidth: document.documentElement.scrollWidth,
                    innerWidth: window.innerWidth
                })"""
            )
            assert metrics["scrollWidth"] <= metrics["innerWidth"], (
                f"Horizontal overflow on {route} at {width}x{height}: "
                f"scrollWidth={metrics['scrollWidth']} > innerWidth={metrics['innerWidth']}"
            )
    finally:
        context.close()


def test_mobile_scan_sheet_keyboard_spa_theme_and_snapy_clearance(live_mobile_server, pw_browser):
    base_url = live_mobile_server["base_url"]
    context, page = _login_mobile_context(
        pw_browser, base_url, live_mobile_server["username"], live_mobile_server["password"], 390, 844
    )
    try:
        page.goto(f"{base_url}/dashboard", wait_until="domcontentloaded")
        page.wait_for_selector("#mobile-top-scan-btn", timeout=8000)
        page.wait_for_timeout(300)

        # 0. Verify bottom nav has 4 flat tabs (no bottom-center scan button) and top scan pill is in top navbar
        nav_layout = page.evaluate(
            """() => {
                const topBtn = document.getElementById('mobile-top-scan-btn');
                const navItems = document.querySelectorAll('#mobile-bottom-nav .mobile-tab-item');
                const tr = topBtn ? topBtn.getBoundingClientRect() : null;
                return {
                    tabCount: navItems.length,
                    hasBottomScan: Boolean(document.getElementById('mobile-tab-scan-btn')),
                    topBtnTop: tr ? tr.top : 999,
                    topBtnRight: tr ? tr.right : 999,
                    innerWidth: window.innerWidth
                };
            }"""
        )
        assert nav_layout["tabCount"] == 4, nav_layout
        assert nav_layout["hasBottomScan"] is False, nav_layout
        assert nav_layout["topBtnTop"] < 56 and nav_layout["topBtnRight"] <= nav_layout["innerWidth"], nav_layout

        # 1. Verify zero bounding-box overlap between #mobile-bottom-nav and #snapDockRoot
        overlap = page.evaluate(
            """() => {
                const nav = document.getElementById('mobile-bottom-nav');
                const dock = document.getElementById('snapDockRoot');
                if (!nav) return { error: 'missing nav' };
                const nr = nav.getBoundingClientRect();
                if (!dock || getComputedStyle(dock).display === 'none') {
                    return { navTop: nr.top, dockBottom: null, overlaps: false };
                }
                const dr = dock.getBoundingClientRect();
                const overlaps = dr.bottom > nr.top + 1;
                return { navTop: nr.top, dockBottom: dr.bottom, overlaps };
            }"""
        )
        assert not overlap.get("error"), overlap
        assert overlap["overlaps"] is False, f"Snapy dock overlaps bottom nav: {overlap}"

        # 2. Tap Top Navbar Scan button -> opens Scan Jobs Bottom Sheet FULL-WIDTH ON-SCREEN & locks body scroll
        page.click("#mobile-top-scan-btn")
        page.wait_for_timeout(300)
        sheet_state = page.evaluate(
            """() => {
                const sheet = document.getElementById('seeker-scan-sheet');
                const rect = sheet ? sheet.getBoundingClientRect() : null;
                return {
                    visible: Boolean(sheet && getComputedStyle(sheet).display !== 'none'),
                    width: rect ? rect.width : 0,
                    height: rect ? rect.height : 0,
                    top: rect ? rect.top : -999,
                    bottom: rect ? rect.bottom : -999,
                    innerWidth: window.innerWidth,
                    innerHeight: window.innerHeight,
                    locked: document.documentElement.classList.contains('mobile-sheet-open')
                };
            }"""
        )
        assert sheet_state["visible"] is True, f"Scan sheet did not open: {sheet_state}"
        assert sheet_state["width"] >= sheet_state["innerWidth"] - 2, f"Scan sheet trapped at 0px/narrow width: {sheet_state}"
        assert sheet_state["top"] >= 20 and sheet_state["bottom"] <= sheet_state["innerHeight"] + 2, f"Scan sheet offscreen: {sheet_state}"
        assert sheet_state["height"] > 200, f"Scan sheet too short: {sheet_state}"
        assert sheet_state["locked"] is True, f"Scroll lock not applied: {sheet_state}"

        # 2b. Verify Scan submission actually triggers POST /start_scrape and reveals #hero-progress-container
        scrape_payloads = []
        def _intercept_scrape(route):
            scrape_payloads.append(route.request.post_data or "")
            route.fulfill(
                status=200,
                content_type="application/json",
                body='{"task_id": "test-task-123", "next_cooldown_seconds": 120}',
            )
        def _intercept_sse(route):
            route.fulfill(status=200, content_type="text/event-stream", body='data: {"percent": 25, "message": "Scraping live roles...", "state": "PROGRESS"}\n\n')

        page.route("**/start_scrape", _intercept_scrape)
        page.route("**/task_progress_stream/**", _intercept_sse)

        # 3. Focus #search_terms -> fontSize >= 16px & html.mobile-keyboard-open hides bottom nav
        page.fill("#search_terms", "Python")
        page.focus("#search_terms")
        page.wait_for_timeout(200)
        kb_state = page.evaluate(
            """() => {
                const input = document.getElementById('search_terms');
                const nav = document.getElementById('mobile-bottom-nav');
                const fontSize = input ? parseFloat(getComputedStyle(input).fontSize) : 0;
                const kbOpen = document.documentElement.classList.contains('mobile-keyboard-open');
                const navTransform = nav ? getComputedStyle(nav).transform : '';
                return { fontSize, kbOpen, navTransform };
            }"""
        )
        assert kb_state["fontSize"] >= 16.0, f"Input font size < 16px: {kb_state}"
        assert kb_state["kbOpen"] is True, f"Keyboard class not toggled on focus: {kb_state}"
        assert kb_state["navTransform"] != "none", f"Bottom nav was not translated offscreen: {kb_state}"

        # Submit scan from inside the sheet -> POST /start_scrape fires, sheet closes, #hero-progress-container shows
        page.click("#scrape-btn")
        page.wait_for_timeout(350)
        assert len(scrape_payloads) == 1 and "search_terms=Python" in scrape_payloads[0], f"Scan did not submit: {scrape_payloads}"
        assert page.locator("#hero-progress-container").is_visible(), "Hero progress container did not become visible after starting scan"
        page.unroute("**/start_scrape")
        page.unroute("**/task_progress_stream/**")

        # Re-open Scan sheet via top button to verify spaNavigate resets scroll lock
        page.click("#mobile-top-scan-btn")
        page.wait_for_timeout(200)

        # 4. Navigate via spaNavigate while Scan Sheet is open -> scroll lock MUST reset
        page.evaluate("window.spaNavigate('/profile', true)")
        page.wait_for_timeout(500)
        after_spa = page.evaluate(
            """() => ({
                pathname: window.location.pathname,
                sheetLocked: document.documentElement.classList.contains('mobile-sheet-open'),
                bodyOverflow: document.body.style.overflow
            })"""
        )
        assert after_spa["pathname"] == "/profile"
        assert after_spa["sheetLocked"] is False, f"Scroll lock leaked after spaNavigate: {after_spa}"
        assert after_spa["bodyOverflow"] == "", f"body.style.overflow leaked after spaNavigate: {after_spa}"

        # 5. Global scanState store reflects state in #mobile-top-scan-btn on /profile (non-dashboard page)
        page.evaluate(
            """() => {
                window.JobSnapScanStore.applyServerCooldown({ active: false, cooldown_remaining: 42, cooldown_seconds: 120, completed_count: 1 });
            }"""
        )
        page.wait_for_timeout(150)
        tab_cooldown_text = page.locator("#mobile-top-scan-btn").inner_text()
        assert "42s" in tab_cooldown_text or "41s" in tab_cooldown_text, f"Global scanState not reflected on /profile: {tab_cooldown_text}"

        # Reset cooldown so subsequent checks stay clean
        page.evaluate("window.JobSnapScanStore.applyServerCooldown({ active: false, cooldown_remaining: 0, cooldown_seconds: 0, completed_count: 1 })")

        # 6. Visiting /dashboard?open_scan=1 opens Scan Sheet ON-SCREEN AND strips ?open_scan=1
        page.goto(f"{base_url}/dashboard?open_scan=1", wait_until="domcontentloaded")
        page.wait_for_timeout(450)
        deep_link_state = page.evaluate(
            """() => {
                const sheet = document.getElementById('seeker-scan-sheet');
                const rect = sheet ? sheet.getBoundingClientRect() : null;
                return {
                    search: window.location.search,
                    visible: Boolean(sheet && getComputedStyle(sheet).display !== 'none' && rect && rect.width >= window.innerWidth - 2)
                };
            }"""
        )
        assert "open_scan" not in deep_link_state["search"], f"open_scan query param not stripped: {deep_link_state}"
        assert deep_link_state["visible"] is True, f"Scan sheet did not auto-open for ?open_scan=1: {deep_link_state}"

        # Close sheet before toggling theme
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)

        # 7. Toggling dark mode on mobile is instant (no view-transition text shrink) and syncs <meta name="theme-color">
        initial_theme = page.evaluate(
            """() => ({
                isDark: document.documentElement.classList.contains('dark'),
                themeColor: document.querySelector('meta[name="theme-color"]')?.getAttribute('content'),
                h1Size: parseFloat(getComputedStyle(document.querySelector('h1')).fontSize),
                bodySize: parseFloat(getComputedStyle(document.body).fontSize)
            })"""
        )
        assert initial_theme["themeColor"] == ("#090a0f" if initial_theme["isDark"] else "#faf8f5")

        page.click("#global-theme-toggle-btn")
        page.wait_for_timeout(80)
        toggled_theme = page.evaluate(
            """() => ({
                isDark: document.documentElement.classList.contains('dark'),
                transitioning: document.documentElement.classList.contains('theme-transitioning'),
                themeColor: document.querySelector('meta[name="theme-color"]')?.getAttribute('content'),
                h1Size: parseFloat(getComputedStyle(document.querySelector('h1')).fontSize),
                bodySize: parseFloat(getComputedStyle(document.body).fontSize)
            })"""
        )
        assert toggled_theme["isDark"] != initial_theme["isDark"]
        assert toggled_theme["transitioning"] is False, "Mobile theme toggle must skip view transition to prevent text shrink"
        assert toggled_theme["h1Size"] == initial_theme["h1Size"], f"H1 text size shifted on theme toggle: {initial_theme} -> {toggled_theme}"
        assert toggled_theme["bodySize"] == initial_theme["bodySize"], f"Body text size shifted on theme toggle: {initial_theme} -> {toggled_theme}"
        assert toggled_theme["themeColor"] == ("#090a0f" if toggled_theme["isDark"] else "#faf8f5")
    finally:
        context.close()


def test_phase2_filters_select_sheet_tooltips_and_job_details_sticky_bar(live_mobile_server, pw_browser):
    base_url = live_mobile_server["base_url"]
    job_id = live_mobile_server["job_id"]
    context, page = _login_mobile_context(
        pw_browser, base_url, live_mobile_server["username"], live_mobile_server["password"], 390, 844
    )
    try:
        page.goto(f"{base_url}/dashboard", wait_until="domcontentloaded")
        page.wait_for_selector("#seeker-filters-btn", timeout=8000)
        page.wait_for_timeout(300)

        # 1. Inline search clear button appears on typing and clears input
        page.fill("#search_query", "Python")
        page.wait_for_timeout(150)
        assert page.locator("#clear-search-query-btn").is_visible()
        page.click("#clear-search-query-btn")
        page.wait_for_timeout(120)
        assert page.input_value("#search_query") == ""

        # 2. Tap Filters -> opens #mobile-filters-sheet as bottom sheet
        page.click("#seeker-filters-btn")
        page.wait_for_timeout(250)
        filter_sheet = page.evaluate(
            """() => {
                const el = document.getElementById('mobile-filters-sheet');
                if (!el) return null;
                const r = el.getBoundingClientRect();
                return {
                    visible: getComputedStyle(el).display !== 'none',
                    bottomDelta: Math.abs(window.innerHeight - r.bottom),
                    locked: document.documentElement.classList.contains('mobile-sheet-open')
                };
            }"""
        )
        assert filter_sheet and filter_sheet["visible"] is True, filter_sheet
        assert filter_sheet["bottomDelta"] <= 4, filter_sheet
        assert filter_sheet["locked"] is True, filter_sheet

        # 3. Tap themed select trigger inside filter sheet -> opens native mobile bottom action sheet
        exp_trigger = page.locator("#experience_filter").locator("xpath=following-sibling::button[contains(@class,'jsnap-select-trigger')]")
        exp_trigger.click()
        page.wait_for_timeout(250)
        select_sheet = page.evaluate(
            """() => {
                const menu = document.querySelector('.jsnap-select-menu.is-mobile-sheet');
                if (!menu) return null;
                const opt = menu.querySelector('.jsnap-select-option');
                return {
                    present: true,
                    optionHeight: opt ? opt.getBoundingClientRect().height : 0,
                    title: menu.querySelector('.jsnap-select-sheet-title')?.textContent?.trim() || ''
                };
            }"""
        )
        assert select_sheet and select_sheet["present"] is True, select_sheet
        assert select_sheet["optionHeight"] >= 44.0, select_sheet

        # Pick an option from the action sheet -> updates native <select> and closes action sheet
        page.locator(".jsnap-select-menu.is-mobile-sheet .jsnap-select-option", has_text="Mid Level").click()
        page.wait_for_timeout(180)
        assert page.eval_on_selector("#experience_filter", "el => el.value") == "mid"
        assert page.locator(".jsnap-select-menu.is-mobile-sheet").count() == 0

        # Close filter sheet via Escape
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)

        # 4. Tap-to-toggle AI Match score tooltip on job card
        pill = page.locator(".match-score-pill").first
        pill.click()
        page.wait_for_timeout(200)
        tip_opacity = page.locator(".match-score-tooltip").first.evaluate("el => parseFloat(getComputedStyle(el).opacity)")
        assert tip_opacity >= 0.95, f"Match tooltip did not open on tap: opacity={tip_opacity}"

        # 5. Job Details sticky Apply + Save bar docked cleanly above Bottom Tab Bar
        page.goto(f"{base_url}/job/{job_id}", wait_until="domcontentloaded")
        page.wait_for_selector("#mobile-sticky-apply-bar", timeout=8000)
        page.wait_for_timeout(300)

        sticky_metrics = page.evaluate(
            """() => {
                const bar = document.getElementById('mobile-sticky-apply-bar');
                const nav = document.getElementById('mobile-bottom-nav');
                const applyBtn = document.getElementById('mobile-sticky-apply-btn');
                const br = bar.getBoundingClientRect();
                const nr = nav.getBoundingClientRect();
                return {
                    visible: getComputedStyle(bar).display !== 'none' && br.height > 44,
                    clearsNav: br.bottom <= nr.top + 2,
                    applyH: applyBtn ? applyBtn.getBoundingClientRect().height : 0
                };
            }"""
        )
        assert sticky_metrics["visible"] is True, sticky_metrics
        assert sticky_metrics["clearsNav"] is True, sticky_metrics
        assert sticky_metrics["applyH"] >= 44.0, sticky_metrics

        # Tapping sticky Save syncs both sticky Save and header Save labels
        page.click("#mobile-sticky-save-btn")
        page.wait_for_timeout(120)
        assert page.locator("#mobile-save-label").inner_text().strip() == "Saved"
        assert page.locator("#save-label").inner_text().strip() == "Saved"

        # 6. Outreach Studio mobile action buttons meet >= 44px touch target height
        page.goto(f"{base_url}/outreach_studio", wait_until="domcontentloaded")
        page.wait_for_selector("#outreach-action-bar", timeout=8000)
        page.wait_for_timeout(250)
        min_btn_h = page.evaluate(
            """() => {
                const items = Array.from(document.querySelectorAll('#outreach-action-bar button, #outreach-action-bar a'));
                return Math.min(...items.map(el => el.getBoundingClientRect().height));
            }"""
        )
        assert min_btn_h >= 44.0, f"Outreach action bar button below 44px: {min_btn_h}"
    finally:
        context.close()

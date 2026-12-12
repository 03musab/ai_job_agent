r"""
AI JobSnap — Standalone Growth & Lead Magnet Micro-App (completely separate from main app.py).

Features:
  - GET  /                    -> Free 10-Second ATS Resume Check page (opt-in lead capture)
  - POST /api/resume-check    -> Scores PDF/DOCX/text resume, saves lead (Postgres DATABASE_URL or SQLite leads.db),
                                 and automatically triggers:
                                   1. Branded ATS Report email to the user via Resend (if RESEND_API_KEY is set)
                                   2. Instant Founder Lead Alert email via Resend (if LEAD_NOTIFY_EMAIL is set)
                                   3. Optional Webhook POST (if LEAD_WEBHOOK_URL is set, e.g. n8n / Slack / Sheets)
  - GET  /api/leads           -> Protected by GROWTH_ADMIN_KEY header/query; returns JSON or ?format=csv export
  - GET  /social/<filename>   -> Serves local AI JobSnap Instagram post graphics

Run locally:
  .venv\Scripts\python.exe marketing\growth_site\server.py
"""

import csv
import datetime
import hmac
import html
import io
import json
import os
import re
import sqlite3
import threading
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from flask import Flask, Response, jsonify, request, send_from_directory

BASE_DIR = Path(__file__).resolve().parent
LEADS_DB = BASE_DIR / "leads.db"
INDEXNOW_KEY = (os.environ.get("INDEXNOW_KEY") or "7f9c4e2a8b1d6f305a9e2c4b8d1f7a3e").strip()

growth_app = Flask(__name__)


def _pg_url() -> str:
    """Return normalized Postgres URL if DATABASE_URL is configured (and not in pytest SQLite override)."""
    if growth_app.testing:
        return ""
    raw = (os.environ.get("DATABASE_URL") or "").strip()
    if raw.startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://"):]
    return raw if raw.startswith("postgresql://") else ""


def _pg_connect():
    import psycopg2
    return psycopg2.connect(_pg_url(), sslmode="require")


def init_leads_db() -> None:
    if _pg_url():
        conn = _pg_connect()
        try:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS marketing_leads (
                            id SERIAL PRIMARY KEY,
                            email TEXT UNIQUE NOT NULL,
                            full_name TEXT DEFAULT '',
                            target_role TEXT DEFAULT '',
                            ats_score INTEGER DEFAULT 0,
                            source TEXT DEFAULT 'free_resume_check',
                            created_at TEXT NOT NULL
                        )
                        """
                    )
        finally:
            conn.close()
        return

    conn = sqlite3.connect(str(LEADS_DB))
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS marketing_leads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                full_name TEXT DEFAULT '',
                target_role TEXT DEFAULT '',
                ats_score INTEGER DEFAULT 0,
                source TEXT DEFAULT 'free_resume_check',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def save_lead(email: str, full_name: str, target_role: str, ats_score: int, source: str = "free_resume_check") -> str:
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    clean_source = (source or "free_resume_check").strip()[:80]

    if _pg_url():
        conn = _pg_connect()
        try:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO marketing_leads (email, full_name, target_role, ats_score, source, created_at)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (email) DO UPDATE SET
                            full_name = CASE WHEN EXCLUDED.full_name != '' THEN EXCLUDED.full_name ELSE marketing_leads.full_name END,
                            target_role = CASE WHEN EXCLUDED.target_role != '' THEN EXCLUDED.target_role ELSE marketing_leads.target_role END,
                            ats_score = EXCLUDED.ats_score,
                            created_at = EXCLUDED.created_at
                        """,
                        (email, full_name[:120], target_role[:120], int(ats_score), clean_source, now_iso),
                    )
        finally:
            conn.close()
        return now_iso

    conn = sqlite3.connect(str(LEADS_DB))
    try:
        conn.execute(
            """
            INSERT INTO marketing_leads (email, full_name, target_role, ats_score, source, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(email) DO UPDATE SET
                full_name = CASE WHEN excluded.full_name != '' THEN excluded.full_name ELSE marketing_leads.full_name END,
                target_role = CASE WHEN excluded.target_role != '' THEN excluded.target_role ELSE marketing_leads.target_role END,
                ats_score = excluded.ats_score,
                created_at = excluded.created_at
            """,
            (email, full_name[:120], target_role[:120], int(ats_score), clean_source, now_iso),
        )
        conn.commit()
    finally:
        conn.close()
    return now_iso


def fetch_all_leads() -> List[Dict[str, Any]]:
    if _pg_url():
        conn = _pg_connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, email, full_name, target_role, ats_score, source, created_at FROM marketing_leads ORDER BY id DESC"
                )
                cols = [d[0] for d in cur.description]
                return [dict(zip(cols, r)) for r in cur.fetchall()]
        finally:
            conn.close()

    conn = sqlite3.connect(str(LEADS_DB))
    try:
        cur = conn.execute(
            "SELECT id, email, full_name, target_role, ats_score, source, created_at FROM marketing_leads ORDER BY id DESC"
        )
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()


def _send_resend_email(to_email: str, subject: str, html_body: str, text_body: str) -> bool:
    api_key = (os.environ.get("RESEND_API_KEY") or "").strip()
    if not api_key or not to_email:
        return False
    mail_from = (os.environ.get("MAIL_FROM") or "AI JobSnap <noreply@jobsnap.me>").strip()
    payload = json.dumps({
        "from": mail_from,
        "to": [to_email],
        "subject": subject,
        "html": html_body,
        "text": text_body,
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "AIJobSnap-Growth/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def _post_lead_webhook(payload: Dict[str, Any]) -> bool:
    webhook_url = (os.environ.get("LEAD_WEBHOOK_URL") or "").strip()
    if not webhook_url:
        return False
    req = urllib.request.Request(
        webhook_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "AIJobSnap-Growth/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def _push_lead_to_admin_panel(
    email: str,
    full_name: str,
    target_role: str,
    ats_score: int,
    created_at: str,
    source: str = "ats.jobsnap.me",
) -> bool:
    """Push newly submitted ats.jobsnap.me lead directly to the main AI JobSnap Admin Panel."""
    sync_key = (os.environ.get("GROWTH_ADMIN_KEY") or os.environ.get("ATS_SYNC_SECRET") or "").strip()
    sync_url = (os.environ.get("MAIN_APP_ATS_SYNC_URL") or "https://jobsnap.me/api/internal/ats-leads").strip()
    if not sync_key or not sync_url:
        return False
    body = json.dumps({
        "email": email,
        "full_name": full_name,
        "target_role": target_role,
        "ats_score": int(ats_score),
        "source": source,
        "created_at": created_at,
    }).encode("utf-8")
    req = urllib.request.Request(
        sync_url,
        data=body,
        headers={
            "X-Admin-Key": sync_key,
            "Content-Type": "application/json",
            "User-Agent": "AIJobSnap-Growth/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def _dispatch_lead_automations(email: str, full_name: str, target_role: str, report: Dict[str, Any], created_at: str) -> None:
    """Run non-blocking Admin Panel sync + Resend emails + optional webhook after a resume check."""
    score = int(report.get("score", 0))
    _push_lead_to_admin_panel(email, full_name, target_role, score, created_at)
    missing = report.get("missing_skills") or []
    matched = report.get("matched_skills") or []
    fixes = report.get("fixes") or []

    safe_role = html.escape(target_role)
    missing_str = ", ".join(missing) if missing else "None — strong keyword coverage!"
    fixes_html = "".join(f"<li style='margin-bottom:8px;'>{html.escape(f)}</li>" for f in fixes)
    fixes_text = "\n".join(f"- {f}" for f in fixes)

    # 1. Branded ATS Report email to the user
    user_subject = f"Your ATS Score: {score}/100 for {target_role} — AI JobSnap"
    user_html = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; max-width: 600px; margin: 0 auto; background: #f3f0e8; padding: 28px; color: #111111;">
      <div style="background: #ffffff; border: 1px solid #111111; padding: 28px;">
        <p style="font-family: monospace; font-size: 12px; color: #0b4635; margin: 0 0 10px 0; font-weight: 700;">AI JOBSNAP · ATS RESUME REPORT</p>
        <h1 style="font-family: Georgia, serif; font-size: 28px; margin: 0 0 16px 0; line-height: 1.2;">Your ATS Score: {score} / 100</h1>
        <p style="font-size: 15px; color: #4a4843; margin: 0 0 20px 0;">Target Role: <strong>{safe_role}</strong> · {len(matched)} matched skills · {len(missing)} missing keywords</p>

        <div style="background: #f9e8e8; border-left: 4px solid #9f1d1d; padding: 14px 16px; margin-bottom: 18px;">
          <strong style="font-family: monospace; font-size: 12px; color: #9f1d1d; display: block; margin-bottom: 6px;">MISSING KEYWORDS TO ADD</strong>
          <span style="font-size: 14px; color: #111111;">{html.escape(missing_str)}</span>
        </div>

        <strong style="font-family: monospace; font-size: 12px; display: block; margin-bottom: 8px;">TOP FIXES TO BOOST YOUR SCORE</strong>
        <ol style="padding-left: 20px; margin: 0 0 24px 0; font-size: 14px; line-height: 1.6; color: #111111;">
          {fixes_html}
        </ol>

        <a href="https://jobsnap.me" style="display: inline-block; background: #0b4635; color: #ffffff; text-decoration: none; font-family: monospace; font-size: 13px; font-weight: 700; padding: 14px 22px; letter-spacing: 0.05em;">
          APPLY TO MATCHED FRESHER JOBS ON AI JOBSNAP →
        </a>
        <p style="font-size: 12px; color: #706c64; margin: 22px 0 0 0;">You'll also receive our weekly roundup of verified 2025 &amp; 2026 fresher roles. Reply STOP anytime.</p>
      </div>
    </div>
    """
    user_text = (
        f"AI JobSnap ATS Report\n"
        f"Score: {score}/100 for {target_role}\n\n"
        f"Missing Keywords: {missing_str}\n\n"
        f"Top Fixes:\n{fixes_text}\n\n"
        f"Apply to matched fresher roles: https://jobsnap.me\n"
    )
    _send_resend_email(email, user_subject, user_html, user_text)

    # 2. Instant Founder Lead Alert email (permanent backup even if dyno restarts)
    notify_email = (os.environ.get("LEAD_NOTIFY_EMAIL") or "").strip()
    if notify_email:
        alert_subject = f"[New ATS Lead] {email} · {score}/100 ({target_role})"
        alert_text = (
            f"New lead captured on ats.jobsnap.me!\n\n"
            f"Email: {email}\n"
            f"Target Role: {target_role}\n"
            f"ATS Score: {score}/100\n"
            f"Missing Skills: {missing_str}\n"
            f"Timestamp (UTC): {datetime.datetime.now(datetime.timezone.utc).isoformat()}\n"
        )
        alert_html = f"<pre style='font-family: monospace; font-size: 13px;'>{html.escape(alert_text)}</pre>"
        _send_resend_email(notify_email, alert_subject, alert_html, alert_text)

    # 3. Optional Webhook forward (n8n / Slack / Google Sheets)
    _post_lead_webhook({
        "event": "ats_lead_captured",
        "email": email,
        "target_role": target_role,
        "ats_score": score,
        "matched_skills": matched,
        "missing_skills": missing,
        "captured_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    })


def _ai_score_resume(resume_text: str, target_role: str) -> Optional[Dict[str, Any]]:
    """Use the fastest, cheapest LLM (Gemini 2.5 Flash-Lite, or Groq Llama-3.1-8B if set) to score ANY target role."""
    if growth_app.testing:
        return None

    snippet = (resume_text or "").strip()[:4500]
    role = (target_role or "Software Engineer").strip()[:120]
    prompt = (
        f"You are a strict ATS resume evaluator for 2025/2026 graduates.\n"
        f"Target Role: {role}\n\n"
        f"Evaluate the resume below specifically for the target role '{role}'.\n"
        f"Return ONLY valid JSON with exact keys:\n"
        f'{{"score": <int 20-96>, "matched_skills": [<up to 10 concrete skills/tools present in resume relevant to {role}>], '
        f'"missing_skills": [<up to 6 high-impact keywords/tools missing for {role}>], '
        f'"fixes": [<3 concise, specific, actionable fixes under 140 chars each>]}}\n\n'
        f"Resume:\n{snippet}"
    )

    def _parse_json_report(raw_text: str) -> Optional[Dict[str, Any]]:
        txt = (raw_text or "").strip()
        if txt.startswith("```"):
            txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.IGNORECASE).strip()
        data = json.loads(txt)
        score = max(18, min(98, int(round(float(data.get("score", 60))))))
        matched = [str(s).strip() for s in (data.get("matched_skills") or []) if str(s).strip()][:10]
        missing = [str(s).strip() for s in (data.get("missing_skills") or []) if str(s).strip()][:6]
        fixes = [str(f).strip() for f in (data.get("fixes") or []) if str(f).strip()][:4]
        if not fixes:
            return None
        return {
            "score": score,
            "word_count": len(re.findall(r"\b\w+\b", resume_text or "")),
            "matched_skills": matched,
            "missing_skills": missing,
            "fixes": fixes,
            "ai_powered": True,
        }

    # 1. Optional Groq Llama-3.1-8B-Instant (ultra-fast ~200ms)
    groq_key = (os.environ.get("GROQ_API_KEY") or "").strip()
    if groq_key:
        try:
            body = json.dumps({
                "model": os.environ.get("GROWTH_GROQ_MODEL", "llama-3.1-8b-instant"),
                "temperature": 0.1,
                "max_tokens": 420,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "user", "content": prompt}],
            }).encode("utf-8")
            req = urllib.request.Request(
                "https://api.groq.com/openai/v1/chat/completions",
                data=body,
                headers={"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=6) as resp:
                parsed = json.loads(resp.read().decode("utf-8"))
                content = parsed["choices"][0]["message"]["content"]
                out = _parse_json_report(content)
                if out:
                    return out
        except Exception:
            pass

    # 2. Gemini Flash-Lite (fastest, cheapest Google model; auto-fallback to 3.1-flash-lite / flash-latest)
    gemini_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if gemini_key:
        preferred = (os.environ.get("GROWTH_GEMINI_MODEL") or "gemini-flash-lite-latest").strip()
        for model in (preferred, "gemini-3.1-flash-lite", "gemini-flash-latest"):
            try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gemini_key}"
                body = json.dumps({
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "temperature": 0.1,
                        "maxOutputTokens": 450,
                        "responseMimeType": "application/json",
                    },
                }).encode("utf-8")
                req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=7) as resp:
                    parsed = json.loads(resp.read().decode("utf-8"))
                    content = parsed["candidates"][0]["content"]["parts"][0]["text"]
                    out = _parse_json_report(content)
                    if out:
                        return out
            except Exception:
                continue

    return None


def score_resume_ats(resume_text: str, target_role: str) -> Dict[str, Any]:
    ai_result = _ai_score_resume(resume_text, target_role)
    if ai_result:
        return ai_result

    text = (resume_text or "").strip()
    low = text.lower()
    role_low = (target_role or "").strip().lower()

    presets = {
        "react": ["react", "javascript", "typescript", "html", "css", "tailwind", "next.js", "redux", "rest api", "git"],
        "frontend": ["react", "javascript", "typescript", "html", "css", "tailwind", "responsive", "rest api", "git", "figma"],
        "backend": ["python", "node.js", "sql", "postgresql", "rest api", "docker", "git", "aws", "redis", "testing"],
        "full stack": ["react", "node.js", "javascript", "typescript", "sql", "mongodb", "rest api", "git", "docker", "html"],
        "python": ["python", "django", "flask", "fastapi", "sql", "postgresql", "git", "docker", "rest api", "linux"],
        "data": ["python", "sql", "excel", "power bi", "tableau", "pandas", "numpy", "statistics", "etl", "machine learning"],
        "ai": ["python", "pytorch", "tensorflow", "machine learning", "nlp", "llm", "rag", "sql", "git", "docker"],
        "finance": ["excel", "financial modeling", "accounting", "valuation", "tally", "sql", "power bi", "analysis", "gaap", "reporting"],
        "marketing": ["seo", "google analytics", "content", "social media", "meta ads", "copywriting", "crm", "email marketing", "canva", "campaigns"],
    }
    expected = ["communication", "problem solving", "git", "python", "sql", "excel", "project", "teamwork"]
    for key, skills in presets.items():
        if key in role_low:
            expected = skills
            break

    matched = [s for s in expected if s in low]
    missing = [s for s in expected if s not in low]

    has_email = bool(re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", text))
    has_phone = bool(re.search(r"(?:\+?\d[\d\s\-()]{8,14}\d)", text))
    has_links = bool(re.search(r"(linkedin\.com|github\.com|portfolio|https?://)", low))
    has_edu = any(k in low for k in ("b.tech", "b.e", "b.sc", "bca", "mca", "mba", "bachelor", "master", "university", "college", "cgpa", "gpa", "graduat"))
    has_proj = any(k in low for k in ("project", "internship", "experience", "built", "developed", "implemented"))
    has_metrics = bool(re.search(r"(\d+\s*%|\d+\+|\$\d+|₹\d+|\d+x\b|\d+\s*(?:users|clients|ms|hrs|hours|projects))", low))
    word_count = len(re.findall(r"\b\w+\b", text))

    kw_score = int(round((len(matched) / max(len(expected), 1)) * 45))
    struct_score = (10 if has_email else 0) + (8 if has_phone else 0) + (7 if has_links else 0) + (10 if has_edu else 0) + (10 if has_proj else 0)
    impact_score = (10 if has_metrics else 0) + (5 if 180 <= word_count <= 900 else 2 if word_count >= 80 else 0)
    total = max(18, min(98, kw_score + struct_score + impact_score))

    fixes = []
    if missing:
        fixes.append(f"Add missing role keywords: {', '.join(s.title() for s in missing[:5])}.")
    if not has_metrics:
        fixes.append("Quantify 2–3 bullets with real numbers (e.g. 'Cut load time by 35%' or 'Built app used by 200+ students').")
    if not has_links:
        fixes.append("Add clickable GitHub, LinkedIn, or portfolio links in your header.")
    if not has_edu:
        fixes.append("Include your degree, graduation year, and college clearly for fresher ATS filters.")
    if not fixes:
        fixes.append("Strong baseline! Tailor your top 3 skills to each job posting to push past 90% ATS match.")

    return {
        "score": total,
        "word_count": word_count,
        "matched_skills": [s.title() for s in matched],
        "missing_skills": [s.title() for s in missing[:6]],
        "fixes": fixes[:4],
    }


@growth_app.after_request
def _add_seo_headers(resp: Response) -> Response:
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.path.startswith(("/social/", "/logo.png", "/favicon.ico")):
        resp.headers["Cache-Control"] = "public, max-age=86400"
    return resp


@growth_app.route("/favicon.ico", methods=["GET"])
def favicon():
    assets_dir = BASE_DIR.parents[1] / "static" / "assets"
    if (assets_dir / "favicon.ico").is_file():
        return send_from_directory(str(assets_dir), "favicon.ico", mimetype="image/vnd.microsoft.icon")
    return "", 404


@growth_app.route(f"/{INDEXNOW_KEY}.txt", methods=["GET"])
def indexnow_key_file():
    return Response(INDEXNOW_KEY, mimetype="text/plain")


@growth_app.route("/robots.txt", methods=["GET"])
def robots_txt():
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /api/\n"
        "Sitemap: https://ats.jobsnap.me/sitemap.xml\n"
    )
    return Response(body, mimetype="text/plain")


@growth_app.route("/sitemap.xml", methods=["GET"])
def sitemap_xml():
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>https://ats.jobsnap.me/</loc>
    <lastmod>{today}</lastmod>
    <changefreq>weekly</changefreq>
    <priority>1.0</priority>
  </url>
</urlset>
"""
    return Response(xml, mimetype="application/xml")


@growth_app.route("/", methods=["GET"])
def home():
    return send_from_directory(str(BASE_DIR), "index.html")


@growth_app.route("/logo.png", methods=["GET"])
def logo():
    assets_dir = BASE_DIR.parents[1] / "static" / "assets"
    if (assets_dir / "jobsnap-logo-120.png").is_file():
        return send_from_directory(str(assets_dir), "jobsnap-logo-120.png")
    return "", 404


@growth_app.route("/social/<path:filename>", methods=["GET"])
def social_asset(filename: str):
    posts_dir = BASE_DIR.parent / "instagram" / "posts"
    if posts_dir.is_dir() and filename.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
        return send_from_directory(str(posts_dir), filename)
    return "", 404


@growth_app.route("/api/resume-check", methods=["POST"])
def api_resume_check():
    email = (request.form.get("email") or (request.get_json(silent=True) or {}).get("email") or "").strip().lower()
    full_name = (request.form.get("full_name") or (request.get_json(silent=True) or {}).get("full_name") or "").strip()
    target_role = (request.form.get("target_role") or (request.get_json(silent=True) or {}).get("target_role") or "Software Engineer").strip()
    resume_text = (request.form.get("resume_text") or (request.get_json(silent=True) or {}).get("resume_text") or "").strip()

    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        return jsonify({"success": False, "error": "Please enter a valid email address."}), 400

    uploaded = request.files.get("resume_file") or request.files.get("file")
    if uploaded and uploaded.filename:
        fname = uploaded.filename.lower()
        raw = uploaded.read(4 * 1024 * 1024)
        try:
            if fname.endswith(".pdf"):
                import fitz
                with fitz.open(stream=raw, filetype="pdf") as doc:
                    resume_text = "\n".join(p.get_text() for p in doc).strip()
            elif fname.endswith(".docx"):
                import docx
                d = docx.Document(io.BytesIO(raw))
                resume_text = "\n".join(p.text for p in d.paragraphs).strip()
            elif fname.endswith(".txt"):
                resume_text = raw.decode("utf-8", errors="ignore").strip()
        except Exception:
            return jsonify({"success": False, "error": "Could not read file. Upload a PDF/DOCX or paste text."}), 400

    if len(resume_text) < 40:
        return jsonify({"success": False, "error": "Please paste your resume text or upload a PDF/DOCX."}), 400

    report = score_resume_ats(resume_text, target_role)
    created_at = save_lead(email, full_name, target_role, report["score"])

    # Fire automatic Admin Panel sync + Resend user report + founder alert + optional webhook in background
    if not growth_app.testing:
        threading.Thread(
            target=_dispatch_lead_automations,
            args=(email, full_name, target_role, report, created_at),
            daemon=True,
        ).start()

    return jsonify({"success": True, "target_role": target_role, "report": report})


@growth_app.route("/api/leads", methods=["GET"])
def api_leads():
    expected = (os.environ.get("GROWTH_ADMIN_KEY") or "").strip()
    provided = (request.headers.get("X-Admin-Key") or request.args.get("key") or "").strip()
    if not expected or not provided or not hmac.compare_digest(expected, provided):
        return jsonify({"error": "Unauthorized"}), 401

    rows = fetch_all_leads()

    if request.args.get("format") == "csv":
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=["id", "email", "full_name", "target_role", "ats_score", "source", "created_at"])
        writer.writeheader()
        writer.writerows(rows)
        return Response(buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=jobsnap_leads.csv"})

    return jsonify({"success": True, "count": len(rows), "leads": rows})


init_leads_db()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5050"))
    growth_app.run(host="0.0.0.0", port=port, debug=False)

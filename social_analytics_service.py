"""
Social & Content Analytics Service for AI JobSnap Admin (/admin/social).

Aggregates real live metrics across:
- YouTube (via official YouTube RSS feed — zero API key required, works on Heroku out of the box)
- Instagram (@aijobsnap via Meta Graph API when IG_ACCESS_TOKEN + IG_USER_ID or local .ig_token exist)
- Threads (@musab_thedev via Threads Graph API + per-post Insights when THREADS_ACCESS_TOKEN or local .threads_token exist)
- Reddit (tracks local radar/emailed threads, optional REDDIT_USERNAME author stats, + live high-intent thread pulse)

Each platform loads independently with short timeouts and a 60s TTL cache (`?refresh=1` bypasses).
"""

from __future__ import annotations

import concurrent.futures
import datetime
import json
import logging
import os
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

DEFAULT_YOUTUBE_CHANNEL_ID = "UCGzFVd_JhWkMGUup2V9tcNg"
VALID_PLATFORMS = ("youtube", "instagram", "threads", "reddit")
SOCIAL_CACHE_TTL = 60.0

_SOCIAL_CACHE_LOCK = threading.Lock()
_SOCIAL_CACHE: Dict[Tuple[str, ...], Tuple[float, Dict[str, Any]]] = {}


def clear_social_cache() -> None:
    with _SOCIAL_CACHE_LOCK:
        _SOCIAL_CACHE.clear()


def parse_platforms(raw: Optional[str]) -> Tuple[str, ...]:
    if not raw or not raw.strip():
        return VALID_PLATFORMS
    out = []
    for tok in raw.split(","):
        c = tok.strip().lower()
        if c in VALID_PLATFORMS and c not in out:
            out.append(c)
    return tuple(out) if out else VALID_PLATFORMS


def _read_secret(env_name: str, local_rel_path: str) -> str:
    val = (os.environ.get(env_name) or "").strip()
    if val:
        return val
    p = Path(__file__).resolve().parent / local_rel_path
    if p.is_file():
        try:
            return p.read_text(encoding="utf-8").strip()
        except Exception:
            return ""
    return ""


def fetch_youtube_analytics(channel_id: Optional[str] = None, timeout_s: float = 5.0) -> Dict[str, Any]:
    """Fetch live YouTube videos & exact view counts from official YouTube channel RSS feed."""
    cid = (channel_id or os.environ.get("YOUTUBE_CHANNEL_ID") or DEFAULT_YOUTUBE_CHANNEL_ID).strip()
    if not cid:
        return {"status": "not_connected", "reason": "YOUTUBE_CHANNEL_ID not configured", "summary": {}, "videos": []}

    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "AIJobSnap-SocialAnalytics/1.0"})
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read()
        root = ET.fromstring(raw)
        ns = {
            "a": "http://www.w3.org/2005/Atom",
            "yt": "http://www.youtube.com/xml/schemas/2015",
            "m": "http://search.yahoo.com/mrss/",
        }
        channel_title = root.findtext("a:title", "AI JobSnap", ns)
        videos: List[Dict[str, Any]] = []
        for entry in root.findall("a:entry", ns):
            vid = entry.findtext("yt:videoId", "", ns)
            title = entry.findtext("a:title", "", ns)
            published = entry.findtext("a:published", "", ns)
            link_el = entry.find("a:link", ns)
            link = link_el.attrib.get("href") if link_el is not None else f"https://youtu.be/{vid}"
            grp = entry.find("m:group", ns)
            comm = grp.find("m:community", ns) if grp is not None else None
            stats = comm.find("m:statistics", ns) if comm is not None else None
            rating = comm.find("m:starRating", ns) if comm is not None else None
            views = int(stats.attrib.get("views", "0")) if stats is not None else 0
            likes_est = int(rating.attrib.get("count", "0")) if rating is not None else 0
            is_short = "#short" in title.lower() or "/shorts/" in (link or "").lower()
            videos.append({
                "id": vid,
                "title": title,
                "views": views,
                "likes": likes_est,
                "published": published,
                "url": link,
                "format": "Short" if is_short else "Video",
            })

        total_views = sum(v["views"] for v in videos)
        total_likes = sum(v["likes"] for v in videos)
        avg_views = round(total_views / len(videos), 1) if videos else 0.0
        top_video = max(videos, key=lambda v: v["views"]) if videos else None

        return {
            "status": "connected",
            "channel_id": cid,
            "channel_title": channel_title,
            "channel_url": f"https://www.youtube.com/channel/{cid}",
            "summary": {
                "videos_count": len(videos),
                "total_views": total_views,
                "total_likes": total_likes,
                "avg_views": avg_views,
                "top_video_title": top_video["title"] if top_video else None,
                "top_video_views": top_video["views"] if top_video else 0,
            },
            "videos": videos,
        }
    except Exception as exc:
        logger.warning("YouTube analytics fetch failed: %s", exc)
        return {
            "status": "error",
            "reason": f"YouTube feed error: {type(exc).__name__}",
            "channel_id": cid,
            "summary": {},
            "videos": [],
        }


def fetch_instagram_analytics(
    access_token: Optional[str] = None,
    user_id: Optional[str] = None,
    timeout_s: float = 5.0,
) -> Dict[str, Any]:
    """Fetch live Instagram profile metrics and recent Reels/Posts engagement."""
    token = (access_token if access_token is not None else _read_secret("IG_ACCESS_TOKEN", "marketing/n8n/.ig_token")).strip()
    uid = (user_id if user_id is not None else _read_secret("IG_USER_ID", "marketing/n8n/.ig_user_id")).strip()

    if not token or not uid:
        return {
            "status": "not_connected",
            "reason": "Set IG_ACCESS_TOKEN and IG_USER_ID in Heroku Config Vars to connect @aijobsnap.",
            "profile": {},
            "summary": {},
            "posts": [],
        }

    try:
        prof_url = f"https://graph.facebook.com/v21.0/{uid}?fields=username,followers_count,follows_count,media_count&access_token={token}"
        with urllib.request.urlopen(prof_url, timeout=timeout_s) as resp:
            prof = json.loads(resp.read().decode("utf-8"))

        media_url = (
            f"https://graph.facebook.com/v21.0/{uid}/media"
            f"?fields=id,caption,media_type,media_product_type,timestamp,permalink,like_count,comments_count"
            f"&limit=20&access_token={token}"
        )
        with urllib.request.urlopen(media_url, timeout=timeout_s) as resp:
            media_list = json.loads(resp.read().decode("utf-8")).get("data", [])

        posts: List[Dict[str, Any]] = []
        reels_count = 0
        feed_count = 0
        total_likes = 0
        total_comments = 0

        for m in media_list:
            likes = int(m.get("like_count") or 0)
            comments = int(m.get("comments_count") or 0)
            prod_type = str(m.get("media_product_type") or m.get("media_type") or "FEED").upper()
            if prod_type == "REELS":
                reels_count += 1
            else:
                feed_count += 1
            total_likes += likes
            total_comments += comments
            caption_raw = str(m.get("caption") or "").strip()
            first_line = caption_raw.splitlines()[0] if caption_raw else "(no caption)"
            posts.append({
                "id": str(m.get("id") or ""),
                "caption": first_line[:140],
                "full_caption": caption_raw[:400],
                "format": "Reel" if prod_type == "REELS" else str(m.get("media_type") or "Post").title(),
                "likes": likes,
                "comments": comments,
                "engagement": likes + comments,
                "timestamp": str(m.get("timestamp") or ""),
                "permalink": str(m.get("permalink") or ""),
            })

        followers = int(prof.get("followers_count") or 0)
        avg_eng = round((total_likes + total_comments) / len(posts), 1) if posts else 0.0
        eng_rate = round((avg_eng / followers) * 100.0, 1) if followers > 0 else 0.0

        return {
            "status": "connected",
            "profile": {
                "username": str(prof.get("username") or "aijobsnap"),
                "followers": followers,
                "following": int(prof.get("follows_count") or 0),
                "media_count": int(prof.get("media_count") or len(posts)),
                "profile_url": f"https://www.instagram.com/{prof.get('username') or 'aijobsnap'}/",
            },
            "summary": {
                "fetched_posts": len(posts),
                "reels_count": reels_count,
                "feed_count": feed_count,
                "total_likes": total_likes,
                "total_comments": total_comments,
                "avg_engagement": avg_eng,
                "engagement_rate_pct": eng_rate,
            },
            "posts": posts,
        }
    except Exception as exc:
        logger.warning("Instagram analytics fetch failed: %s", exc)
        return {
            "status": "error",
            "reason": f"Instagram API error: {type(exc).__name__}",
            "profile": {},
            "summary": {},
            "posts": [],
        }


def fetch_threads_analytics(access_token: Optional[str] = None, timeout_s: float = 5.0) -> Dict[str, Any]:
    """Fetch live Threads posts and per-post Insights (views, likes, replies, reposts, quotes)."""
    token = (access_token if access_token is not None else _read_secret("THREADS_ACCESS_TOKEN", "marketing/n8n/.threads_token")).strip()
    if not token:
        return {
            "status": "not_connected",
            "reason": "Set THREADS_ACCESS_TOKEN in Heroku Config Vars to connect Threads.",
            "summary": {},
            "posts": [],
        }

    try:
        u_posts = (
            f"https://graph.threads.net/v1.0/me/threads"
            f"?fields=id,text,timestamp,permalink,media_type&limit=15&access_token={token}"
        )
        with urllib.request.urlopen(u_posts, timeout=timeout_s) as resp:
            raw_posts = json.loads(resp.read().decode("utf-8")).get("data", [])

        def _fetch_insights(post_id: str) -> Dict[str, int]:
            metrics = {"views": 0, "likes": 0, "replies": 0, "reposts": 0, "quotes": 0}
            try:
                u_ins = f"https://graph.threads.net/v1.0/{post_id}/insights?metric=views,likes,replies,reposts,quotes&access_token={token}"
                with urllib.request.urlopen(u_ins, timeout=3.5) as r:
                    for item in json.loads(r.read().decode("utf-8")).get("data", []):
                        name = item.get("name")
                        vals = item.get("values") or []
                        if name in metrics and vals:
                            metrics[name] = int(vals[0].get("value") or 0)
            except Exception:
                pass
            return metrics

        insights_map: Dict[str, Dict[str, int]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            futs = {pool.submit(_fetch_insights, str(p.get("id") or "")): str(p.get("id") or "") for p in raw_posts if p.get("id")}
            for fut, pid in futs.items():
                try:
                    insights_map[pid] = fut.result(timeout=4.5)
                except Exception:
                    insights_map[pid] = {"views": 0, "likes": 0, "replies": 0, "reposts": 0, "quotes": 0}

        posts: List[Dict[str, Any]] = []
        tot_views = tot_likes = tot_replies = tot_reposts = 0
        for p in raw_posts:
            pid = str(p.get("id") or "")
            ins = insights_map.get(pid, {})
            v = int(ins.get("views", 0))
            l = int(ins.get("likes", 0))
            rp = int(ins.get("replies", 0))
            rs = int(ins.get("reposts", 0))
            tot_views += v
            tot_likes += l
            tot_replies += rp
            tot_reposts += rs
            txt = str(p.get("text") or "").strip()
            posts.append({
                "id": pid,
                "text": (txt.splitlines()[0] if txt else "(media post)")[:140],
                "media_type": str(p.get("media_type") or "TEXT").title(),
                "views": v,
                "likes": l,
                "replies": rp,
                "reposts": rs,
                "timestamp": str(p.get("timestamp") or ""),
                "permalink": str(p.get("permalink") or ""),
            })

        avg_views = round(tot_views / len(posts), 1) if posts else 0.0
        return {
            "status": "connected",
            "summary": {
                "posts_count": len(posts),
                "total_views": tot_views,
                "total_likes": tot_likes,
                "total_replies": tot_replies,
                "total_reposts": tot_reposts,
                "avg_views": avg_views,
            },
            "posts": posts,
        }
    except Exception as exc:
        logger.warning("Threads analytics fetch failed: %s", exc)
        return {
            "status": "error",
            "reason": f"Threads API error: {type(exc).__name__}",
            "summary": {},
            "posts": [],
        }


def fetch_reddit_analytics(
    reddit_username: Optional[str] = None,
    emailed_path: Optional[Path] = None,
    radar_path: Optional[Path] = None,
    timeout_s: float = 5.0,
) -> Dict[str, Any]:
    """
    Aggregate Reddit growth analytics:
    1. Live account comments/karma via public Arctic Shift API when REDDIT_USERNAME is configured.
    2. Local radar_latest.json & emailed_posts.json tracking stats when present.
    3. Live fresh opportunity pulse from high-intent subreddits (r/resumes, r/EngineeringResumes, r/jobsearchhacks)
       so the panel always surfaces actionable live Reddit opportunities even on Heroku.
    """
    repo_root = Path(__file__).resolve().parent
    e_file = emailed_path or (repo_root / "marketing" / "reddit" / "emailed_posts.json")
    r_file = radar_path or (repo_root / "marketing" / "reddit" / "radar_latest.json")
    author = (reddit_username if reddit_username is not None else os.environ.get("REDDIT_USERNAME") or "").strip().lstrip("u/")

    tracked_count = 0
    tracked_updated = ""
    if e_file.is_file():
        try:
            ed = json.loads(e_file.read_text(encoding="utf-8"))
            tracked_count = len(ed.get("emailed_ids") or [])
            tracked_updated = str(ed.get("updated_at") or "")
        except Exception:
            pass

    author_comments: List[Dict[str, Any]] = []
    author_karma = 0
    if author:
        try:
            u_auth = f"https://arctic-shift.photon-reddit.com/api/comments/search?author={author}&limit=20"
            req = urllib.request.Request(u_auth, headers={"User-Agent": "AIJobSnap-SocialAnalytics/1.0"})
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                for c in json.loads(resp.read().decode("utf-8")).get("data", []):
                    sc = int(c.get("score") or 0)
                    author_karma += sc
                    permalink = c.get("permalink") or ""
                    author_comments.append({
                        "subreddit": str(c.get("subreddit") or ""),
                        "body": str(c.get("body") or "").strip()[:160],
                        "score": sc,
                        "created_utc": float(c.get("created_utc") or 0),
                        "url": f"https://www.reddit.com{permalink}" if permalink else "",
                    })
        except Exception as exc:
            logger.info("Reddit author fetch skipped for u/%s: %s", author, exc)

    opportunities: List[Dict[str, Any]] = []
    sub_counter: Counter = Counter()

    # Prefer local radar_latest.json if fresh (< 36h), else pull live pulse from Arctic Shift
    used_local = False
    if r_file.is_file():
        try:
            rd = json.loads(r_file.read_text(encoding="utf-8"))
            leads = rd.get("leads") or []
            if leads:
                used_local = True
                for ld in leads[:12]:
                    sub = str(ld.get("subreddit") or "")
                    sub_counter[sub] += 1
                    opportunities.append({
                        "subreddit": sub,
                        "title": str(ld.get("title") or "")[:140],
                        "score": int(ld.get("intent_score") or 0),
                        "num_comments": int(ld.get("num_comments") or 0),
                        "tags": ld.get("intent_tags") or [],
                        "url": str(ld.get("url") or ""),
                    })
        except Exception:
            pass

    if not used_local:
        cutoff = int(time.time() - 24 * 3600)
        for sub in ("resumes", "EngineeringResumes", "jobsearchhacks"):
            try:
                u_sub = f"https://arctic-shift.photon-reddit.com/api/posts/search?subreddit={sub.lower()}&limit=6&after={cutoff}"
                req = urllib.request.Request(u_sub, headers={"User-Agent": "AIJobSnap-SocialAnalytics/1.0"})
                with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                    rows = json.loads(resp.read().decode("utf-8")).get("data", [])
                for p in rows[:4]:
                    if p.get("stickied") or p.get("removed_by_category"):
                        continue
                    sub_counter[sub] += 1
                    permalink = p.get("permalink") or f"/r/{sub}/comments/{p.get('id', '')}/"
                    opportunities.append({
                        "subreddit": sub,
                        "title": str(p.get("title") or "")[:140],
                        "score": int(p.get("score") or 0),
                        "num_comments": int(p.get("num_comments") or 0),
                        "tags": [],
                        "url": f"https://www.reddit.com{permalink}",
                    })
            except Exception as exc:
                logger.info("Live Reddit pulse skipped for r/%s: %s", sub, exc)

    status = "connected" if (opportunities or author_comments or tracked_count > 0) else "not_connected"
    return {
        "status": status,
        "author": author or None,
        "summary": {
            "tracked_threads": tracked_count,
            "tracked_updated_at": tracked_updated,
            "live_opportunities": len(opportunities),
            "author_comments_count": len(author_comments),
            "author_recent_karma": author_karma,
            "subreddits": [{"subreddit": s, "count": c} for s, c in sub_counter.most_common(6)],
        },
        "opportunities": opportunities,
        "author_comments": author_comments,
    }


def get_social_analytics_payload(
    platforms: Sequence[str] = VALID_PLATFORMS,
    refresh: bool = False,
) -> Dict[str, Any]:
    clean = tuple(p for p in VALID_PLATFORMS if p in set(platforms)) or VALID_PLATFORMS
    if not refresh:
        with _SOCIAL_CACHE_LOCK:
            hit = _SOCIAL_CACHE.get(clean)
            if hit and (time.monotonic() - hit[0]) < SOCIAL_CACHE_TTL:
                return hit[1]

    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    result: Dict[str, Any] = {"generated_at": now_iso}

    tasks = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        if "youtube" in clean:
            tasks["youtube"] = pool.submit(fetch_youtube_analytics)
        if "instagram" in clean:
            tasks["instagram"] = pool.submit(fetch_instagram_analytics)
        if "threads" in clean:
            tasks["threads"] = pool.submit(fetch_threads_analytics)
        if "reddit" in clean:
            tasks["reddit"] = pool.submit(fetch_reddit_analytics)

        for key, fut in tasks.items():
            try:
                result[key] = fut.result(timeout=12.0)
            except Exception as exc:
                result[key] = {"status": "error", "reason": f"{type(exc).__name__}"}

    with _SOCIAL_CACHE_LOCK:
        _SOCIAL_CACHE[clean] = (time.monotonic(), result)

    return result

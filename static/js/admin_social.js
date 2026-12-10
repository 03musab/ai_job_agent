(function () {
    "use strict";

    const root = document.getElementById("social-root");
    if (!root) return;

    const apiBase = root.dataset.apiUrl || "/api/admin/social";
    const tooltipEl = document.getElementById("social-tooltip");
    const state = { filter: "all", reqSeq: 0 };

    function esc(s) {
        return String(s == null ? "" : s)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    function fmtNum(v) {
        if (v === null || v === undefined) return "—";
        if (typeof v === "number") return v.toLocaleString("en-US");
        return String(v);
    }

    function setBadge(id, status) {
        const el = document.getElementById(id);
        if (!el) return;
        el.className = "rounded-full px-2.5 py-0.5 font-data-mono text-[11px] border";
        if (status === "connected") {
            el.textContent = "Live";
            el.classList.add("bg-primary/15", "text-primary", "border-primary/35");
        } else if (status === "error") {
            el.textContent = "Error";
            el.classList.add("bg-rose-500/15", "text-rose-600", "dark:text-rose-400", "border-rose-500/35");
        } else {
            el.textContent = "Not set";
            el.classList.add("border-outline-variant", "text-on-surface-variant", "bg-surface-container-lowest");
        }
    }

    function setKpi(id, value) {
        const el = document.getElementById(id);
        if (!el) return;
        el.classList.remove("analytics-skeleton", "h-9", "w-24", "rounded-lg");
        el.textContent = fmtNum(value);
    }

    function showTooltip(evt, htmlText) {
        if (!tooltipEl) return;
        tooltipEl.innerHTML = htmlText;
        tooltipEl.classList.remove("hidden");
        tooltipEl.style.left = Math.min(window.innerWidth - 260, evt.clientX + 14) + "px";
        tooltipEl.style.top = Math.max(12, evt.clientY - 40) + "px";
    }

    function hideTooltip() {
        if (tooltipEl) tooltipEl.classList.add("hidden");
    }

    function renderYouTube(yt) {
        setBadge("kpi-yt-status", yt.status);
        const s = yt.summary || {};
        setKpi("kpi-yt-views", yt.status === "connected" ? s.total_views : null);
        const sub = document.getElementById("kpi-yt-sub");
        if (sub) {
            sub.textContent =
                yt.status === "connected"
                    ? `${fmtNum(s.videos_count)} videos · avg ${fmtNum(s.avg_views)} views`
                    : yt.reason || "Not connected";
        }
        const chLink = document.getElementById("yt-channel-link");
        if (chLink && yt.channel_url) chLink.href = yt.channel_url;

        const chartWrap = document.getElementById("yt-chart-wrap");
        const tableWrap = document.getElementById("yt-table-wrap");

        if (yt.status !== "connected") {
            const msg = `<p class="font-body-sm text-[12px] text-on-surface-variant p-4 text-center">${esc(yt.reason || "YouTube not connected.")}</p>`;
            if (chartWrap) chartWrap.innerHTML = msg;
            if (tableWrap) tableWrap.innerHTML = "";
            return;
        }

        const videos = yt.videos || [];
        if (chartWrap) {
            const top = videos.slice(0, 8);
            if (!top.length) {
                chartWrap.innerHTML = `<p class="font-body-sm text-[12px] text-on-surface-variant py-8">No YouTube videos found.</p>`;
            } else {
                const maxV = Math.max(1, ...top.map((v) => v.views || 0));
                const W = 760;
                const rowH = 30;
                const padL = 260;
                const padR = 64;
                const padT = 8;
                const H = padT * 2 + top.length * rowH;
                const barMax = W - padL - padR;

                const bars = top
                    .map((v, i) => {
                        const y = padT + i * rowH;
                        const w = Math.max(4, ((v.views || 0) / maxV) * barMax);
                        const shortTitle = v.title.length > 36 ? v.title.slice(0, 35) + "…" : v.title;
                        return `
                            <g class="yt-bar-g" data-title="${esc(v.title)}" data-views="${esc(v.views)}" data-date="${esc((v.published || "").slice(0, 10))}">
                                <text x="${padL - 10}" y="${y + 17}" text-anchor="end" class="analytics-bar-label">${esc(shortTitle)}</text>
                                <rect x="${padL}" y="${y + 4}" width="${barMax}" height="17" rx="4" class="analytics-bar-track" />
                                <rect x="${padL}" y="${y + 4}" width="${w.toFixed(1)}" height="17" rx="4" class="analytics-bar-fill analytics-transition" />
                                <text x="${padL + barMax + 8}" y="${y + 17}" class="analytics-axis-text">${fmtNum(v.views)}</text>
                            </g>`;
                    })
                    .join("");

                chartWrap.innerHTML = `
                    <svg viewBox="0 0 ${W} ${H}" class="w-full" style="height:${Math.min(260, H)}px" role="img" aria-label="YouTube video views bar chart">
                        ${bars}
                    </svg>
                `;
                chartWrap.querySelectorAll(".yt-bar-g").forEach((g) => {
                    g.addEventListener("mousemove", (evt) => {
                        showTooltip(evt, `<strong>${esc(g.dataset.title)}</strong><br>Views: ${fmtNum(Number(g.dataset.views))} · ${esc(g.dataset.date)}`);
                    });
                    g.addEventListener("mouseleave", hideTooltip);
                });
            }
        }

        if (tableWrap) {
            const rows = videos
                .map(
                    (v) => `
                    <tr class="border-b border-outline-variant/60 last:border-0">
                        <td class="px-3 py-2.5 font-body-sm text-[13px] font-medium text-on-surface max-w-[380px] truncate">
                            <a href="${esc(v.url)}" target="_blank" rel="noopener noreferrer" class="hover:text-primary hover:underline">${esc(v.title)}</a>
                        </td>
                        <td class="px-3 py-2.5 whitespace-nowrap">
                            <span class="rounded-full px-2 py-0.5 font-data-mono text-[11px] border ${v.format === "Short" ? "bg-sky-500/15 text-sky-600 dark:text-sky-400 border-sky-500/35" : "border-outline-variant text-on-surface-variant"}">${esc(v.format)}</span>
                        </td>
                        <td class="px-3 py-2.5 font-data-mono text-[12px] font-bold tabular-nums text-primary whitespace-nowrap">${fmtNum(v.views)}</td>
                        <td class="px-3 py-2.5 font-data-mono text-[11px] tabular-nums text-on-surface-variant whitespace-nowrap">${fmtNum(v.likes)}</td>
                        <td class="px-3 py-2.5 font-data-mono text-[11px] tabular-nums text-on-surface-variant whitespace-nowrap">${esc((v.published || "").slice(0, 10))}</td>
                    </tr>`
                )
                .join("");

            tableWrap.innerHTML = `
                <table class="w-full min-w-[640px] text-left">
                    <thead>
                        <tr class="border-b border-outline-variant text-on-surface-variant font-data-mono text-[11px] uppercase tracking-wider">
                            <th class="px-3 py-2 font-medium">Title</th>
                            <th class="px-3 py-2 font-medium">Type</th>
                            <th class="px-3 py-2 font-medium">Views</th>
                            <th class="px-3 py-2 font-medium">Likes</th>
                            <th class="px-3 py-2 font-medium">Published</th>
                        </tr>
                    </thead>
                    <tbody class="bg-surface-container-lowest">${rows}</tbody>
                </table>
            `;
        }
    }

    function renderInstagram(ig) {
        setBadge("kpi-ig-status", ig.status);
        const p = ig.profile || {};
        const s = ig.summary || {};
        setKpi("kpi-ig-followers", ig.status === "connected" ? p.followers : null);
        const sub = document.getElementById("kpi-ig-sub");
        if (sub) {
            sub.textContent =
                ig.status === "connected"
                    ? `${fmtNum(p.media_count)} posts · ${fmtNum(s.total_likes)} likes · ${fmtNum(s.total_comments)} comments`
                    : "Add IG_ACCESS_TOKEN + IG_USER_ID";
        }
        const link = document.getElementById("ig-profile-link");
        if (link && p.profile_url) link.href = p.profile_url;

        const body = document.getElementById("ig-body-wrap");
        if (!body) return;
        if (ig.status !== "connected") {
            body.innerHTML = `<div class="rounded-lg border border-dashed border-outline-variant bg-surface-container-lowest p-5 text-center font-body-sm text-[12px] text-on-surface-variant">${esc(ig.reason || "Instagram not connected.")}</div>`;
            return;
        }

        const posts = ig.posts || [];
        const statRow = `
            <div class="grid grid-cols-3 gap-2">
                <div class="rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-2">
                    <p class="font-data-mono text-[11px] text-on-surface-variant">Reels</p>
                    <p class="font-data-mono text-[18px] font-bold tabular-nums text-on-surface">${fmtNum(s.reels_count)}</p>
                </div>
                <div class="rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-2">
                    <p class="font-data-mono text-[11px] text-on-surface-variant">Total Likes</p>
                    <p class="font-data-mono text-[18px] font-bold tabular-nums text-primary">${fmtNum(s.total_likes)}</p>
                </div>
                <div class="rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-2">
                    <p class="font-data-mono text-[11px] text-on-surface-variant">Eng. Rate</p>
                    <p class="font-data-mono text-[18px] font-bold tabular-nums text-on-surface">${esc(s.engagement_rate_pct)}%</p>
                </div>
            </div>
        `;
        const list = posts
            .slice(0, 10)
            .map(
                (m) => `
                <a href="${esc(m.permalink)}" target="_blank" rel="noopener noreferrer"
                   class="rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-2.5 flex items-center justify-between gap-3 hover:border-primary/50 analytics-transition">
                    <div class="min-w-0">
                        <p class="font-body-sm text-[12.5px] font-medium text-on-surface truncate">${esc(m.caption)}</p>
                        <p class="font-data-mono text-[11px] text-on-surface-variant mt-0.5">${esc(m.format)} · ${esc((m.timestamp || "").slice(0, 10))}</p>
                    </div>
                    <div class="shrink-0 flex items-center gap-2 font-data-mono text-[11px] tabular-nums">
                        <span class="rounded-full bg-primary/15 text-primary border border-primary/35 px-2 py-0.5 font-bold">${fmtNum(m.likes)} likes</span>
                        <span class="text-on-surface-variant">${fmtNum(m.comments)} cmt</span>
                    </div>
                </a>`
            )
            .join("");
        body.innerHTML = statRow + list;
    }

    function renderThreads(th) {
        setBadge("kpi-th-status", th.status);
        const s = th.summary || {};
        setKpi("kpi-th-views", th.status === "connected" ? s.total_views : null);
        const sub = document.getElementById("kpi-th-sub");
        if (sub) {
            sub.textContent =
                th.status === "connected"
                    ? `${fmtNum(s.posts_count)} posts · avg ${fmtNum(s.avg_views)} views · ${fmtNum(s.total_replies)} replies`
                    : "Add THREADS_ACCESS_TOKEN";
        }
        const body = document.getElementById("th-body-wrap");
        if (!body) return;
        if (th.status !== "connected") {
            body.innerHTML = `<div class="rounded-lg border border-dashed border-outline-variant bg-surface-container-lowest p-5 text-center font-body-sm text-[12px] text-on-surface-variant">${esc(th.reason || "Threads not connected.")}</div>`;
            return;
        }
        const posts = th.posts || [];
        const statRow = `
            <div class="grid grid-cols-3 gap-2">
                <div class="rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-2">
                    <p class="font-data-mono text-[11px] text-on-surface-variant">Views</p>
                    <p class="font-data-mono text-[18px] font-bold tabular-nums text-primary">${fmtNum(s.total_views)}</p>
                </div>
                <div class="rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-2">
                    <p class="font-data-mono text-[11px] text-on-surface-variant">Likes</p>
                    <p class="font-data-mono text-[18px] font-bold tabular-nums text-on-surface">${fmtNum(s.total_likes)}</p>
                </div>
                <div class="rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-2">
                    <p class="font-data-mono text-[11px] text-on-surface-variant">Replies</p>
                    <p class="font-data-mono text-[18px] font-bold tabular-nums text-on-surface">${fmtNum(s.total_replies)}</p>
                </div>
            </div>
        `;
        const list = posts
            .slice(0, 10)
            .map(
                (p) => `
                <a href="${esc(p.permalink)}" target="_blank" rel="noopener noreferrer"
                   class="rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-2.5 flex items-center justify-between gap-3 hover:border-primary/50 analytics-transition">
                    <div class="min-w-0">
                        <p class="font-body-sm text-[12.5px] font-medium text-on-surface truncate">${esc(p.text)}</p>
                        <p class="font-data-mono text-[11px] text-on-surface-variant mt-0.5">${esc(p.media_type)} · ${esc((p.timestamp || "").slice(0, 10))}</p>
                    </div>
                    <div class="shrink-0 flex items-center gap-2 font-data-mono text-[11px] tabular-nums">
                        <span class="rounded-full bg-primary/15 text-primary border border-primary/35 px-2 py-0.5 font-bold">${fmtNum(p.views)} views</span>
                        <span class="text-on-surface-variant">${fmtNum(p.likes)}♥ · ${fmtNum(p.replies)}↩</span>
                    </div>
                </a>`
            )
            .join("");
        body.innerHTML = statRow + list;
    }

    function renderReddit(rd) {
        setBadge("kpi-rd-status", rd.status);
        const s = rd.summary || {};
        setKpi("kpi-rd-opps", rd.status === "connected" ? s.live_opportunities : null);
        const sub = document.getElementById("kpi-rd-sub");
        if (sub) {
            sub.textContent =
                rd.status === "connected"
                    ? `${fmtNum(s.tracked_threads)} tracked · ${fmtNum(s.author_comments_count)} comments (${fmtNum(s.author_recent_karma)} karma)`
                    : "No Reddit activity found";
        }
        const pills = document.getElementById("rd-sub-pills");
        if (pills) {
            pills.innerHTML = (s.subreddits || [])
                .map(
                    (x) =>
                        `<span class="rounded-full border border-outline-variant bg-surface-container-lowest px-2.5 py-0.5 font-data-mono text-[11px] text-on-surface">r/${esc(x.subreddit)} <strong class="text-primary tabular-nums">${fmtNum(x.count)}</strong></span>`
                )
                .join("");
        }

        const body = document.getElementById("rd-body-wrap");
        if (!body) return;
        const opps = rd.opportunities || [];
        const comments = rd.author_comments || [];
        if (!opps.length && !comments.length) {
            body.innerHTML = `<p class="rounded-lg border border-dashed border-outline-variant p-4 text-center font-body-sm text-[12px] text-on-surface-variant">No live Reddit threads loaded right now. Set REDDIT_USERNAME in Heroku Config Vars to track your comment karma too.</p>`;
            return;
        }

        let htmlOut = "";
        if (comments.length) {
            htmlOut += `
                <div class="flex flex-col gap-2">
                    <p class="font-data-mono text-[11px] uppercase tracking-wider text-primary">Your Recent Comments (u/${esc(rd.author)})</p>
                    <div class="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                        ${comments
                            .slice(0, 6)
                            .map(
                                (c) => `
                                <a href="${esc(c.url)}" target="_blank" rel="noopener noreferrer"
                                   class="rounded-lg border border-outline-variant bg-surface-container-lowest p-3 hover:border-primary/50 analytics-transition flex flex-col gap-1">
                                    <div class="flex items-center justify-between gap-2 font-data-mono text-[11px]">
                                        <span class="text-primary">r/${esc(c.subreddit)}</span>
                                        <span class="tabular-nums text-on-surface font-bold">${fmtNum(c.score)} pts</span>
                                    </div>
                                    <p class="font-body-sm text-[12px] text-on-surface-variant line-clamp-2">${esc(c.body)}</p>
                                </a>`
                            )
                            .join("")}
                    </div>
                </div>
            `;
        }

        if (opps.length) {
            htmlOut += `
                <div class="flex flex-col gap-2">
                    <p class="font-data-mono text-[11px] uppercase tracking-wider text-on-surface-variant">Live High-Intent Threads Ready for Reply</p>
                    <div class="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                        ${opps
                            .map(
                                (o) => `
                                <a href="${esc(o.url)}" target="_blank" rel="noopener noreferrer"
                                   class="rounded-lg border border-outline-variant bg-surface-container-lowest p-3 hover:border-primary/50 analytics-transition flex items-start justify-between gap-3">
                                    <div class="min-w-0">
                                        <p class="font-data-mono text-[11px] text-primary">r/${esc(o.subreddit)} · ${fmtNum(o.num_comments)} comments</p>
                                        <p class="font-body-sm text-[13px] font-medium text-on-surface mt-0.5 line-clamp-2">${esc(o.title)}</p>
                                    </div>
                                    <span class="shrink-0 rounded-full bg-surface-container border border-outline-variant px-2 py-0.5 font-data-mono text-[11px] tabular-nums text-on-surface-variant">${fmtNum(o.score)}</span>
                                </a>`
                            )
                            .join("")}
                    </div>
                </div>
            `;
        }
        body.innerHTML = htmlOut;
    }

    async function fetchPlatform(platform, refresh, seq) {
        const params = new URLSearchParams({ platforms: platform });
        if (refresh) params.set("refresh", "1");
        try {
            const resp = await fetch(`${apiBase}?${params.toString()}`, {
                headers: { Accept: "application/json" },
                credentials: "same-origin",
            });
            if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
            const data = await resp.json();
            if (seq !== state.reqSeq) return;
            const upd = document.getElementById("social-updated");
            if (upd && data.generated_at) upd.textContent = "Updated " + data.generated_at.slice(11, 19) + " UTC";
            if (platform === "youtube" && data.youtube) renderYouTube(data.youtube);
            if (platform === "instagram" && data.instagram) renderInstagram(data.instagram);
            if (platform === "threads" && data.threads) renderThreads(data.threads);
            if (platform === "reddit" && data.reddit) renderReddit(data.reddit);
        } catch (err) {
            if (seq !== state.reqSeq) return;
            const fallback = { status: "error", reason: `Load failed (${err.message})` };
            if (platform === "youtube") renderYouTube(fallback);
            if (platform === "instagram") renderInstagram(fallback);
            if (platform === "threads") renderThreads(fallback);
            if (platform === "reddit") renderReddit(fallback);
        }
    }

    function loadAll(refresh) {
        const seq = ++state.reqSeq;
        ["youtube", "instagram", "threads", "reddit"].forEach((p) => fetchPlatform(p, refresh, seq));
    }

    function applyFilter(plat) {
        state.filter = plat;
        document.querySelectorAll(".social-tab-btn").forEach((b) => {
            const active = b.dataset.platform === plat;
            b.setAttribute("aria-selected", active ? "true" : "false");
            b.className =
                "social-tab-btn px-2.5 py-1.5 rounded-lg font-data-mono text-[11px] uppercase tracking-wider cursor-pointer analytics-transition " +
                (active ? "bg-primary text-on-primary font-bold" : "text-on-surface-variant hover:text-on-surface");
        });
        document.querySelectorAll("[data-channel-panel]").forEach((panel) => {
            const show = plat === "all" || panel.dataset.channelPanel === plat;
            panel.classList.toggle("hidden", !show);
        });
    }

    document.querySelectorAll(".social-tab-btn").forEach((b) => {
        b.addEventListener("click", () => applyFilter(b.dataset.platform));
    });

    const refreshBtn = document.getElementById("social-refresh-btn");
    if (refreshBtn) refreshBtn.addEventListener("click", () => loadAll(true));

    loadAll(false);
})();

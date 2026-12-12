(function () {
    "use strict";

    const root = document.getElementById("analytics-root");
    if (!root) return;

    const apiBase = root.dataset.apiUrl || "/api/admin/analytics";
    const verificationsUrl = root.dataset.verificationsUrl || "/admin/company-verifications";
    const state = {
        range: root.dataset.initialRange || "30d",
        activeBreakdown: "roles",
        coreData: null,
        atsData: null,
        socialData: null,
        reqSeq: 0,
    };

    const tooltipEl = document.getElementById("analytics-tooltip");

    function esc(str) {
        return String(str == null ? "" : str)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    function fmtNum(val) {
        if (val === null || val === undefined) return "—";
        if (typeof val === "number") return val.toLocaleString("en-US");
        return String(val);
    }

    function setMetricText(el, val, suffix, reason) {
        if (!el) return;
        el.classList.remove("analytics-skeleton", "h-9", "w-24", "rounded-lg");
        if (val === null || val === undefined) {
            el.textContent = "—";
            el.title = reason || "Unavailable in current schema";
        } else {
            el.textContent = fmtNum(val) + (suffix || "");
            el.removeAttribute("title");
        }
    }

    function renderDeltaPill(el, deltaPct, rangeKey) {
        if (!el) return;
        el.className = "rounded-full px-2.5 py-0.5 font-data-mono text-[11px] tabular-nums border";
        if (rangeKey === "all" || deltaPct === null || deltaPct === undefined) {
            el.textContent = "—";
            el.title = rangeKey === "all" ? "No comparison window for All" : "No prior period baseline";
            el.classList.add("border-outline-variant", "text-on-surface-variant", "bg-surface-container-lowest");
            return;
        }
        el.removeAttribute("title");
        const sign = deltaPct > 0 ? "+" : "";
        el.textContent = sign + deltaPct.toFixed(1) + "%";
        if (deltaPct > 0) {
            el.classList.add("bg-primary/15", "text-primary", "border-primary/35");
        } else if (deltaPct < 0) {
            el.classList.add("bg-rose-500/15", "text-rose-600", "dark:text-rose-400", "border-rose-500/35");
        } else {
            el.classList.add("border-outline-variant", "text-on-surface-variant", "bg-surface-container-lowest");
        }
    }

    function showTooltip(evt, htmlText) {
        if (!tooltipEl) return;
        tooltipEl.innerHTML = htmlText;
        tooltipEl.classList.remove("hidden");
        const x = Math.min(window.innerWidth - 220, evt.clientX + 14);
        const y = Math.max(12, evt.clientY - 38);
        tooltipEl.style.left = x + "px";
        tooltipEl.style.top = y + "px";
    }

    function hideTooltip() {
        if (tooltipEl) tooltipEl.classList.add("hidden");
    }

    function setSectionSkeleton(section) {
        if (section === "core") {
            const errBox = document.getElementById("band-kpis-error");
            if (errBox) errBox.classList.add("hidden");
            ["kpi-total-users", "kpi-pro-members", "kpi-applications", "kpi-outreach-sent", "kpi-pending-verifications"].forEach((id) => {
                const el = document.getElementById(id);
                if (el) {
                    el.textContent = "";
                    el.classList.add("analytics-skeleton", "h-9", "w-24", "rounded-lg");
                }
            });
            ["kpi-users-delta", "kpi-pro-delta", "kpi-apps-delta", "kpi-outreach-delta", "kpi-ops-pill"].forEach((id) => {
                const el = document.getElementById(id);
                if (el) {
                    el.textContent = "";
                    el.className = "analytics-skeleton h-5 w-14 rounded-full";
                }
            });
            setInnerSkeleton("chart-breakdown-wrap", 196);
            setListSkeleton("band-referrals-body", 3);
            setListSkeleton("band-verifications-body", 2);
            setListSkeleton("band-bugs-body", 2);
            setListSkeleton("band-users-body", 3);
            setListSkeleton("band-recent-jobs-body", 3);
        } else if (section === "ats") {
            const el = document.getElementById("kpi-ats-leads");
            if (el) {
                el.textContent = "";
                el.classList.add("analytics-skeleton", "h-9", "w-24", "rounded-lg");
            }
            const d = document.getElementById("kpi-ats-delta");
            if (d) {
                d.textContent = "";
                d.className = "analytics-skeleton h-5 w-14 rounded-full";
            }
            setListSkeleton("band-ats-body", 3);
        } else if (section === "social") {
            setListSkeleton("band-social-body", 2);
        }
        if (section === "core" || section === "ats") {
            if (!state.coreData && !state.atsData) {
                setInnerSkeleton("chart-timeseries-wrap", 196);
            }
        }
    }

    function setInnerSkeleton(id, heightPx) {
        const el = document.getElementById(id);
        if (el) {
            el.innerHTML = `<div class="analytics-skeleton w-full rounded-lg" style="height:${heightPx}px"></div>`;
        }
    }

    function setListSkeleton(id, rows) {
        const el = document.getElementById(id);
        if (!el) return;
        el.innerHTML = Array.from({ length: rows })
            .map(() => '<div class="analytics-skeleton h-11 w-full rounded-lg"></div>')
            .join("");
    }

    function renderBandError(containerId, section, message) {
        const el = document.getElementById(containerId);
        if (!el) return;
        el.innerHTML = `
            <div class="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 flex items-center justify-between gap-3 w-full">
                <span class="font-body-sm text-[12px] text-rose-600 dark:text-rose-400">${esc(message)}</span>
                <button type="button" data-retry-section="${esc(section)}"
                        class="px-2.5 py-1 rounded-lg bg-surface-container-lowest border border-outline-variant font-data-mono text-[11px] text-on-surface hover:text-primary cursor-pointer shrink-0">
                    Retry
                </button>
            </div>
        `;
    }

    function updateHeaderLinks() {
        const csvLink = document.getElementById("analytics-export-csv");
        const jsonLink = document.getElementById("analytics-json-link");
        if (csvLink) csvLink.href = `${apiBase}?range=${encodeURIComponent(state.range)}&format=csv`;
        if (jsonLink) jsonLink.href = `${apiBase}?range=${encodeURIComponent(state.range)}`;
    }

    function updateUpdatedStamp(isoStr) {
        const el = document.getElementById("analytics-updated");
        if (!el || !isoStr) return;
        const dt = new Date(isoStr);
        if (Number.isNaN(dt.getTime())) {
            el.textContent = "Updated " + isoStr;
            return;
        }
        el.textContent = "Updated " + dt.toISOString().slice(11, 19) + " UTC";
    }

    function renderCore(data) {
        const k = data.kpis || {};
        setMetricText(document.getElementById("kpi-total-users"), k.total_users?.value, "", k.total_users?.reason);
        setMetricText(document.getElementById("kpi-active-users"), k.active_users?.value, "", k.active_users?.reason);
        setMetricText(document.getElementById("kpi-verification-rate"), k.verification_rate?.value, "%", k.verification_rate?.reason);
        renderDeltaPill(document.getElementById("kpi-users-delta"), k.new_users?.delta_pct, data.range);

        setMetricText(document.getElementById("kpi-pro-members"), k.pro_members?.value, "", k.pro_members?.reason);
        setMetricText(document.getElementById("kpi-pro-referral"), k.pro_via_referral?.value, "", k.pro_via_referral?.reason);
        renderDeltaPill(document.getElementById("kpi-pro-delta"), k.pro_members?.delta_pct, data.range);

        setMetricText(document.getElementById("kpi-applications"), k.applications?.value, "", k.applications?.reason);
        setMetricText(document.getElementById("kpi-jobs-total"), k.jobs?.value, "", k.jobs?.reason);
        renderDeltaPill(document.getElementById("kpi-apps-delta"), k.applications?.delta_pct, data.range);

        setMetricText(document.getElementById("kpi-outreach-sent"), k.outreach_sent?.value, "", k.outreach_sent?.reason);
        renderDeltaPill(document.getElementById("kpi-outreach-delta"), k.outreach_sent?.delta_pct, data.range);

        setMetricText(document.getElementById("kpi-pending-verifications"), k.pending_verifications?.value, "", k.pending_verifications?.reason);
        setMetricText(document.getElementById("kpi-open-bugs"), k.open_bugs?.value, "", k.open_bugs?.reason);

        const opsPill = document.getElementById("kpi-ops-pill");
        if (opsPill) {
            const pend = k.pending_verifications?.value || 0;
            opsPill.className = "rounded-full px-2.5 py-0.5 font-data-mono text-[11px] border";
            if (pend > 0) {
                opsPill.textContent = "Action needed";
                opsPill.classList.add("bg-amber-500/15", "text-amber-700", "dark:text-amber-300", "border-amber-500/35");
            } else {
                opsPill.textContent = "Clear";
                opsPill.classList.add("bg-primary/15", "text-primary", "border-primary/35");
            }
        }

        renderTimeseriesChart();
        renderBreakdownChart();
        renderReferrals(data.referrals?.leaderboard || []);
        renderVerifications(data.ops?.verification_queue || []);
        renderBugs(data.ops?.bugs || []);
        renderUsersDirectory(data.directory?.users || []);
        renderInventoryAndJobs(data.inventory || {});
        updateUpdatedStamp(data.generated_at);
    }

    function renderAts(data) {
        const k = data.kpis || {};
        const ats = data.ats || {};
        setMetricText(document.getElementById("kpi-ats-leads"), k.ats_leads?.value, "", k.ats_leads?.reason);
        setMetricText(document.getElementById("kpi-ats-avg"), k.ats_avg_score?.value, "", k.ats_avg_score?.reason);
        renderDeltaPill(document.getElementById("kpi-ats-delta"), k.ats_leads?.delta_pct, data.range);

        const src = ats.source || "unavailable";
        const badgeStyle =
            src === "remote" || src === "database"
                ? "bg-primary/15 text-primary border-primary/35"
                : src === "local"
                  ? "bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-500/35"
                  : "bg-rose-500/15 text-rose-600 dark:text-rose-400 border-rose-500/35";

        ["kpi-ats-source", "ats-source-badge"].forEach((id) => {
            const b = document.getElementById(id);
            if (!b) return;
            b.className = `rounded-full px-2 py-0.5 font-data-mono text-[11px] border ${badgeStyle}`;
            b.textContent = src;
        });

        const body = document.getElementById("band-ats-body");
        if (body) {
            if (src === "unavailable") {
                body.innerHTML = `<p class="rounded-lg border border-dashed border-outline-variant p-4 text-center font-body-sm text-[12px] text-on-surface-variant">ATS lead source unavailable (remote unreachable and no local leads.db).</p>`;
            } else {
                const roles = ats.top_roles || [];
                const recent = ats.recent || [];
                if (!roles.length && !recent.length) {
                    body.innerHTML = `<p class="rounded-lg border border-dashed border-outline-variant p-4 text-center font-body-sm text-[12px] text-on-surface-variant">No ATS leads recorded in this window.</p>`;
                } else {
                    const rolePills = roles.length
                        ? `<div class="flex flex-wrap gap-1.5">${roles
                              .map(
                                  (r) =>
                                      `<span class="inline-flex items-center gap-1.5 rounded-full bg-surface-container-lowest border border-outline-variant px-2.5 py-1 font-data-mono text-[11px] text-on-surface"><span>${esc(r.role)}</span><strong class="text-primary tabular-nums">${esc(r.count)}</strong></span>`
                              )
                              .join("")}</div>`
                        : "";

                    const recentList = recent.length
                        ? `<div class="divide-y divide-outline-variant/70 rounded-lg border border-outline-variant bg-surface-container-lowest">${recent
                              .slice(0, 6)
                              .map(
                                  (item) => `
                                  <div class="px-3 py-2 flex items-center justify-between gap-2">
                                      <div class="min-w-0">
                                          <p class="font-data-mono text-[11px] text-on-surface truncate">${esc(item.email)}</p>
                                          <p class="font-body-sm text-[11px] text-on-surface-variant truncate">${esc(item.target_role)}</p>
                                      </div>
                                      <span class="shrink-0 rounded-full bg-primary/15 text-primary border border-primary/35 px-2 py-0.5 font-data-mono text-[11px] font-bold tabular-nums">${item.ats_score != null ? esc(item.ats_score) : "—"}</span>
                                  </div>`
                              )
                              .join("")}</div>`
                        : "";

                    body.innerHTML = rolePills + recentList;
                }
            }
        }

        renderAtsDirectory(ats);
        renderTimeseriesChart();
        updateUpdatedStamp(data.generated_at);
    }

    function renderAtsDirectory(ats) {
        const body = document.getElementById("band-ats-leads-table");
        const countEl = document.getElementById("ats-dir-count");
        const searchEl = document.getElementById("ats-dir-search");
        const scopeEl = document.getElementById("ats-dir-scope");
        if (!body) return;

        const src = ats?.source || "unavailable";
        const scope = scopeEl?.value || "all_time";
        const rawList = scope === "in_range" ? (ats?.recent || []) : (ats?.all_leads || ats?.recent || []);
        const q = (searchEl?.value || "").trim().toLowerCase();

        const filtered = rawList.filter((item) => {
            if (!q) return true;
            const hay = `${item.email || ""} ${item.full_name || ""} ${item.target_role || ""} ${item.source || ""}`.toLowerCase();
            return hay.includes(q);
        });

        if (countEl) {
            countEl.textContent = rawList.length ? `(${filtered.length} of ${rawList.length})` : "(0)";
        }

        if (src === "unavailable" && !rawList.length) {
            body.innerHTML = `<p class="rounded-lg border border-dashed border-outline-variant p-4 text-center font-body-sm text-[12px] text-on-surface-variant">No ATS lead source connected yet. Set GROWTH_ADMIN_KEY (or share DATABASE_URL) between ats.jobsnap.me and the main app.</p>`;
            return;
        }

        if (!filtered.length) {
            body.innerHTML = `<p class="rounded-lg border border-dashed border-outline-variant p-4 text-center font-body-sm text-[12px] text-on-surface-variant">${rawList.length ? "No ATS emails match your search." : "No one has submitted an email on ats.jobsnap.me yet. New submissions will appear here automatically."}</p>`;
            return;
        }

        const rowsHtml = filtered
            .map((item) => {
                const sc = item.ats_score;
                const scoreClass =
                    sc != null && sc >= 80
                        ? "bg-primary/15 text-primary border-primary/35"
                        : sc != null && sc >= 60
                          ? "bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-500/35"
                          : "bg-rose-500/15 text-rose-600 dark:text-rose-400 border-rose-500/35";
                const scoreBadge =
                    sc != null
                        ? `<span class="rounded-full ${scoreClass} border px-2 py-0.5 font-data-mono text-[11px] font-bold tabular-nums">${esc(sc)}/100</span>`
                        : `<span class="font-data-mono text-[11px] text-on-surface-variant">—</span>`;
                const dt = item.created_at ? esc(String(item.created_at).replace("T", " ").slice(0, 16)) : "—";
                return `
                    <tr class="border-b border-outline-variant/60 last:border-0">
                        <td class="px-3 py-2.5 font-data-mono text-[12px] font-medium text-on-surface whitespace-nowrap">${esc(item.email)}</td>
                        <td class="px-3 py-2.5 font-body-sm text-[12.5px] text-on-surface whitespace-nowrap">${esc(item.full_name || "—")}</td>
                        <td class="px-3 py-2.5 font-body-sm text-[12.5px] text-on-surface-variant whitespace-nowrap">${esc(item.target_role || "Unspecified")}</td>
                        <td class="px-3 py-2.5 whitespace-nowrap">${scoreBadge}</td>
                        <td class="px-3 py-2.5 font-data-mono text-[11px] text-on-surface-variant whitespace-nowrap">${esc(item.source || "ats.jobsnap.me")}</td>
                        <td class="px-3 py-2.5 font-data-mono text-[11px] tabular-nums text-on-surface-variant whitespace-nowrap">${dt}</td>
                    </tr>`;
            })
            .join("");

        body.innerHTML = `
            <table class="w-full min-w-[680px] text-left">
                <thead>
                    <tr class="border-b border-outline-variant text-on-surface-variant font-data-mono text-[11px] uppercase tracking-wider">
                        <th scope="col" class="px-3 py-2 font-medium">Email</th>
                        <th scope="col" class="px-3 py-2 font-medium">Name</th>
                        <th scope="col" class="px-3 py-2 font-medium">Target Role</th>
                        <th scope="col" class="px-3 py-2 font-medium">ATS Score</th>
                        <th scope="col" class="px-3 py-2 font-medium">Source</th>
                        <th scope="col" class="px-3 py-2 font-medium">Submitted (UTC)</th>
                    </tr>
                </thead>
                <tbody class="bg-surface-container-lowest">${rowsHtml}</tbody>
            </table>
        `;
    }

    function renderSocial(data) {
        const social = data.social || { status: "not_connected", items: [] };
        const badge = document.getElementById("social-status-badge");
        const body = document.getElementById("band-social-body");

        if (badge) {
            if (social.status === "connected") {
                badge.className = "rounded-full px-2.5 py-0.5 font-data-mono text-[11px] border bg-primary/15 text-primary border-primary/35";
                badge.textContent = "Connected";
            } else {
                badge.className = "rounded-full px-2.5 py-0.5 font-data-mono text-[11px] border border-outline-variant text-on-surface-variant bg-surface-container-lowest";
                badge.textContent = "Not connected";
            }
        }

        if (!body) return;
        if (social.status !== "connected" || !(social.items || []).length) {
            body.innerHTML = `
                <div class="rounded-lg border border-dashed border-outline-variant bg-surface-container-lowest p-5 text-center flex flex-col items-center gap-1.5">
                    <span class="material-symbols-outlined text-[22px] text-on-surface-variant" aria-hidden="true">link_off</span>
                    <p class="font-headline-md text-[14px] font-semibold text-on-surface">Not connected</p>
                    <p class="font-body-sm text-[12px] text-on-surface-variant">No social schedule or Reddit radar dataset detected on this host.</p>
                </div>
            `;
            return;
        }

        body.innerHTML = social.items
            .map(
                (item) => `
                <div class="rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-2.5 flex items-center justify-between gap-3">
                    <div class="min-w-0">
                        <p class="font-data-mono text-[11px] uppercase tracking-wider text-on-surface font-semibold">${esc(item.channel.replace("_", " "))}</p>
                        <p class="font-body-sm text-[12px] text-on-surface-variant truncate">${esc(item.detail)}</p>
                    </div>
                    <span class="shrink-0 rounded-full bg-primary/15 text-primary border border-primary/35 px-2.5 py-0.5 font-data-mono text-[11px] font-bold tabular-nums">${esc(item.published)}</span>
                </div>`
            )
            .join("");
    }

    function renderReferrals(rows) {
        const el = document.getElementById("band-referrals-body");
        if (!el) return;
        if (!rows.length) {
            el.innerHTML = `<p class="rounded-lg border border-dashed border-outline-variant p-4 text-center font-body-sm text-[12px] text-on-surface-variant">No qualifying referrals yet. Verified signups appear here automatically.</p>`;
            return;
        }
        el.innerHTML = rows
            .map((r, i) => {
                const pct = Math.min(100, Math.round((r.progress || 0) * 100));
                const unlocked = r.count >= 2;
                return `
                    <div class="rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-2.5 flex flex-col gap-1.5">
                        <div class="flex items-center justify-between gap-2">
                            <span class="font-body-sm text-[13px] font-semibold text-on-surface truncate">
                                <span class="font-data-mono text-[11px] text-on-surface-variant mr-1.5">#${i + 1}</span>@${esc(r.name)}
                            </span>
                            <span class="font-data-mono text-[11px] tabular-nums ${unlocked ? "text-primary font-bold" : "text-on-surface-variant"}">
                                ${esc(r.count)} joined · ${Math.min(r.count, 2)}/2
                            </span>
                        </div>
                        <div class="h-1.5 w-full rounded-full bg-surface-container-high overflow-hidden">
                            <div class="h-full rounded-full bg-primary analytics-transition" style="width:${pct}%"></div>
                        </div>
                    </div>`;
            })
            .join("");
    }

    function renderVerifications(rows) {
        const el = document.getElementById("band-verifications-body");
        if (!el) return;
        if (!rows.length) {
            el.innerHTML = `<p class="rounded-lg border border-dashed border-outline-variant p-4 text-center font-body-sm text-[12px] text-on-surface-variant">No pending company verifications.</p>`;
            return;
        }
        el.innerHTML = rows
            .map(
                (c) => `
                <a href="${esc(verificationsUrl)}?status=pending_review"
                   class="rounded-lg border border-outline-variant bg-surface-container-lowest px-3.5 py-2.5 flex items-center justify-between gap-3 hover:border-primary/50 analytics-transition">
                    <div class="min-w-0">
                        <p class="font-body-sm text-[13px] font-semibold text-on-surface truncate">${esc(c.company_name)}</p>
                        <p class="font-data-mono text-[11px] text-on-surface-variant truncate">@${esc(c.recruiter_username || "recruiter")} · ${esc(c.work_email)}</p>
                    </div>
                    <span class="shrink-0 rounded-full bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-500/35 px-2.5 py-0.5 font-data-mono text-[11px] uppercase">Pending</span>
                </a>`
            )
            .join("");
    }

    function renderBugs(rows) {
        const el = document.getElementById("band-bugs-body");
        if (!el) return;
        if (!rows.length) {
            el.innerHTML = `<p class="rounded-lg border border-dashed border-outline-variant p-4 text-center font-body-sm text-[12px] text-on-surface-variant">No bug reports submitted yet.</p>`;
            return;
        }
        el.innerHTML = rows
            .map(
                (b) => `
                <div class="rounded-lg border border-outline-variant bg-surface-container-lowest px-3.5 py-2.5 flex flex-col gap-1">
                    <div class="flex items-center justify-between gap-2">
                        <span class="rounded-full bg-sky-500/15 text-sky-600 dark:text-sky-400 border border-sky-500/35 px-2 py-0.5 font-data-mono text-[11px]">${esc(b.category)}</span>
                        <span class="font-data-mono text-[11px] tabular-nums text-on-surface-variant">${esc((b.created_at || "").slice(0, 10))}</span>
                    </div>
                    <p class="font-body-sm text-[12.5px] text-on-surface line-clamp-2">${esc(b.description)}</p>
                    <p class="font-data-mono text-[11px] text-on-surface-variant truncate">@${esc(b.username)} · ${esc(b.email)}</p>
                </div>`
            )
            .join("");
    }

    function renderUsersDirectory(allUsers) {
        const body = document.getElementById("band-users-body");
        const countEl = document.getElementById("users-dir-count");
        const searchEl = document.getElementById("users-dir-search");
        const filterEl = document.getElementById("users-dir-filter");
        if (!body) return;

        const q = (searchEl?.value || "").trim().toLowerCase();
        const mode = filterEl?.value || "all";

        const filtered = allUsers.filter((u) => {
            if (mode === "pro" && !u.is_pro) return false;
            if (mode === "pending" && (u.account_status || "").toLowerCase() === "active") return false;
            if (mode === "recruiter" && (u.role || "").toLowerCase() !== "recruiter") return false;
            if (mode === "google" && u.auth_method !== "google") return false;
            if (q) {
                const hay = `${u.username} ${u.email} ${u.role} ${u.referral_code}`.toLowerCase();
                if (!hay.includes(q)) return false;
            }
            return true;
        });

        if (countEl) {
            countEl.textContent = `(${filtered.length} of ${allUsers.length})`;
        }

        if (!filtered.length) {
            body.innerHTML = `<p class="rounded-lg border border-dashed border-outline-variant p-4 text-center font-body-sm text-[12px] text-on-surface-variant">No users match the current filter.</p>`;
            return;
        }

        const rowsHtml = filtered
            .map((u) => {
                const isActive = (u.account_status || "active").toLowerCase() === "active";
                const statusBadge = isActive
                    ? `<span class="rounded-full bg-primary/15 text-primary border border-primary/35 px-2 py-0.5 font-data-mono text-[11px]">Active</span>`
                    : `<span class="rounded-full bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-500/35 px-2 py-0.5 font-data-mono text-[11px]">Pending</span>`;
                const proBadge = u.is_pro
                    ? `<span class="rounded-full bg-primary/15 text-primary border border-primary/35 px-2 py-0.5 font-data-mono text-[11px] font-bold">PRO</span>`
                    : `<span class="font-data-mono text-[11px] text-on-surface-variant">Free</span>`;
                const authBadge =
                    u.auth_method === "google"
                        ? `<span class="rounded-full bg-sky-500/15 text-sky-600 dark:text-sky-400 border border-sky-500/35 px-2 py-0.5 font-data-mono text-[11px]">Google</span>`
                        : `<span class="font-data-mono text-[11px] text-on-surface-variant">Email</span>`;
                const joined = u.created_at ? esc(u.created_at.slice(0, 10)) : "—";
                const lastSeen = u.last_login_at ? esc(u.last_login_at.slice(0, 10)) : "—";
                return `
                    <tr class="border-b border-outline-variant/60 last:border-0">
                        <td class="px-3 py-2.5 font-body-sm text-[13px] font-semibold text-on-surface whitespace-nowrap">@${esc(u.username)}</td>
                        <td class="px-3 py-2.5 font-data-mono text-[11px] text-on-surface-variant whitespace-nowrap">${esc(u.email)}</td>
                        <td class="px-3 py-2.5 font-data-mono text-[11px] text-on-surface capitalize whitespace-nowrap">${esc(u.role)}</td>
                        <td class="px-3 py-2.5 whitespace-nowrap">${authBadge}</td>
                        <td class="px-3 py-2.5 whitespace-nowrap">${statusBadge}</td>
                        <td class="px-3 py-2.5 whitespace-nowrap">${proBadge}</td>
                        <td class="px-3 py-2.5 font-data-mono text-[11px] text-on-surface-variant whitespace-nowrap">${esc(u.referral_code || "—")}</td>
                        <td class="px-3 py-2.5 font-data-mono text-[11px] tabular-nums text-on-surface-variant whitespace-nowrap">${joined}</td>
                        <td class="px-3 py-2.5 font-data-mono text-[11px] tabular-nums text-on-surface-variant whitespace-nowrap">${lastSeen}</td>
                    </tr>`;
            })
            .join("");

        body.innerHTML = `
            <table class="w-full min-w-[780px] text-left">
                <thead>
                    <tr class="border-b border-outline-variant text-on-surface-variant font-data-mono text-[11px] uppercase tracking-wider">
                        <th scope="col" class="px-3 py-2 font-medium">User</th>
                        <th scope="col" class="px-3 py-2 font-medium">Email</th>
                        <th scope="col" class="px-3 py-2 font-medium">Role</th>
                        <th scope="col" class="px-3 py-2 font-medium">Auth</th>
                        <th scope="col" class="px-3 py-2 font-medium">Status</th>
                        <th scope="col" class="px-3 py-2 font-medium">Plan</th>
                        <th scope="col" class="px-3 py-2 font-medium">Ref Code</th>
                        <th scope="col" class="px-3 py-2 font-medium">Joined</th>
                        <th scope="col" class="px-3 py-2 font-medium">Last Active</th>
                    </tr>
                </thead>
                <tbody class="bg-surface-container-lowest">${rowsHtml}</tbody>
            </table>
        `;
    }

    function renderInventoryAndJobs(inv) {
        const invBody = document.getElementById("band-inventory-body");
        const srcBody = document.getElementById("band-job-sources-body");
        const jobsBody = document.getElementById("band-recent-jobs-body");
        const jobsCountEl = document.getElementById("recent-jobs-count");

        const counts = inv.counts || {};
        const labels = [
            ["search_profiles", "Search Profiles"],
            ["tracked_job_statuses", "Job Statuses"],
            ["global_hiring_contacts", "Hiring Contacts"],
            ["outreach_contacts", "User Contacts"],
            ["outreach_campaigns", "Campaigns"],
            ["early_access_pro_whitelist", "Pro Whitelist"],
            ["companies", "Companies"],
            ["bug_reports", "Bug Reports"],
        ];

        if (invBody) {
            const chips = labels
                .filter(([k]) => counts[k] !== undefined)
                .map(
                    ([k, lbl]) => `
                    <div class="rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-2">
                        <p class="font-data-mono text-[11px] text-on-surface-variant truncate">${esc(lbl)}</p>
                        <p class="font-data-mono text-[18px] font-bold tabular-nums text-on-surface mt-0.5">${fmtNum(counts[k])}</p>
                    </div>`
                )
                .join("");
            invBody.innerHTML = chips || `<p class="col-span-2 font-body-sm text-[12px] text-on-surface-variant">No inventory metrics available.</p>`;
        }

        if (srcBody) {
            const sources = inv.job_sources || [];
            if (sources.length) {
                srcBody.innerHTML =
                    `<p class="font-data-mono text-[11px] uppercase tracking-wider text-on-surface-variant pt-1">Top Job Sources</p>` +
                    `<div class="flex flex-wrap gap-1.5">` +
                    sources
                        .map(
                            (s) =>
                                `<span class="inline-flex items-center gap-1.5 rounded-full border border-outline-variant bg-surface-container-lowest px-2.5 py-1 font-data-mono text-[11px] text-on-surface"><span>${esc(s.source)}</span><strong class="text-primary tabular-nums">${fmtNum(s.count)}</strong></span>`
                        )
                        .join("") +
                    `</div>`;
            } else {
                srcBody.innerHTML = "";
            }
        }

        if (jobsBody) {
            const jobs = inv.recent_jobs || [];
            if (jobsCountEl) jobsCountEl.textContent = jobs.length ? `Showing latest ${jobs.length}` : "";
            if (!jobs.length) {
                jobsBody.innerHTML = `<p class="rounded-lg border border-dashed border-outline-variant p-4 text-center font-body-sm text-[12px] text-on-surface-variant">No tracked jobs yet.</p>`;
                return;
            }
            const jRows = jobs
                .map((j) => {
                    const scoreCell =
                        j.relevance_score !== null && j.relevance_score !== undefined
                            ? `<span class="rounded-full bg-primary/15 text-primary border border-primary/35 px-2 py-0.5 font-data-mono text-[11px] font-bold tabular-nums">${esc(j.relevance_score)}%</span>`
                            : `<span class="font-data-mono text-[11px] text-on-surface-variant">—</span>`;
                    return `
                        <tr class="border-b border-outline-variant/60 last:border-0">
                            <td class="px-3 py-2 font-body-sm text-[12.5px] font-semibold text-on-surface max-w-[240px] truncate">${esc(j.title)}</td>
                            <td class="px-3 py-2 font-body-sm text-[12px] text-on-surface-variant max-w-[160px] truncate">${esc(j.company)}</td>
                            <td class="px-3 py-2 font-data-mono text-[11px] text-on-surface-variant whitespace-nowrap">${esc(j.source)}</td>
                            <td class="px-3 py-2 whitespace-nowrap">${scoreCell}</td>
                            <td class="px-3 py-2 font-data-mono text-[11px] tabular-nums text-on-surface-variant whitespace-nowrap">${esc((j.found_date || "—").slice(0, 10))}</td>
                        </tr>`;
                })
                .join("");

            jobsBody.innerHTML = `
                <table class="w-full min-w-[580px] text-left">
                    <thead>
                        <tr class="border-b border-outline-variant text-on-surface-variant font-data-mono text-[11px] uppercase tracking-wider">
                            <th scope="col" class="px-3 py-2 font-medium">Role</th>
                            <th scope="col" class="px-3 py-2 font-medium">Company</th>
                            <th scope="col" class="px-3 py-2 font-medium">Source</th>
                            <th scope="col" class="px-3 py-2 font-medium">Fit</th>
                            <th scope="col" class="px-3 py-2 font-medium">Found</th>
                        </tr>
                    </thead>
                    <tbody class="bg-surface-container-lowest">${jRows}</tbody>
                </table>
            `;
        }
    }

    function renderTimeseriesChart() {
        const wrap = document.getElementById("chart-timeseries-wrap");
        const noteEl = document.getElementById("chart-timeseries-note");
        if (!wrap) return;

        const signups = state.coreData?.timeseries?.signups || [];
        const ats = state.atsData?.timeseries?.ats_leads || [];
        const signupsReason = state.coreData?.kpis?.new_users?.reason;

        if (noteEl) {
            if (!signups.length && signupsReason) {
                noteEl.textContent = "Signups trend unavailable: " + signupsReason + ".";
                noteEl.classList.remove("hidden");
            } else {
                noteEl.classList.add("hidden");
            }
        }

        // Align dates across available series
        const dateSet = new Set();
        signups.forEach((p) => dateSet.add(p.d));
        ats.forEach((p) => dateSet.add(p.d));
        const dates = Array.from(dateSet).sort();

        if (!dates.length) {
            wrap.innerHTML = `<p class="font-body-sm text-[12px] text-on-surface-variant text-center py-10">No dated timeseries records available in this window.</p>`;
            return;
        }

        const sMap = new Map(signups.map((p) => [p.d, p.n]));
        const aMap = new Map(ats.map((p) => [p.d, p.n]));
        const sVals = dates.map((d) => (signups.length ? sMap.get(d) || 0 : null));
        const aVals = dates.map((d) => (ats.length ? aMap.get(d) || 0 : null));

        const maxVal = Math.max(
            1,
            ...sVals.filter((v) => v !== null),
            ...aVals.filter((v) => v !== null)
        );

        const W = 520;
        const H = 196;
        const padL = 34;
        const padR = 14;
        const padT = 14;
        const padB = 26;
        const plotW = W - padL - padR;
        const plotH = H - padT - padB;
        const stepX = dates.length > 1 ? plotW / (dates.length - 1) : 0;

        const xAt = (i) => (dates.length > 1 ? padL + i * stepX : padL + plotW / 2);
        const yAt = (v) => padT + plotH - (v / maxVal) * plotH;

        const gridLines = [0, 0.5, 1]
            .map((ratio) => {
                const y = padT + plotH * (1 - ratio);
                const lbl = Math.round(maxVal * ratio);
                return `
                    <line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" class="analytics-grid-line" />
                    <text x="${padL - 6}" y="${(y + 3).toFixed(1)}" text-anchor="end" class="analytics-axis-text">${lbl}</text>
                `;
            })
            .join("");

        const buildPath = (vals, cls) => {
            const pts = vals
                .map((v, i) => (v === null ? null : `${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`))
                .filter(Boolean);
            if (!pts.length) return "";
            if (pts.length === 1) {
                const [cx, cy] = pts[0].split(",");
                return `<circle cx="${cx}" cy="${cy}" r="4" class="${cls}-dot" />`;
            }
            return `<polyline fill="none" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" points="${pts.join(" ")}" class="${cls}" />`;
        };

        const xLabelsIdx = dates.length <= 2 ? dates.map((_, i) => i) : [0, Math.floor((dates.length - 1) / 2), dates.length - 1];
        const xLabels = xLabelsIdx
            .map((i) => `<text x="${xAt(i).toFixed(1)}" y="${H - 6}" text-anchor="middle" class="analytics-axis-text">${esc(dates[i].slice(5))}</text>`)
            .join("");

        const hitTargets = dates
            .map((d, i) => {
                const sv = sVals[i];
                const av = aVals[i];
                const cx = xAt(i).toFixed(1);
                const dots = [
                    sv !== null ? `<circle cx="${cx}" cy="${yAt(sv).toFixed(1)}" r="3.5" class="analytics-series-primary-dot" />` : "",
                    av !== null ? `<circle cx="${cx}" cy="${yAt(av).toFixed(1)}" r="3.5" class="analytics-series-secondary-dot" />` : "",
                ].join("");
                const colW = Math.max(12, dates.length > 1 ? stepX : plotW);
                return `
                    <g class="analytics-point-group" data-date="${esc(d)}" data-signups="${sv === null ? "—" : sv}" data-ats="${av === null ? "—" : av}">
                        ${dots}
                        <rect x="${(xAt(i) - colW / 2).toFixed(1)}" y="${padT}" width="${colW.toFixed(1)}" height="${plotH}" fill="transparent" />
                    </g>
                `;
            })
            .join("");

        const srRows = dates
            .map((d, i) => `<tr><td>${esc(d)}</td><td>${sVals[i] === null ? "—" : sVals[i]}</td><td>${aVals[i] === null ? "—" : aVals[i]}</td></tr>`)
            .join("");

        wrap.innerHTML = `
            <svg viewBox="0 0 ${W} ${H}" class="w-full h-[196px]" role="img" aria-label="Signups and ATS leads trend for range ${esc(state.range)}">
                ${gridLines}
                ${buildPath(sVals, "analytics-series-primary")}
                ${buildPath(aVals, "analytics-series-secondary")}
                ${xLabels}
                ${hitTargets}
            </svg>
            <table class="sr-only">
                <caption>Signups and ATS leads over time (${esc(state.range)})</caption>
                <thead><tr><th>Date</th><th>Signups</th><th>ATS Leads</th></tr></thead>
                <tbody>${srRows}</tbody>
            </table>
        `;

        wrap.querySelectorAll(".analytics-point-group").forEach((g) => {
            g.addEventListener("mousemove", (evt) => {
                showTooltip(
                    evt,
                    `<div><strong>${esc(g.dataset.date)}</strong></div><div>Signups: ${esc(g.dataset.signups)}</div><div>ATS Leads: ${esc(g.dataset.ats)}</div>`
                );
            });
            g.addEventListener("mouseleave", hideTooltip);
        });
    }

    function renderBreakdownChart() {
        const wrap = document.getElementById("chart-breakdown-wrap");
        if (!wrap) return;
        const breakdowns = state.coreData?.breakdowns || {};
        const items = breakdowns[state.activeBreakdown] || [];

        if (!items.length) {
            wrap.innerHTML = `<p class="font-body-sm text-[12px] text-on-surface-variant text-center py-10">No ${esc(state.activeBreakdown.replace("_", " "))} records in this window.</p>`;
            return;
        }

        const total = items.reduce((acc, it) => acc + (it.count || 0), 0) || 1;
        const maxVal = Math.max(1, ...items.map((it) => it.count || 0));
        const W = 520;
        const rowH = 34;
        const padL = 128;
        const padR = 54;
        const padT = 8;
        const H = Math.max(160, padT * 2 + items.length * rowH);
        const barMaxW = W - padL - padR;

        const bars = items
            .map((it, idx) => {
                const y = padT + idx * rowH;
                const w = Math.max(4, (it.count / maxVal) * barMaxW);
                const pct = ((it.count / total) * 100).toFixed(1);
                const label = String(it.label || "").replace(/_/g, " ");
                return `
                    <g class="analytics-bar-group" data-label="${esc(label)}" data-count="${esc(it.count)}" data-pct="${pct}">
                        <text x="${padL - 10}" y="${y + 18}" text-anchor="end" class="analytics-bar-label">${esc(label)}</text>
                        <rect x="${padL}" y="${y + 5}" width="${barMaxW}" height="18" rx="4" class="analytics-bar-track" />
                        <rect x="${padL}" y="${y + 5}" width="${w.toFixed(1)}" height="18" rx="4" class="analytics-bar-fill analytics-transition" />
                        <text x="${padL + barMaxW + 8}" y="${y + 18}" class="analytics-axis-text">${esc(it.count)}</text>
                    </g>
                `;
            })
            .join("");

        const srRows = items
            .map((it) => `<tr><td>${esc(it.label)}</td><td>${esc(it.count)}</td></tr>`)
            .join("");

        wrap.innerHTML = `
            <svg viewBox="0 0 ${W} ${H}" class="w-full" style="height:${Math.min(220, H)}px" role="img" aria-label="${esc(state.activeBreakdown.replace("_", " "))} breakdown horizontal bar chart">
                ${bars}
            </svg>
            <table class="sr-only">
                <caption>${esc(state.activeBreakdown.replace("_", " "))} breakdown</caption>
                <thead><tr><th>Category</th><th>Count</th></tr></thead>
                <tbody>${srRows}</tbody>
            </table>
        `;

        wrap.querySelectorAll(".analytics-bar-group").forEach((g) => {
            g.addEventListener("mousemove", (evt) => {
                showTooltip(evt, `<strong>${esc(g.dataset.label)}</strong>: ${esc(g.dataset.count)} (${esc(g.dataset.pct)}%)`);
            });
            g.addEventListener("mouseleave", hideTooltip);
        });
    }

    async function fetchSection(section, refresh, seq) {
        setSectionSkeleton(section);
        const params = new URLSearchParams({ range: state.range, sections: section });
        if (refresh) params.set("refresh", "1");
        try {
            const resp = await fetch(`${apiBase}?${params.toString()}`, {
                headers: { Accept: "application/json" },
                credentials: "same-origin",
            });
            if (!resp.ok) {
                throw new Error(`HTTP ${resp.status}`);
            }
            const data = await resp.json();
            if (seq !== state.reqSeq) return;
            if (section === "core") {
                state.coreData = data;
                renderCore(data);
            } else if (section === "ats") {
                state.atsData = data;
                renderAts(data);
            } else if (section === "social") {
                state.socialData = data;
                renderSocial(data);
            }
        } catch (err) {
            if (seq !== state.reqSeq) return;
            const detail = err && err.message ? ` (${err.message})` : "";
            if (section === "core") {
                const errBox = document.getElementById("band-kpis-error");
                if (errBox) {
                    const msgSpan = errBox.querySelector("span");
                    if (msgSpan) msgSpan.textContent = `Could not load core metrics${detail}.`;
                    errBox.classList.remove("hidden");
                }
                renderBandError("chart-breakdown-wrap", "core", `Failed to load core breakdown${detail}.`);
                renderBandError("band-referrals-body", "core", `Failed to load referrals${detail}.`);
                renderBandError("band-verifications-body", "core", `Failed to load verification queue${detail}.`);
                renderBandError("band-bugs-body", "core", `Failed to load bug reports${detail}.`);
                renderBandError("band-users-body", "core", `Failed to load users directory${detail}.`);
                renderBandError("band-recent-jobs-body", "core", `Failed to load recent jobs${detail}.`);
            } else if (section === "ats") {
                setMetricText(document.getElementById("kpi-ats-leads"), null, "", "Failed to fetch ATS metrics");
                setMetricText(document.getElementById("kpi-ats-avg"), null, "", "Failed to fetch ATS metrics");
                renderDeltaPill(document.getElementById("kpi-ats-delta"), null, state.range);
                renderBandError("band-ats-body", "ats", `Failed to load ATS leads${detail}.`);
                renderBandError("band-ats-leads-table", "ats", `Failed to load ATS checker emails${detail}.`);
            } else if (section === "social") {
                renderBandError("band-social-body", "social", `Failed to load social metrics${detail}.`);
            }
        }
    }

    function loadAll(refresh) {
        const seq = ++state.reqSeq;
        state.coreData = null;
        state.atsData = null;
        state.socialData = null;
        updateHeaderLinks();
        // Core loads first; ATS and social fire in parallel right after so slow ATS never blocks core
        fetchSection("core", refresh, seq);
        Promise.allSettled([
            fetchSection("ats", refresh, seq),
            fetchSection("social", refresh, seq),
        ]);
    }

    function selectRange(newRange, focusBtn) {
        if (!newRange || newRange === state.range) return;
        state.range = newRange;
        const buttons = Array.from(document.querySelectorAll(".analytics-range-btn"));
        buttons.forEach((btn) => {
            const active = btn.dataset.range === newRange;
            btn.setAttribute("aria-checked", active ? "true" : "false");
            btn.setAttribute("tabindex", active ? "0" : "-1");
            btn.className =
                "analytics-range-btn px-3 py-1.5 rounded-lg font-data-mono text-[11px] uppercase tracking-wider cursor-pointer analytics-transition " +
                (active ? "bg-primary text-on-primary font-bold" : "text-on-surface-variant hover:text-on-surface");
            if (active && focusBtn) btn.focus();
        });
        const url = new URL(window.location.href);
        url.searchParams.set("range", newRange);
        window.history.replaceState(null, "", url.toString());
        loadAll(false);
    }

    // Keyboard & click wiring for radiogroup
    const rangeGroup = document.getElementById("analytics-range-group");
    if (rangeGroup) {
        const btns = Array.from(rangeGroup.querySelectorAll(".analytics-range-btn"));
        btns.forEach((btn, idx) => {
            btn.addEventListener("click", () => selectRange(btn.dataset.range, false));
            btn.addEventListener("keydown", (evt) => {
                let next = -1;
                if (evt.key === "ArrowRight" || evt.key === "ArrowDown") next = (idx + 1) % btns.length;
                else if (evt.key === "ArrowLeft" || evt.key === "ArrowUp") next = (idx - 1 + btns.length) % btns.length;
                else if (evt.key === "Home") next = 0;
                else if (evt.key === "End") next = btns.length - 1;
                if (next >= 0) {
                    evt.preventDefault();
                    selectRange(btns[next].dataset.range, true);
                }
            });
        });
    }

    // Breakdown tab switching
    document.querySelectorAll(".breakdown-tab-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
            state.activeBreakdown = btn.dataset.breakdown;
            document.querySelectorAll(".breakdown-tab-btn").forEach((b) => {
                const active = b.dataset.breakdown === state.activeBreakdown;
                b.setAttribute("aria-selected", active ? "true" : "false");
                b.className =
                    "breakdown-tab-btn px-2.5 py-1 rounded-lg font-data-mono text-[11px] cursor-pointer analytics-transition " +
                    (active ? "bg-primary text-on-primary font-bold" : "text-on-surface-variant hover:text-on-surface");
            });
            renderBreakdownChart();
        });
    });

    // Refresh button
    const refreshBtn = document.getElementById("analytics-refresh-btn");
    if (refreshBtn) {
        refreshBtn.addEventListener("click", () => loadAll(true));
    }

    // Users Directory search/filter controls
    const usersSearchEl = document.getElementById("users-dir-search");
    const usersFilterEl = document.getElementById("users-dir-filter");
    if (usersSearchEl) {
        usersSearchEl.addEventListener("input", () => renderUsersDirectory(state.coreData?.directory?.users || []));
    }
    if (usersFilterEl) {
        usersFilterEl.addEventListener("change", () => renderUsersDirectory(state.coreData?.directory?.users || []));
    }

    // ATS Checker Emails directory search/scope controls
    const atsSearchEl = document.getElementById("ats-dir-search");
    const atsScopeEl = document.getElementById("ats-dir-scope");
    if (atsSearchEl) {
        atsSearchEl.addEventListener("input", () => renderAtsDirectory(state.atsData?.ats || {}));
    }
    if (atsScopeEl) {
        atsScopeEl.addEventListener("change", () => renderAtsDirectory(state.atsData?.ats || {}));
    }

    // Delegated per-band Retry buttons
    root.addEventListener("click", (evt) => {
        const retryBtn = evt.target.closest("[data-retry-section]");
        if (!retryBtn) return;
        fetchSection(retryBtn.dataset.retrySection, true, state.reqSeq);
    });

    loadAll(false);
})();

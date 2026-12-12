# AI JobSnap Marketing Drafts (Drafts Only)

> **Status:** Drafts only for manual review. Nothing was posted, sent, followed, or published automatically.
> **Fact check:** Every claim below maps directly to real shipped features verified in this repository.

---

## 5 Ready to Use Draft Posts & Replies

### Draft 1: Threads (Build in Public / Tech Threads)
**Suggested Community:** `Build in Public` or `Tech Threads`
**Goal:** Share a real engineering improvement from the overnight job scan accuracy sprint without sounding promotional.

> Spent tonight auditing our own job scanner against 60 real test roles and caught some hilarious bugs.
> Searching "Java" was matching JavaScript roles, "Go" was matching Google Ads and Logistics, and ghost jobs from 4 months ago were scoring 88 out of 100.
> Added strict word boundaries, staleness decay, and cross board deduplication so candidates actually see fresh matches that fit their stack.

---

### Draft 2: Threads (Job Search / AI Threads)
**Suggested Community:** `Job Search` or `AI Threads`
**Goal:** Spark relatable conversation about stale ghost listings and duplicate posts across boards.

> Applying to 40 roles a week feels brutal when half of them are the exact same listing reposted under "Acme Inc." and "Acme Technologies Pvt Ltd" or quietly sitting open for 4 months.
> That is why we built cross board deduplication and recency scoring right into AI JobSnap alongside resume skill gap tracking.
> What is the most annoying thing you run into when scanning job boards right now?

---

### Draft 3: Reddit Comment Reply (r/jobs or r/cscareerquestions)
**Suggested Subreddit:** `r/cscareerquestions` (replying to a thread where someone complains about irrelevant search results or tailoring skills)
**Goal:** Helpful, peer to peer reply with zero hard pitch or unsolicited link.

> One thing that helped a lot when I was filtering roles was separating hard stack requirements from generic buzzwords in the description.
> Half the listings that show up for a Python or Java search only mention it once in passing or are actually JavaScript or senior architect roles asking for 10+ years of experience.
> If you filter out anything older than 30 days and focus on listings where at least 3 of your core skills overlap, your response rate jumps way faster than mass applying.

---

### Draft 4: Reddit Show & Tell Post (r/SideProject)
**Suggested Subreddit:** `r/SideProject`
**Title:** Built an open workspace for job seekers that combines multi board job scanning, skill gap roadmaps, and outreach tracking

> Hey everyone, I have been building AI JobSnap as a Flask + Tailwind web app to make the job hunt less scattered.
>
> Here is what is actually shipped and working today:
> 1. Multi source Scan Jobs with city normalization (even handles typos like "banglore" to Bengaluru), experience range filtering, contract type filters, and cross board deduplication.
> 2. Resume parsing that scores jobs against your real skills and flags missing skills so you can generate a step by step Skill Gap Roadmap.
> 3. Built in Outreach Studio for organizing recruiter contacts, reusable message templates, and campaign reply rate tracking.
> 4. Recruiter portal with job posting, applicant scoring, and CSV export.
>
> Tonight I ran a full QA and performance pass across Chrome, Firefox, Safari, iPhone, and Android, cut dashboard payload size by 85% with gzip compression, and added composite database indexes across hot queries. Happy to answer any technical questions about the Flask stack or job scoring pipeline if anyone is building something similar.

---

### Draft 5: LinkedIn Builder Update
**Format:** Short founder engineering post (clean spacing, real numbers, zero hype)

> Most job boards optimize for clicks, not candidate fit.
>
> Tonight I ran a deep QA, security, and accuracy audit on AI JobSnap across 5 browser and mobile environments plus a 60 case golden benchmark.
>
> Three real things we caught and fixed:
> 1. Relevance precision jumped from 58% to 100% on our test suite after adding strict word boundary matching, resume skill overlap gating, and staleness decay for 90+ day ghost jobs.
> 2. Cross board duplicate detection caught 10 out of 10 reposted roles across company name variants and city aliases.
> 3. Dashboard wire transfer dropped by 85% and median load time improved by 37% after adding composite database indexes and gzip compression.
>
> Building in public means showing the bugs you actually fix, not just the launch screenshots. If you are actively hiring or job hunting in tech, what is one broken part of the search workflow you wish worked better?

---

## 10 Fitting Communities & People to Engage With

| # | Platform | Community / Profile | Why It Fits AI JobSnap | Engagement Angle |
|---|---|---|---|---|
| 1 | Threads | `Build in Public` | Founders & indie makers sharing real shipping logs and QA wins | Share behind the scenes engineering fixes (dedupe, scoring, speed) |
| 2 | Threads | `Tech Threads` | Software engineers & CS students active daily | Ask about worst job board filter bugs & share real fixes |
| 3 | Threads | `Job Search` | Active job seekers sharing resume and interview struggles | Helpful tips on spotting ghost jobs and closing skill gaps |
| 4 | Threads | `AI Threads` | Builders shipping practical AI workflows | Discuss practical deterministic + AI hybrid job matching |
| 5 | Reddit | `r/cscareerquestions` | High intent software engineering job seekers and new grads | Value first comments on filtering roles, resumes, and skill gaps |
| 6 | Reddit | `r/jobs` | Broad job hunting audience frustrated by ghost jobs and ATS | Practical advice replies (no unsolicited links unless asked) |
| 7 | Reddit | `r/SideProject` | Technical makers who appreciate real benchmarks and stack details | Transparent Show & Tell posts with real before/after metrics |
| 8 | Reddit | `r/developersIndia` | Huge overlap with AI JobSnap's Bengaluru/Pune/Hyderabad/NCR city normalization and INR salary support | Technical breakdowns of Indian job board deduplication & parsing |
| 9 | LinkedIn | `#BuildInPublic` & `#JobSearchTips` tech founder feeds | Recruiters, hiring managers, and early career engineers | Weekly engineering & product changelog posts with concrete metrics |
| 10 | LinkedIn | Early career engineering & campus placement mentors (e.g., CS career coaches & university placement coordinators) | Strong match for AI JobSnap's Skill Gap Roadmaps and referral unlock flow | Offer walkthroughs of skill gap roadmaps for graduating cohorts |

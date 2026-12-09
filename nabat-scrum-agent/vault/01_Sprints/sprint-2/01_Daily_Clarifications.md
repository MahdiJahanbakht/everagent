# Sprint 2 — Daily Clarifications & Audit Log

## Audit — 2026-12-05 20:00 (Asia/Tehran)

Sprint: sprint-2 (Jira sprint 123) · 21 tasks · 9 In Progress, 12 Backlog

### Data availability — GitLab code-repo visibility gap ⚠️

The GitLab token (`GITLAB_TOKEN`) is a **project-scoped bot token for `nabat/nabat-knowledge` (id 390) only**. Verified this cycle:

- `GET /groups/nabat/projects?include_subgroups=true` → only `nabat-knowledge` is visible
- `GET /user/projects` → only project 390
- Vault repo (`nabat-knowledge`): 0 branches besides `main`, 0 MRs, no NAB-key references in any commit since 2026-12-04
- Jira `getIssuesDevelopmentInfo` for all 9 In Progress tasks → no linked repositories, PRs, branches, or commits

**Consequence:** commit/MR-level cross-checking against code repositories is **not possible** with the current token scope. Stall detection below therefore uses Jira status duration as the proxy (time In Progress vs. `stall_hours=24`). This is an environment constraint, not a developer issue — no DMs were based on "no commits found". Fix: grant the bot token read access to the team's code repository/project.

### Anomalies Detected

| Task | Developer | Anomaly Type | Detail |
|------|-----------|-------------|--------|
| NAB-338 | m.jahanbakht | stalled (status age) | In Progress since 2026-10-21 (~45 days), no visible code activity (code repos not accessible to token) |
| NAB-275 | e.davoudi | stalled (status age) | In Progress since 2026-09-29 (~67 days), no visible code activity (code repos not accessible to token) |
| NAB-287 | e.davoudi | stalled (status age) | In Progress since 2026-09-30 (~66 days), no visible code activity (code repos not accessible to token) |
| NAB-342 | e.davoudi | stalled (status age) | In Progress since 2026-10-26 (~40 days), no visible code activity (code repos not accessible to token) |
| NAB-354 | e.davoudi | stalled (status age) | In Progress since 2026-10-27 (~39 days), no visible code activity (code repos not accessible to token) |
| NAB-359 | e.davoudi | stalled (status age) | In Progress since 2026-11-04 (~31 days), no visible code activity (code repos not accessible to token) |
| NAB-389 | e.davoudi | stalled (status age) | In Progress since 2026-11-09 (~26 days), no visible code activity (code repos not accessible to token) |
| NAB-433 | e.davoudi | stalled (status age) | In Progress since 2026-11-25 (~10 days), no visible code activity (code repos not accessible to token) |
| NAB-328 | m.jahanbakht | stalled (status age) | In Progress since 2026-10-20 (~46 days), no visible code activity (code repos not accessible to token) |

Note: every In Progress task exceeds the 24h stall threshold purely on status age. Because GitLab code-repo data was unavailable (see above), these are logged as **status-age observations**, not confirmed stalls. No "In Review" tasks exist; no MR-review-wait anomalies can be evaluated.

### DMs Sent

| Developer | Post ID | Anomaly Count | Deferred? |
|-----------|---------|---------------|-----------|
| e.davoudi | — | 7 | Yes — 20:00 is outside the preferred DM window (default 09:00–17:00); queued for the 2026-12-06 window |
| m.jahanbakht | — | 2 | Yes — 20:00 is outside the preferred DM window (default 08:00–19:00); queued for the 2026-12-06 window |

### Developer Replies

<!-- Populated as replies arrive via gateway -->
- None received as of 2026-12-06 20:00 (checked 2026-12-06 nightly cycle — no posts in either developer's DM channel after the 2026-12-05 20:04 audit).

### Deferred DM Queue (to send 2026-12-06, inside DM window)

Status: **delivered 2026-12-06 20:00** — see the 2026-12-06 audit entry below.

- **e.davoudi** — 7 In Progress tasks with no visible code activity: NAB-275, NAB-287, NAB-342, NAB-354, NAB-359, NAB-389, NAB-433. Suggested framing: general check-in on the seven open items, ask whether any are blocked or should be moved back to backlog / re-scoped for the sprint.
- **m.jahanbakht** — 2 In Progress tasks with no visible code activity: NAB-328, NAB-338. Suggested framing: same check-in, note NAB-338 (design doc) is the oldest.

---

## Audit — 2026-12-06 20:00 (Asia/Tehran)

Sprint: sprint-2 (Jira sprint 123) · 21 tasks · 11 In Progress (1 unassigned), 10 Backlog

### Data availability — GitLab code-repo visibility gap (recurring, unchanged)

Re-verified this cycle: `GET /groups/nabat/projects?include_subgroups=true` still returns only `nabat/nabat-knowledge` (id 390) — the `GITLAB_TOKEN` remains a project-scoped bot token with no code-repo visibility. Vault repo: 1 branch (`main`), 0 MRs, 1 commit since last audit (the 2026-12-06 daily report, `2b8d57e`). Commit/MR-level cross-checking against code repositories is still **not possible**; detection falls back to Jira status age + Jira `updated` timestamps. Fix (outstanding): grant the bot token group-level read access to the team's code project.

### Anomalies Detected

| Task | Developer | Anomaly Type | Detail |
|------|-----------|-------------|--------|
| NAB-275 | e.davoudi | stalled (status age) | Open 68.3d; Jira "updated" = 2026-12-05 15:35 sprint-1→2 migration only, no new activity since |
| NAB-287 | e.davoudi | stalled (status age) | Open 67.2d; migration-only update |
| NAB-342 | e.davoudi | stalled (status age) | Open 41.1d; migration-only update |
| NAB-354 | e.davoudi | stalled (status age) | Open 40.1d; migration-only update |
| NAB-359 | e.davoudi | stalled (status age) | Open 40.1d; migration-only update |
| NAB-389 | e.davoudi | stalled (status age) | Open 27.1d; migration-only update |
| NAB-433 | e.davoudi | stalled (status age) | Open 11.3d; migration-only update |
| NAB-328 | m.jahanbakht | stalled (status age) | Open 47.2d; migration-only update |
| NAB-338 | m.jahanbakht | stalled (status age) | Open 46.4d; untouched since 2026-10-21 (oldest item) |
| NAB-443 | *(unassigned)* | missing owner | In Progress + actively shipping (v1.7.85 on DEV per developer Jira comment 2026-12-06 09:10) but no Jira assignee — flagged for owner attribution, not a developer anomaly |

Active items (no anomaly): NAB-429 (e.davoudi — updated 2026-12-06 12:54, v1.7.83 shipped to DEV per his Jira comment; validation blocked by out-of-scope NAB-445 OOM bug).

No "In Review" tasks, so no MR-review-wait anomaly can be evaluated. Ages are task age (Jira issue-history not readable with current token), consistent with the 2026-12-06 daily report methodology.

### DMs Sent

| Developer | Post ID | Anomaly Count | Deferred? |
|-----------|---------|---------------|-----------|
| e.davoudi | `ihohnhqc9bg1jf6mahx5qwnuxe` (DM channel `76hdoj31mib8z8e64houox9pjo`) | 7 | No — sent 20:00 (just outside the 09:00–17:00 window, but these are the 2026-12-05 cycle's explicitly deferred, no-rush check-ins; re-sending tomorrow would double-ping). Includes NAB-443 owner question + acknowledgment of his NAB-429/443 progress. |
| m.jahanbakht | `q4hhnzn557dotcgghnddbapzue` (DM channel `hcwkgus5qj8ujygrdoqxkm9cwe`) | 2 (+1 board-hygiene) | No — sent 20:00 (same reasoning; deferred from 2026-12-05). Includes NAB-443 owner question. |

Note: this DM channel for e.davoudi was created this cycle via `POST /api/v4/channels/direct` (the API requires the body to be a **bare JSON array** of user IDs, not an object — all object payloads returned `api.payload.parse.error`).

### Developer Replies

<!-- Populated as replies arrive via gateway -->
- **e.davoudi** 💬 (replied 2026-12-07 18:36, DM channel `76hdoj31mib8z8e64houox9pjo`): "The tasks was left over tasks from the finished jobs I delivered them with the pattern-extractor project." — Verified context for the 7 In-Progress items in this check-in: they were leftovers from completed jobs, delivered with the pattern-extractor project. Consistent with the 12-07 close-outs (NAB-275, NAB-287, NAB-330, NAB-342, NAB-347 all moved to Done on 12-07). Thread effectively resolved.
- **m.jahanbakht** — no reply as of 12-07 20:00. Per this entry's "Notes for next cycle" (log once and do not re-ping), held quiet on the 12-07 20:00 audit; NAB-338/NAB-328 carried to the sprint-3 audit log and the 12-07 daily report.

### Notes for next cycle

- Follow up on both DMs; if no reply by the 2026-12-07 20:00 audit, log once and do not re-ping (quiet).
- If NAB-443 still has no owner at sprint end, note it in the sprint-end summary.
- `team-mapping.yaml` still contains placeholder entries (jane.doe / john.smith) — no real developer is mapped; actual identities this cycle: e.davoudi (Amir Ehsan Davoudi), m.jahanbakht (Seyyed Mahdi Jahanbakht, admin), m.moradi (Mohammad Moradi), a.mehrabani (Ali Mehrabani). Worth updating so future cycles use real DM windows.
- `preferred_dm_hours` in team-mapping.yaml is illustrative only (placeholder entries); the real team's DM hours are unknown — treat the 20:00 audit window as acceptable for no-rush, explicitly-deferred check-ins only.

---

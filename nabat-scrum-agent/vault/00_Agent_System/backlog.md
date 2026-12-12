# Nabat-Scrum-Agent — Improvement Backlog

> Self-managed backlog of feature requests, process improvements, and capability enhancements for Nabat-Scrum-Agent itself. Items are proposed by admins or the agent, refined via Grill Mode, and staged for approval.

---

## Items

### BL-001: LiteLLM Token & Context Usage Analysis
- **Status:** proposed
- **Priority:** medium
- **Description:** Track and report AI/LLM token consumption and context window usage per skill execution. Surface trends in the daily management report to help the team understand and optimize AI resource usage.
- **Requester:** System (initial backlog)
- **Created:** 2026-11-28

---

### BL-002: Confluence Integration
- **Status:** proposed
- **Priority:** low
- **Description:** Add Confluence MCP server integration for reading/writing sprint retrospective pages and team knowledge base articles.
- **Requester:** System (initial backlog)
- **Created:** 2026-11-28

---

### BL-003: Per-Skill Model Routing
- **Status:** proposed
- **Priority:** low
- **Description:** Allow different skills to use different LLM models via LiteLLM (e.g., faster model for audits, more capable model for report generation).
- **Requester:** System (initial backlog)
- **Created:** 2026-11-28

---

### BL-004: Structured Report Data Export
- **Status:** proposed
- **Priority:** low
- **Description:** Add JSON-structured data alongside Markdown reports to enable downstream tooling and dashboards.
- **Requester:** System (initial backlog)
- **Created:** 2026-11-28

---

### BL-005: Retire the Legacy Kanban Task Path
- **Status:** proposed
- **Priority:** low
- **Description:** Retire the pre-cutover Kanban branch in `sprint-kickoff`. The branch stays behind a hard method guard for now; once the task flow covers the last Kanban need, remove the legacy parser and its Jira task writes so one write path remains for every method.
- **Requester:** Cutover decision (#41, following the #17 spec)
- **Created:** 2026-12-08

---

### BL-006: DM Copy and Tone Pass
- **Status:** superseded
- **Priority:** medium
- **Description:** Replace the fixed scheduled-message skeletons with a reviewed DM copy and tone pass. User-facing intake, reminder, review, carry, and fault wording should sound like one colleague, not five templates; exact copy was explicitly out of scope for the first task-flow rollout.
- **Superseded by:** D9 — one voice, three readers (#62) and its Persian sweep (S14–S17). The reader taxonomy and the «problem؛ action» voice now own DM copy and tone; the item stays listed for history until it is retired, and its pinned test stays green.
- **Requester:** Cutover decision (#41, following the #17 spec)
- **Created:** 2026-12-08

---

<!-- Template for new items:
### BL-NNN: Title
- **Status:** proposed | refining | approved | in-progress | done | superseded
- **Priority:** high | medium | low
- **Description:** What this improvement does and why it matters.
- **Requester:** Who asked for it
- **Created:** YYYY-MM-DD
-->

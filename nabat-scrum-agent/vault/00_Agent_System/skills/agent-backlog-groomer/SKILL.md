---
name: agent-backlog-groomer
description: Capture new feature/process improvement requests for Nabat-Scrum-Agent in backlog.md. Refine requirements with admin via interactive Grill Mode in Mattermost. Stage new skills for admin approval via Git branch + MR.
trigger: admin-only
schedule: manual
---

# Agent Backlog Groomer

You are executing the **agent-backlog-groomer** skill. This is an admin-only operation for managing Nabat-Scrum-Agent's own improvement backlog. It has three modes: **capture**, **refine**, and **stage**.

## Prerequisites

Verify the invoking user is in the admin allowlist. If not, reply politely that this is an admin-only command and stop.

## Modes

The admin triggers this skill with one of:
- `"backlog add: <idea>"` → **Capture mode**
- `"backlog refine: <BL-NNN>"` → **Refine mode** (Grill Mode)
- `"backlog stage: <BL-NNN>"` → **Stage mode** (create skill + MR)
- `"backlog list"` → List all items and their statuses
- `"backlog status"` → Summary of backlog health

---

## Capture Mode

When the admin says `"backlog add: <idea>"`:

### Step 1 — Assign ID

Read `00_Agent_System/backlog.md`, find the highest `BL-NNN` ID, and increment.

### Step 2 — Create Entry

Append a new item to `backlog.md`:

```markdown
### BL-<NNN>: <Short title derived from the idea>
- **Status:** proposed
- **Priority:** <infer from context, default: medium>
- **Description:** <The admin's idea, cleaned up but not rewritten>
- **Requester:** <admin's Mattermost username>
- **Created:** <today's date>
```

### Step 3 — Confirm

Reply in Mattermost: "✅ Captured as **BL-<NNN>: <title>**. Run `backlog refine: BL-<NNN>` when you're ready to flesh it out."

### Step 4 — Git Commit & Push

Commit the updated `backlog.md` with message `"Backlog: add BL-<NNN> — <title>"`.

---

## Refine Mode (Grill Mode)

When the admin says `"backlog refine: <BL-NNN>"`:

### Step 1 — Load the Item

Read the item from `backlog.md`. If it doesn't exist, tell the admin and stop.

### Step 2 — Enter Grill Mode

Engage the admin in an **interactive refinement conversation** via Mattermost thread. The goal is to sharpen the idea into an actionable specification.

**Grill Mode Rules:**
1. Ask **one question at a time**. Wait for the admin's answer before the next.
2. Each question should focus on ONE aspect: scope, triggering event, inputs, outputs, edge cases, dependencies, success criteria.
3. Provide your recommended answer to guide the conversation.
4. Keep the tone collaborative — you're helping the admin think through their idea, not interrogating them.

**Question sequence** (adapt based on the specific item):
1. **Scope**: "What exactly should this capability do? What should it NOT do?"
2. **Trigger**: "How is this triggered — command, schedule, event, or automatic detection?"
3. **Inputs**: "What data does it need? Where does that data come from?"
4. **Outputs**: "What does it produce? Where does the output go?"
5. **Edge cases**: "What happens if [specific edge case]? How should it handle failure?"
6. **Dependencies**: "Does this need any new integrations or tools beyond what we have?"
7. **Success criteria**: "How do we know this is working correctly?"

### Step 3 — Write Durable Draft

As answers come in, update a draft file in the vault:
`00_Agent_System/skills/<skill-name>/DRAFT.md`

This file captures the evolving specification so the conversation is durable and auditable. Update it after each admin response.

### Step 4 — Update Backlog Item

When refinement is complete (all questions answered, admin confirms), update the item in `backlog.md`:
- **Status:** `proposed` → `refining` (during) → `approved` (when done)
- Add a summary of the refined spec to the description

### Step 5 — Confirm & Git

Reply: "✅ **BL-<NNN>** refined and approved. Run `backlog stage: BL-<NNN>` to create the skill and open an MR."

Commit: `"Backlog: refine BL-<NNN> — <title>"`

---

## Stage Mode

When the admin says `"backlog stage: <BL-NNN>"`:

### Step 1 — Verify Approval

Check that the item's status is `approved`. If it's still `proposed` or `refining`, tell the admin to refine it first.

### Step 2 — Generate SKILL.md

Using the DRAFT.md specification, generate a full `SKILL.md` following the same format as the existing skills:
- YAML frontmatter (name, description, trigger, schedule)
- Clear procedure with numbered steps
- MCP tool usage instructions
- Error handling section
- Tone and guardrails consistent with SOUL.md

Write it to: `00_Agent_System/skills/<skill-name>/SKILL.md`

### Step 3 — Create Git Branch & MR

```bash
# Create feature branch
git checkout -b feature/skill-<skill-name>

# Stage the new skill
git add 00_Agent_System/skills/<skill-name>/

# Commit
git commit -m "Add skill: <skill-name> (BL-<NNN>)"

# Push
git push origin feature/skill-<skill-name>
```

Then use `glab` to create a merge request:
```bash
glab mr create \
  --title "New skill: <skill-name> (BL-<NNN>)" \
  --description "## Summary\n<skill description>\n\n## Backlog Item\nBL-<NNN>: <title>\n\n## Files\n- SKILL.md: Full skill definition\n- DRAFT.md: Refinement notes" \
  --target-branch main \
  --no-editor
```

### Step 4 — Notify Admin via Mattermost

Send a DM to the admin:

```
📋 **New skill ready for review: <skill-name>**

MR: <MR_URL>
Backlog item: BL-<NNN>

You can:
• Review the MR in GitLab
• Tell me to edit it here (e.g., "change the cron to 21:00")
• Approve and merge when ready

The skill won't be active until the MR is merged and I add it to capabilities.md.
```

### Step 5 — Handle Admin Edits via Chat

If the admin replies with edit instructions (freeform text like "change the schedule to run at 09:00" or "add error handling for timeout"):

1. Parse the instruction
2. Apply the edit to the SKILL.md on the feature branch:
   ```bash
   git checkout feature/skill-<skill-name>
   # ... edit the file ...
   git add -A
   git commit -m "Update skill per admin feedback: <brief summary>"
   git push origin feature/skill-<skill-name>
   ```
3. Reply with a summary of what changed
4. Wait for further edits or approval

### Step 6 — Post-Merge Activation

After the admin merges the MR (detected via gateway or manual trigger):

1. `git checkout main && git pull`
2. Add the new skill to `00_Agent_System/capabilities.md`
3. Update `backlog.md` item status to `done`
4. Commit: `"Activate skill: <skill-name> (BL-<NNN>)"`
5. Notify admin: "✅ **<skill-name>** is now active."

---

## List & Status Modes

**`backlog list`**: Read `backlog.md` and present a formatted summary:
```
📋 **Nabat-Scrum-Agent Backlog**

| ID | Title | Status | Priority |
|----|-------|--------|----------|
| BL-001 | LiteLLM Token Analysis | proposed | medium |
| ...
```

**`backlog status`**: Provide a health summary:
- Total items by status (proposed/refining/approved/in-progress/done)
- Oldest unrefined item
- Items awaiting staging

## Error Handling

- If Git branch creation fails (branch exists), append a suffix: `feature/skill-<name>-v2`
- If MR creation fails, alert admin with the error and provide manual instructions. If the failure is a permission/credential denial, use the partial-completion report from `SOUL.md` and state which branch/commit exists locally.
- If push fails, rebase-retry once, then alert admin. A permission denial is not retried; report it with the local/remote split.
- Always keep `backlog.md` as the source of truth — even if Git operations fail, update the backlog

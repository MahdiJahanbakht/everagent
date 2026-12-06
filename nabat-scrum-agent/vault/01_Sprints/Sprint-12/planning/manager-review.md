---
schema_version: 1
template_version: 1

sprint: "Sprint-12"
sprint_number: 12
timezone: "Asia/Tehran"

primary_report:
  sent_at: "2026-11-25T09:00:00+03:30"
  message_id: "nbt-review-Sprint-12-primary"
  permalink: "https://mattermost.example/nabat/pl/primary-review-Sprint-12"
  channel_id: "management-channel"
  body_sha256: "sha256:ca4b791a0b7b1c7d9c44d25ade6891b2bf84b2f1b74dc46dda15a2a252f75a7c"
  exceptions:
    - developer: "priya.patel"
      kind: "not_ready"
      detail: "task priya.patel-T1 is still drafting"
      notified_at: "2026-11-25T09:00:00+03:30"

batches:
  - review_id: "Sprint-12:jane.doe:R1"
    developer: "jane.doe"
    round: 1
    kind: "primary"
    plan_version: "sha256:90268da4ff729dc3c3c9f7034d3e0d6ca284983169895e7bbb848177ed4c761d"
    capacity_snapshot:
      schema_version: 1
      sprint:
        name: "Sprint-12"
        number: 12
        start_date: "2026-11-29"
        end_date: "2026-12-09"
        timezone: "Asia/Tehran"
        method: "scrum"
        origin: ""
      calendar:
        source: "config-defaults"
        workdays: ["sat", "sun", "mon", "tue", "wed"]
        hours_per_day: 9
        ceremony_days: 1
        ceremony_dates: ["2026-11-29"]
        team_holidays: []
      personal_days_off: []
      counts:
        workdays: 8
        gross_hours: 72
        full_off_days: 0
        partial_off_hours: 0
        ceremony_days_used: 1
        blocked_hours: 9
        capacity_hours: 63
      planned:
        task_count: 4
        hours: 43
        headroom_hours: 20
        utilization_pct: 68.3
        overload: false
        gap_hours: 0
      overload_consent:
        consented: false
        consented_by: null
        consented_at: null
        plan_version: null
        note: null
      computed_at: "2026-11-25T08:58:00+03:30"
      computed_by: "agent"
    capacity_snapshot_hash: "sha256:bbb3efedad2db3fbf7b20e192f541337eb5ddf9b7ae0ec8888fe026466927568"
    tasks:
      - id: "jane.doe-T1"
        task_hash: "sha256:2c80850658db3e8ad8dbc4369e61bac0dba8b909f58693b923a658db04bc336e"
        decision: "accepted"
      - id: "jane.doe-T2"
        task_hash: "sha256:dc9259bde7333499337fc87f65a3b45bdbb550ce18c8830ea28283b3ac851d42"
        decision: "accepted"
      - id: "jane.doe-T3"
        task_hash: "sha256:6266f18b1cd9ee1dbbf12b1f132374f975978a729e302a62ac379591132c38fe"
        decision: "accepted"
      - id: "jane.doe-T4"
        task_hash: "sha256:fedfec2b15bed3851083c4a9522e588abb5cae1ccba67f8cb9a0b1ca5a82eaa6"
        decision: "accepted"
    report:
      sent_at: "2026-11-25T09:00:00+03:30"
      message_id: "nbt-review-Sprint-12-primary"
      permalink: "https://mattermost.example/nabat/pl/primary-review-Sprint-12"
      body_sha256: "sha256:ca4b791a0b7b1c7d9c44d25ade6891b2bf84b2f1b74dc46dda15a2a252f75a7c"
    decision: "accepted"
    decided_by: "alice.admin"
    decided_at: "2026-11-25T10:14:00+03:30"
    notes: null
    late: false
    edits: []
    escalation:
      at: null
      reason: null
    consent:
      plan_version: "sha256:90268da4ff729dc3c3c9f7034d3e0d6ca284983169895e7bbb848177ed4c761d"
      capacity_snapshot_hash: "sha256:bbb3efedad2db3fbf7b20e192f541337eb5ddf9b7ae0ec8888fe026466927568"
      task_hashes:
        "jane.doe-T1": "sha256:2c80850658db3e8ad8dbc4369e61bac0dba8b909f58693b923a658db04bc336e"
        "jane.doe-T2": "sha256:dc9259bde7333499337fc87f65a3b45bdbb550ce18c8830ea28283b3ac851d42"
        "jane.doe-T3": "sha256:6266f18b1cd9ee1dbbf12b1f132374f975978a729e302a62ac379591132c38fe"
        "jane.doe-T4": "sha256:fedfec2b15bed3851083c4a9522e588abb5cae1ccba67f8cb9a0b1ca5a82eaa6"

  - review_id: "Sprint-12:mark.lee:R1"
    developer: "mark.lee"
    round: 1
    kind: "primary"
    plan_version: "sha256:732669c16f9bf705fcc387f7e769b3f43a4d086b84587c2cee509aaefb45ea6a"
    capacity_snapshot:
      schema_version: 1
      sprint:
        name: "Sprint-12"
        number: 12
        start_date: "2026-11-29"
        end_date: "2026-12-09"
        timezone: "Asia/Tehran"
        method: "scrum"
        origin: ""
      calendar:
        source: "config-defaults"
        workdays: ["sat", "sun", "mon", "tue", "wed"]
        hours_per_day: 9
        ceremony_days: 1
        ceremony_dates: ["2026-11-29"]
        team_holidays: []
      personal_days_off:
        - date: "2026-12-01"
          hours: 9
          kind: "full"
          reason: "family event"
          source: "self"
        - date: "2026-12-02"
          hours: 9
          kind: "full"
          reason: "family event"
          source: "self"
      counts:
        workdays: 8
        gross_hours: 72
        full_off_days: 2
        partial_off_hours: 0
        ceremony_days_used: 1
        blocked_hours: 27
        capacity_hours: 45
      planned:
        task_count: 3
        hours: 51
        headroom_hours: -6
        utilization_pct: 113.3
        overload: true
        gap_hours: 6
      overload_consent:
        consented: true
        consented_by: "mark.lee"
        consented_at: "2026-11-25T08:50:00+03:30"
        plan_version: "sha256:732669c16f9bf705fcc387f7e769b3f43a4d086b84587c2cee509aaefb45ea6a"
        note: "accepted the 6h gap"
      computed_at: "2026-11-25T08:58:00+03:30"
      computed_by: "agent"
    capacity_snapshot_hash: "sha256:2178b27cfc03cef11de7f627874c65a4ff1c9e135657fc7f37e6e10f09eef1ab"
    tasks:
      - id: "mark.lee-T1"
        task_hash: "sha256:58bab2ef7e0df82cbe5933058414e01216849088ed39bb3212f02f30df410e45"
        decision: "sent_back"
      - id: "mark.lee-T2"
        task_hash: "sha256:a55a5cc2ee1e349ac5fe33283f4708f6db50e8af0e432145df84fa9dda9092f8"
        decision: "sent_back"
      - id: "mark.lee-T3"
        task_hash: "sha256:9d4996650edb457d17eb0869f7a7e8473770e154603eedd731e89f71eb97062a"
        decision: "sent_back"
    report:
      sent_at: "2026-11-25T09:00:00+03:30"
      message_id: "nbt-review-Sprint-12-primary"
      permalink: "https://mattermost.example/nabat/pl/primary-review-Sprint-12"
      body_sha256: "sha256:ca4b791a0b7b1c7d9c44d25ade6891b2bf84b2f1b74dc46dda15a2a252f75a7c"
    decision: "sent_back"
    decided_by: "alice.admin"
    decided_at: "2026-11-25T10:40:00+03:30"
    notes: "T3 is too large; split it and resubmit."
    late: false
    edits: []
    escalation:
      at: null
      reason: null
    consent: null

  - review_id: "Sprint-12:priya.patel:R1"
    developer: "priya.patel"
    round: 1
    kind: "supplemental"
    plan_version: "sha256:713c07c6c204e797a19808e8e8a928d9c81a1ff550df2a988b4affbc27e1e3d1"
    capacity_snapshot:
      schema_version: 1
      sprint:
        name: "Sprint-12"
        number: 12
        start_date: "2026-11-29"
        end_date: "2026-12-09"
        timezone: "Asia/Tehran"
        method: "scrum"
        origin: ""
      calendar:
        source: "config-defaults"
        workdays: ["sat", "sun", "mon", "tue", "wed"]
        hours_per_day: 9
        ceremony_days: 1
        ceremony_dates: ["2026-11-29"]
        team_holidays: []
      personal_days_off:
        - date: "2026-11-30"
          hours: 9
          kind: "full"
          reason: "personal leave"
          source: "self"
      counts:
        workdays: 8
        gross_hours: 72
        full_off_days: 1
        partial_off_hours: 0
        ceremony_days_used: 1
        blocked_hours: 18
        capacity_hours: 54
      planned:
        task_count: 1
        hours: 5
        headroom_hours: 49
        utilization_pct: 9.3
        overload: false
        gap_hours: 0
      overload_consent:
        consented: false
        consented_by: null
        consented_at: null
        plan_version: null
        note: null
      computed_at: "2026-11-26T08:58:00+03:30"
      computed_by: "agent"
    capacity_snapshot_hash: "sha256:81791f059cdf86e667e668be13d3743aedcf729f132fd2d06ed26a3f0eee758f"
    tasks:
      - id: "priya.patel-T1"
        task_hash: "sha256:28c3119794f5a64c65899b2c28d2df5868d8627071da95390adc2bf01b09b1a0"
        decision: "accepted"
    report:
      sent_at: "2026-11-26T09:00:00+03:30"
      message_id: "nbt-review-Sprint-12-priya-R1"
      permalink: "https://mattermost.example/nabat/pl/supplemental-priya-Sprint-12"
      body_sha256: "sha256:992ec16365776efcf33a71e840bcacb26b39170de920a690c3ac4ef200bdd4e9"
    decision: "accepted"
    decided_by: "alice.admin"
    decided_at: "2026-11-26T11:00:00+03:30"
    notes: null
    late: false
    edits: []
    escalation:
      at: null
      reason: null
    consent:
      plan_version: "sha256:713c07c6c204e797a19808e8e8a928d9c81a1ff550df2a988b4affbc27e1e3d1"
      capacity_snapshot_hash: "sha256:81791f059cdf86e667e668be13d3743aedcf729f132fd2d06ed26a3f0eee758f"
      task_hashes:
        "priya.patel-T1": "sha256:28c3119794f5a64c65899b2c28d2df5868d8627071da95390adc2bf01b09b1a0"

report_log:
  - review_id: "Sprint-12:primary"
    at: "2026-11-25T09:00:00+03:30"
    kind: "primary_report"
    sha256: "sha256:ca4b791a0b7b1c7d9c44d25ade6891b2bf84b2f1b74dc46dda15a2a252f75a7c"
    text: |
      # Sprint-12 planning — manager review

      Sprint: Sprint-12 · 2026-11-29 → 2026-12-09 · scrum
      Report: 2026-11-25 09:00 · developers 3 · tasks 7 · hours 94h · capacity 108h
      Overload: 1 · not ready: 1

      ## jane.doe — Jane Doe

      Capacity 63h · planned 43h · utilization 68.3% · headroom 20h · overload consent not needed
      Review: round 1 · 4 tasks · 43h

      | Task | Hours | Origin | Dedup | Flags |
      |---|---|---|---|---|
      | jane.doe-T1 Add SSO callback validation | 6h | sprint-plan | clear | — |
      | jane.doe-T2 Document billing webhook retry policy | 4h | peer-assigned | update_existing PROJ-118 | — |
      | jane.doe-T3 Fix flaky checkout tests | 9h | sprint-plan | clear | — |
      | jane.doe-T4 Migrate the session store to Redis | 24h | sprint-plan | clear | — |

      Decision: `accept jane.doe` · `edit <task-id> <field> <value>` · `send-back jane.doe <note>`

      ## mark.lee — Mark Lee

      Capacity 45h · planned 51h · utilization 113.3% · gap 6h · overload consent: consented 2026-11-25 08:50
      Review: round 1 · 3 tasks · 51h

      | Task | Hours | Origin | Dedup | Flags |
      |---|---|---|---|---|
      | mark.lee-T1 Harden the export endpoint | 9h | sprint-plan | clear | — |
      | mark.lee-T2 Add audit log retention job | 12h | sprint-plan | clear | — |
      | mark.lee-T3 Rework the reporting data model | 30h | sprint-plan | clear | overload |

      Decision: `accept mark.lee` · `edit <task-id> <field> <value>` · `send-back mark.lee <note>`

      ## Exceptions

      - priya.patel — not submitted; task priya.patel-T1 is still drafting. An individual DM has been sent.

      ## Commands

      `accept <developer>` · `accept all` · `edit <task-id> <field> <value>` ·
      `send-back <developer> <note>` · `cancel <task-id> <reason>` · `status`

      Consent before 2026-11-29 00:05 avoids a late flag. There is no auto-approval.

  - review_id: "Sprint-12:mark.lee:R1"
    at: "2026-11-25T10:40:00+03:30"
    kind: "decision_notice"
    sha256: "sha256:4393d67d3525774ae6ba2fe6a6f70e318cd4e3b688ef11df1e03169ba4e982f9"
    text: |
      # Decision — Sprint-12:mark.lee:R1

      Sent back by alice.admin · round 1 of 3 · 3 tasks · 51h
      Note: T3 is too large; split it and resubmit.

      mark.lee has been DM'd. The batch stays frozen until resubmission.

  - review_id: "Sprint-12:priya.patel:R1"
    at: "2026-11-26T09:00:00+03:30"
    kind: "supplemental_report"
    sha256: "sha256:992ec16365776efcf33a71e840bcacb26b39170de920a690c3ac4ef200bdd4e9"
    text: |
      # Sprint-12 planning — supplemental review: priya.patel

      Capacity 54h · planned 5h · utilization 9.3% · headroom 49h
      Review: round 1 · 1 task · 5h

      | Task | Hours | Origin | Dedup | Flags |
      |---|---|---|---|---|
      | priya.patel-T1 Add the invoice PDF export | 5h | sprint-plan | clear | — |

      Decision: `accept priya.patel` · `edit <task-id> <field> <value>` ·
      `send-back priya.patel <note>`

      This is a supplemental batch, not a second primary report.

created_at: "2026-11-25T09:00:00+03:30"
updated_at: "2026-11-26T11:00:00+03:30"
---

# Manager Review — Sprint-12

> Consent record for Sprint-12 (12). Admin-only; not posted to the team channel.
> Generated from frontmatter. Updated 2026-11-26T11:00:00+03:30.

## Summary

| Field | Value |
|---|---|
| Sprint | Sprint-12 (12) |
| Primary report | 2026-11-25T09:00:00+03:30 · [thread](https://mattermost.example/nabat/pl/primary-review-Sprint-12) |
| Developers in report | 3 |
| Batches | 3 (2 accepted, 1 sent back, 0 open) |
| Exceptions | 1 |
| Late consents | 0 |

## Batches

### Sprint-12:jane.doe:R1 — jane.doe — accepted

| Field | Value |
|---|---|
| Kind / round | primary / 1 |
| Plan version | sha256:90268da4ff729dc3c3c9f7034d3e0d6ca284983169895e7bbb848177ed4c761d |
| Capacity | 63h · planned 43h · gap 0h |
| Overload consent | false |
| Decision | accepted · alice.admin · 2026-11-25T10:14:00+03:30 |
| Late | false |

#### Tasks

| Task | Hours | Task hash | Decision |
|---|---|---|---|
| jane.doe-T1 | 6h | sha256:2c80850658db3e8ad8dbc4369e61bac0dba8b909f58693b923a658db04bc336e | accepted |
| jane.doe-T2 | 4h | sha256:dc9259bde7333499337fc87f65a3b45bdbb550ce18c8830ea28283b3ac851d42 | accepted |
| jane.doe-T3 | 9h | sha256:6266f18b1cd9ee1dbbf12b1f132374f975978a729e302a62ac379591132c38fe | accepted |
| jane.doe-T4 | 24h | sha256:fedfec2b15bed3851083c4a9522e588abb5cae1ccba67f8cb9a0b1ca5a82eaa6 | accepted |

#### Edits

_None._

#### Consent

```yaml
plan_version: "sha256:90268da4ff729dc3c3c9f7034d3e0d6ca284983169895e7bbb848177ed4c761d"
capacity_snapshot_hash: "sha256:bbb3efedad2db3fbf7b20e192f541337eb5ddf9b7ae0ec8888fe026466927568"
task_hashes:
  "jane.doe-T1": "sha256:2c80850658db3e8ad8dbc4369e61bac0dba8b909f58693b923a658db04bc336e"
  "jane.doe-T2": "sha256:dc9259bde7333499337fc87f65a3b45bdbb550ce18c8830ea28283b3ac851d42"
  "jane.doe-T3": "sha256:6266f18b1cd9ee1dbbf12b1f132374f975978a729e302a62ac379591132c38fe"
  "jane.doe-T4": "sha256:fedfec2b15bed3851083c4a9522e588abb5cae1ccba67f8cb9a0b1ca5a82eaa6"
```

### Sprint-12:mark.lee:R1 — mark.lee — sent_back

| Field | Value |
|---|---|
| Kind / round | primary / 1 |
| Plan version | sha256:732669c16f9bf705fcc387f7e769b3f43a4d086b84587c2cee509aaefb45ea6a |
| Capacity | 45h · planned 51h · gap 6h |
| Overload consent | true (mark.lee, 2026-11-25T08:50:00+03:30) |
| Decision | sent_back · alice.admin · 2026-11-25T10:40:00+03:30 |
| Late | false |

#### Tasks

| Task | Hours | Task hash | Decision |
|---|---|---|---|
| mark.lee-T1 | 9h | sha256:58bab2ef7e0df82cbe5933058414e01216849088ed39bb3212f02f30df410e45 | sent_back |
| mark.lee-T2 | 12h | sha256:a55a5cc2ee1e349ac5fe33283f4708f6db50e8af0e432145df84fa9dda9092f8 | sent_back |
| mark.lee-T3 | 30h | sha256:9d4996650edb457d17eb0869f7a7e8473770e154603eedd731e89f71eb97062a | sent_back |

#### Edits

_None._

#### Consent

_Awaiting a new batch after resubmission._

### Sprint-12:priya.patel:R1 — priya.patel — accepted

| Field | Value |
|---|---|
| Kind / round | supplemental / 1 |
| Plan version | sha256:713c07c6c204e797a19808e8e8a928d9c81a1ff550df2a988b4affbc27e1e3d1 |
| Capacity | 54h · planned 5h · gap 0h |
| Overload consent | false |
| Decision | accepted · alice.admin · 2026-11-26T11:00:00+03:30 |
| Late | false |

#### Tasks

| Task | Hours | Task hash | Decision |
|---|---|---|---|
| priya.patel-T1 | 5h | sha256:28c3119794f5a64c65899b2c28d2df5868d8627071da95390adc2bf01b09b1a0 | accepted |

#### Edits

_None._

#### Consent

```yaml
plan_version: "sha256:713c07c6c204e797a19808e8e8a928d9c81a1ff550df2a988b4affbc27e1e3d1"
capacity_snapshot_hash: "sha256:81791f059cdf86e667e668be13d3743aedcf729f132fd2d06ed26a3f0eee758f"
task_hashes:
  "priya.patel-T1": "sha256:28c3119794f5a64c65899b2c28d2df5868d8627071da95390adc2bf01b09b1a0"
```

## Report log

### primary_report — 2026-11-25T09:00:00+03:30 — Sprint-12:primary

```text
# Sprint-12 planning — manager review

Sprint: Sprint-12 · 2026-11-29 → 2026-12-09 · scrum
Report: 2026-11-25 09:00 · developers 3 · tasks 7 · hours 94h · capacity 108h
Overload: 1 · not ready: 1

## jane.doe — Jane Doe

Capacity 63h · planned 43h · utilization 68.3% · headroom 20h · overload consent not needed
Review: round 1 · 4 tasks · 43h

| Task | Hours | Origin | Dedup | Flags |
|---|---|---|---|---|
| jane.doe-T1 Add SSO callback validation | 6h | sprint-plan | clear | — |
| jane.doe-T2 Document billing webhook retry policy | 4h | peer-assigned | update_existing PROJ-118 | — |
| jane.doe-T3 Fix flaky checkout tests | 9h | sprint-plan | clear | — |
| jane.doe-T4 Migrate the session store to Redis | 24h | sprint-plan | clear | — |

Decision: `accept jane.doe` · `edit <task-id> <field> <value>` · `send-back jane.doe <note>`

## mark.lee — Mark Lee

Capacity 45h · planned 51h · utilization 113.3% · gap 6h · overload consent: consented 2026-11-25 08:50
Review: round 1 · 3 tasks · 51h

| Task | Hours | Origin | Dedup | Flags |
|---|---|---|---|---|
| mark.lee-T1 Harden the export endpoint | 9h | sprint-plan | clear | — |
| mark.lee-T2 Add audit log retention job | 12h | sprint-plan | clear | — |
| mark.lee-T3 Rework the reporting data model | 30h | sprint-plan | clear | overload |

Decision: `accept mark.lee` · `edit <task-id> <field> <value>` · `send-back mark.lee <note>`

## Exceptions

- priya.patel — not submitted; task priya.patel-T1 is still drafting. An individual DM has been sent.

## Commands

`accept <developer>` · `accept all` · `edit <task-id> <field> <value>` ·
`send-back <developer> <note>` · `cancel <task-id> <reason>` · `status`

Consent before 2026-11-29 00:05 avoids a late flag. There is no auto-approval.
```

### decision_notice — 2026-11-25T10:40:00+03:30 — Sprint-12:mark.lee:R1

```text
# Decision — Sprint-12:mark.lee:R1

Sent back by alice.admin · round 1 of 3 · 3 tasks · 51h
Note: T3 is too large; split it and resubmit.

mark.lee has been DM'd. The batch stays frozen until resubmission.
```

### supplemental_report — 2026-11-26T09:00:00+03:30 — Sprint-12:priya.patel:R1

```text
# Sprint-12 planning — supplemental review: priya.patel

Capacity 54h · planned 5h · utilization 9.3% · headroom 49h
Review: round 1 · 1 task · 5h

| Task | Hours | Origin | Dedup | Flags |
|---|---|---|---|---|
| priya.patel-T1 Add the invoice PDF export | 5h | sprint-plan | clear | — |

Decision: `accept priya.patel` · `edit <task-id> <field> <value>` ·
`send-back priya.patel <note>`

This is a supplemental batch, not a second primary report.
```

## Metrics captured

- Families emitted by this record: `review.*`, `notify.*`, `task.updated`, `task.cancelled`.
- Every decision appends its event through the metrics contract; this file stores no metrics.

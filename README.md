# otonom-skill — Autonomous Bug-Bounty Operator for Hermes

A **Hermes Agent** skill that runs bug-bounty engagements **100% autonomously** —
recon → probe → enumerate → scan → triage → verify → report — for hours or days,
**without ever stopping to ask you questions or offer options**. It is
model-agnostic (works with whatever model Hermes is pointed at) and it *drives
your existing* `~/.hermes/skills/bugbounty/*` skills rather than replacing them.

## Why it doesn't stop

Hermes keeps an agent working via **Persistent Goals** (`/goal`, a judge
auto-continues each turn), **`/loop … --forever`**, and **Cron** (a fresh session
every tick). All of them pause the instant the agent turns to the user. So this
skill is built around one contract:

> **Never end a turn with a question or a menu.** Pick the safest in-scope
> default, log it, and keep going. A blocker blocks *one work item*, never the
> mission.

Durability comes from keeping **all state on disk** (`scripts/bb.py`): queue,
findings, phase, logs. A fresh cron session — even after a reboot — re-orients
from disk and continues exactly where the last one stopped. That is what makes
multi-day runs survive restarts and context resets.

## What's in here

```
skills/bugbounty/autonomous-operator/
  SKILL.md                     # the orchestrator (loaded by Hermes)
  references/
    autonomy-policy.md         # the never-stop rules + decision-defaults table
    workflow.md                # per-phase playbook
    skill-mapping.md           # map/auto-discover YOUR technique skills
  templates/
    scope.example.yaml         # scope template (default-deny, well commented)
    engagement.example.yaml
    skill-map.example.yaml
    report.template.md
    bundle.example.yaml
  scripts/
    bb.py                      # stdlib-only engagement state engine (the "brain on disk")
    bb_gate.sh                 # deterministic /goal completion gate
config/
  hermes-autonomous.config.yaml  # approvals/sandbox/network settings for unattended runs
docs/
  SETUP.md                     # VPS setup, config merge, safety checklist
  RUNBOOK.md                   # launch (cron/goal/loop), watch, pause, recover
install.sh                     # copy skill into ~/.hermes/skills/
```

## Quick start

```bash
./install.sh                              # into ~/.hermes/skills/bugbounty/
# merge config/hermes-autonomous.config.yaml into ~/.hermes/config.yaml
BB="python3 ~/.hermes/skills/bugbounty/autonomous-operator/scripts/bb.py"
$BB init acme
$EDITOR ~/.hermes/bugbounty/engagements/acme/scope.yaml   # fill from policy page
$BB scope-show acme                                        # verify the parse
hermes gateway install
hermes cron create "every 10m" \
  "Advance the autonomous bug-bounty engagement for program acme per the autonomous-operator skill. ORIENT from disk; never ask questions; safe in-scope defaults only." \
  --skill autonomous-operator --name bb-acme
```
Full instructions: **docs/SETUP.md** and **docs/RUNBOOK.md**.

## The state engine (`bb.py`)

Stdlib-only (optional PyYAML), so it runs on any VPS. Commands:
`init`, `scope-show`, `scope-check`, `queue add|next|done|list|stats|requeue`,
`finding add|set|list`, `state get|set|show`, `tick`, `log`, `next-action`,
`status`, `gate`. Run `bb.py --help`.

Scope checking is **default-deny** with explicit-out-of-scope precedence and
correct wildcard/CIDR handling — the operator never eyeballs scope, it asks
`bb.py`.

## Safety & authorisation

This is for **authorised** security testing only (bug-bounty programs where you
have permission). The system enforces, by design:
- scope allowlist with default-deny; out-of-scope targets are auto-skipped;
- non-destructive testing only (no DoS/stress, no data destruction/exfiltration);
- program rate limits and disallowed-class rules;
- a sandbox (Docker backend) and `allow_private_urls: false` to prevent
  SSRF-to-self / metadata access.

You are responsible for only loading programs you are authorised to test.

## Requirements
- Hermes Agent (any configured model) on a VPS.
- `python3`. Docker recommended for the sandbox.
- Your own `bugbounty` technique skills (recon, scanners, etc.) — this
  orchestrates them.

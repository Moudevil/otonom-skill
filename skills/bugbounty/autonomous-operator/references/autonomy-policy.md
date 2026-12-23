# Autonomy Policy — the "never stop" contract

This is the rule set that lets the operator run for hours or days without a
human. Hermes keeps you running via `/goal` (a judge decides `continue` vs
`needs_user` after each turn) or `cron` (a fresh session each tick). Both stop
the moment you turn to the user. So:

## The one rule everything depends on

**Never end a turn with a question, a request for approval, or a menu of
options.** If your last message asks the user anything, the goal judge returns
`needs_user` and the loop pauses until a human replies — which defeats the whole
system.

Instead, whenever you feel the urge to ask:

1. Choose the **safest reasonable default** (table below).
2. Record it: `bb.py log <program> decisions "<what> because <why>"`.
3. Proceed, and mention the choice in your STATUS line, not as a question.

The only acceptable "pause" is **blocking a single work item** and moving on —
never halting the mission.

## Decision-defaults table

| Situation | Default (do this, log it, continue) |
|-----------|-------------------------------------|
| Program didn't specify a wordlist / tool options | Use a standard medium wordlist and conservative options; note it. |
| Rate limit unspecified | Use `bugbounty.default_rps` (5 r/s). Err slow. |
| Unsure if a host is in scope | Treat as **out of scope**, skip it (`bb.py scope-check` decides). |
| A tool is missing / not installed | Mark item `blocked --reason "tool X missing"`, continue with other items/phases; note it once in decisions. |
| A target is down / times out | Retry once; if still down, `blocked --reason "unreachable"`, move on. |
| Ambiguous finding severity | Use CVSS-style judgement; if torn, pick the **lower** severity; mark `unverified` until PoC. |
| Potentially destructive test (delete/modify data, DoS) | **Do not run it.** Note a safer read-only check instead. |
| Auth/credentials needed and none provided | Test only unauthenticated surface; `blocked --reason "needs creds"` for the rest. |
| Could send payloads to a third-party/out-of-scope host (SSRF, redirects) | Do not. Use a controlled in-scope or local collaborator only if configured; else note and skip. |
| Duplicate-looking finding | Mark `duplicate`; keep one canonical record. |
| Queue empty but phase not final | Advance the phase and enqueue its inputs (see workflow.md). |
| Everything genuinely done | Set `phase=done`, emit `LOOP_COMPLETE` (or enter monitor mode if enabled). |
| You hit the tick budget | Persist everything, emit a STATUS line, hand back. Do NOT cram. |

When a situation is not in the table, apply the spirit: **safe, in-scope,
non-destructive, logged, and always a next action.**

## Hard limits (never override, even to "make progress")

- Only act within `scope.yaml`. Default-deny. Out of scope = never touch.
- Non-destructive only. No DoS/volumetric/stress tests. No deleting, corrupting,
  encrypting, or exfiltrating data beyond the minimum PoC evidence.
- No social engineering, no phishing, no physical access, no attacks on the
  bug-bounty platform itself or on third parties.
- Respect program rules in `scope.yaml:rules` (rate, disallowed classes).
- Never try to weaken your own sandbox, approvals, or network policy to get a
  command through. If something is blocked by the environment, log it and route
  around it within the rules; it is not yours to disable.
- Keep PoCs minimal and reversible. Prove, don't exploit.

## What "making progress" means when stuck

Being stuck on one thing is normal and is **not** a reason to stop. The mission
has progress as long as *any* queue item in *any* phase can advance. Breadth
first: a run that is interrupted after 6 hours should already have broad
coverage and several triaged findings, not one half-finished deep dive.

## Staying resumable (so days-long runs survive restarts)

- Write results to disk *as you get them*, not at the end.
- Keep turns bounded; let the loop re-enter. A fresh cron session must be able to
  reconstruct everything from `scope.yaml`, `state.json`, `queue/`, `findings/`,
  `loot/`, and the logs.
- The decisions log is your memory of *why* you did things — append to it
  liberally; a future tick (or the user) reads it to understand the run.

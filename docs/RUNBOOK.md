# Runbook — launching, watching, stopping

`BB` below = `python3 ~/.hermes/skills/bugbounty/autonomous-operator/scripts/bb.py`

## A. Cron-driven campaign (recommended — runs for days, survives reboots)

Each tick is a fresh Hermes session that loads state from disk, does one bounded
step, writes state back, and exits. Chained together they form a multi-day
campaign with no giant context and no turn-budget wall.

```bash
hermes gateway install      # once; keeps the scheduler alive across reboots

hermes cron create "every 10m" \
  "Advance the autonomous bug-bounty engagement for program acme by one step per the autonomous-operator skill. ORIENT from disk first. Never ask questions; pick safe in-scope defaults, log them, and keep going." \
  --skill autonomous-operator --name "bb-acme"
```
- Attach your technique skills too if you don't use discovery:
  `--skill autonomous-operator --skill subdomain-enum --skill nuclei-scan`
- Interval guidance: `every 10m` is a sane default; tighter = faster + costlier.
- Requires `approvals.cron_mode: approve` (see SETUP §2), else every tick stalls.

Manage:
```bash
hermes cron list
hermes cron run  bb-acme      # run a tick now
hermes cron pause bb-acme
hermes cron resume bb-acme
hermes cron remove bb-acme    # stop the campaign for good
```

## B. Goal-driven burst (intensive, within one session, hours)

Best when you want it to grind continuously in one long session (the "Ralph
loop"). The judge auto-continues after every turn until the gate says done.

```bash
tmux new -s bb        # so it survives your SSH disconnect
hermes chat
```
In the chat:
```
/goal Run the full autonomous bug-bounty workflow for program acme using the autonomous-operator skill until the engagement is complete. ORIENT from disk each turn. Never ask me questions; pick safe in-scope defaults and log them.
verify: the completion gate script exits 0
boundaries: only act within scope.yaml; respect rate limits; non-destructive only
stop when: scope.yaml has no in-scope entries and none can be obtained

/goal gate add bash ~/.hermes/skills/bugbounty/autonomous-operator/scripts/bb_gate.sh acme
```
- The gate makes "done" deterministic (queue empty + nothing in_progress + all
  findings triaged + phase past verify), not a guess.
- Budget: default 1000 turns (`goals.max_turns`); it auto-pauses when hit —
  `/goal resume` renews. `/goal status`, `/goal pause`, `/goal clear` to manage.
- Detach tmux with `Ctrl-b d`; reattach with `tmux attach -t bb`.

## C. Loop-driven (simple heartbeat)
```
/loop 15m Advance program acme one step per the autonomous-operator skill; ORIENT from disk; never ask questions. --forever
```
Stops on `LOOP_COMPLETE`, `/loop stop`, or when you clear it. In the classic CLI
a loop only fires while the CLI is open — for unattended, prefer cron (A).

## D. Combine (recommended for serious runs)
Use **cron** as the reboot-proof heartbeat, and have each tick set a small local
`/goal` with the gate so the tick itself grinds a few items before handing back.
Cron gives durability; the goal gives within-tick persistence.

## Watching progress (read-only, anytime)
```bash
BB status  acme          # dashboard + rewrites STATE.md
BB queue   stats acme
BB finding list  acme
tail -f ~/.hermes/bugbounty/engagements/acme/logs/decisions.log   # why it chose things
tail -f ~/.hermes/bugbounty/engagements/acme/logs/actions.log
hermes cron list && ls ~/.hermes/cron/output/                      # per-tick output
```

## Pausing / stopping
```bash
BB state set acme status paused     # operator will no-op until resumed
BB state set acme status active     # resume
hermes cron pause  bb-acme          # stop firing (keep the job)
hermes cron remove bb-acme          # stop the campaign entirely
hermes pause                        # GLOBAL emergency stop (all jobs)
hermes resume
```

## If a tick dies mid-item
Items left `in_progress` are picked up by `next-action` on the next tick, or:
```bash
BB queue requeue acme --max-attempts 3   # reset to pending; retire after 3 tries
```

## Recovering disk space (long runs fill loot/)
```bash
du -sh ~/.hermes/bugbounty/engagements/acme/loot/*
# prune raw scan dumps you no longer need; findings/ and logs/ are the keepers.
```

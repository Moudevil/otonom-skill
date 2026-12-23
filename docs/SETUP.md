# Setup — autonomous bug-bounty operator on a Hermes VPS

This gets you from "Hermes installed" to "running 100% autonomously for days".

## 0. Prerequisites
- Hermes Agent installed on the VPS, with a model configured (`hermes model`).
  The operator is model-agnostic — any provider Hermes supports works.
- `python3` on PATH (the engine is stdlib-only; PyYAML optional).
- Docker on the VPS if you use the recommended sandbox (strongly advised).
- Your existing technique skills under `~/.hermes/skills/bugbounty/…`.

## 1. Install the skill
```bash
git clone <this-repo> otonom-skill && cd otonom-skill
./install.sh                 # copies skill into ~/.hermes/skills/bugbounty/
```
Confirm Hermes sees it:
```bash
hermes skills list | grep autonomous-operator   # or: hermes skills check
```

## 2. Configure for unattended operation (the important part)
By default Hermes **stops** in unattended contexts (cron/unattended/one-shot
approvals all default to `deny`). Merge the keys from
`config/hermes-autonomous.config.yaml` into `~/.hermes/config.yaml`:

- `approvals.cron_mode: approve`
- `approvals.unattended_mode: approve`
- `approvals.single_query_mode: approve`
- `terminal.backend: docker` (sandbox — dangerous-cmd checks are contained)
- keep `approvals.deny`, the hardline blocklist, and
  `security.allow_private_urls: false` as your always-on safety floor.

Two postures:
- **Recommended:** `approvals.mode: smart` + Docker backend + the three gates =
  `approve`. Unattended, but still contained.
- **Max autonomy:** also set `approvals.mode: off` (full yolo). Only on a
  disposable sandbox you don't care about.

Validate:
```bash
hermes approvals test --tool terminal --args '{"command":"curl -s https://api.example.com"}'
```

## 3. Secrets (recon API keys, etc.)
Put API keys in `~/.hermes/.env` (chmod 600), **never** in config.yaml or scope.
Reference them from your technique skills via
`required_environment_variables`. The operator itself needs no secrets.

## 4. Create an engagement
```bash
BB="python3 ~/.hermes/skills/bugbounty/autonomous-operator/scripts/bb.py"
$BB init acme
$EDITOR ~/.hermes/bugbounty/engagements/acme/scope.yaml   # fill from policy page
$BB scope-show acme                                        # verify the parse!
$EDITOR ~/.hermes/bugbounty/engagements/acme/skill-map.yaml  # map your skills
```

## 5. (Optional) one-command bundle
```bash
cp ~/.hermes/skills/bugbounty/autonomous-operator/templates/bundle.example.yaml \
   ~/.hermes/skill-bundles/bb-auto.yaml
$EDITOR ~/.hermes/skill-bundles/bb-auto.yaml   # add your technique skills
hermes bundles reload
```

## 6. Launch — see `RUNBOOK.md`
Three supported drivers:
- **Cron** (best for days-long, survives reboots) — §Runbook A.
- **Goal** (`/goal`, best for an intensive within-session burst) — §Runbook B.
- **Loop** (`/loop … --forever`) — §Runbook C.

## 7. Keep the daemon alive
For cron-driven runs, install the gateway as a service so it survives reboots:
```bash
hermes gateway install            # user service
# on a Linux server you may prefer:
sudo hermes gateway install --system
```
Jobs live in `~/.hermes/cron/jobs.json` and survive restarts and `hermes update`.

## Safety checklist (do not skip)
- [ ] `terminal.backend: docker` (or another sandbox).
- [ ] `security.allow_private_urls: false`.
- [ ] Gateway not running as root; `~/.hermes/.env` is chmod 600.
- [ ] `scope.yaml` filled and verified with `scope-show` BEFORE launch.
- [ ] You are authorised on every program you load. Out of scope = never touch.

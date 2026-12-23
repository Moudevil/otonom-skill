# Bug-Bounty Workflow — per-phase playbook

The operator is a state machine over these phases. Each phase reads its inputs
from disk, delegates the technique to the user's `bugbounty` skills, writes
outputs to `loot/`, and feeds new in-scope work back into the queue. Scope-gating
is automatic on `queue add`; still run `scope-check` before any *active* request.

`BB` = `python3 ${HERMES_SKILL_DIR}/scripts/bb.py`.

## intake
Goal: load and validate scope, seed the queue.
1. `BB scope-show <program>` — confirm the parse matches the program policy
   (eyeball the counts printed on stderr). If `in_scope` is empty → the
   `need_scope` path in SKILL.md; do not invent targets.
2. For each in-scope **domain** and **url** root:
   `BB queue add <program> --type domain --value <root> --phase recon`.
   For in-scope **ip/cidr**: add as `--type ip --phase probe`.
3. `BB state set <program> phase recon`.

## recon
Goal: expand each root into assets. Delegate to the user's recon/subdomain skill.
- Subdomain enumeration, asset discovery, ASN/cert/DNS, wayback/CT logs, etc.
- Save raw results to `loot/subdomains.txt` (dedup, sorted).
- Add each **newly discovered** host: `BB queue add ... --type host --phase probe`
  (out-of-scope hosts are auto-skipped).
- `BB queue done <id> --status done` for the processed root.
- When no `recon`-phase items remain → `BB state set <program> phase probe`.

## probe
Goal: find live hosts and fingerprint them.
- HTTP(S) probing, status/title/tech, open ports (respect rate + non-destructive;
  no aggressive full-range scans unless the program allows).
- Save `loot/live.txt` (live URLs) and tech notes.
- Add live web hosts: `BB queue add ... --type url --phase enumerate`.
- Advance to `enumerate` when probe queue drains.

## enumerate
Goal: map attack surface per host.
- Content/endpoint discovery, directory brute (sane wordlist), JS analysis for
  endpoints/secrets, parameter discovery, API/openapi, auth surfaces.
- Save `loot/urls.txt`, `loot/params.txt`, `loot/endpoints.txt`.
- Queue interesting endpoints/params for scanning:
  `BB queue add ... --type endpoint --phase scan`.
- Advance to `scan`.

## scan
Goal: test for vulnerabilities, per allowed classes.
- Only classes allowed by `rules.allowed_vuln_classes` (empty = standard web
  classes). Typical: IDOR/BOLA, access control, XSS, SSRF, SQLi, SSTI, open
  redirect, misconfig, secrets, auth/session, CORS, file upload, RCE candidates.
- Use the user's scanner skill(s). Keep it non-destructive; throttle to the rate
  limit. No DoS, no mass exploitation.
- Each candidate → `BB finding add ... --status unverified`.
- Advance to `triage` when scan queue drains.

## triage + verify  → delegate to the `finding-validation` skill (Agents 1+2)
Goal: adversarially confirm or refute each `unverified` finding, evidence-first.
For each `unverified` finding, load and follow the **`finding-validation`** skill
(`skill_view(finding-validation)`; or `delegate_task` one subagent per finding to
run them in parallel). Pass it the finding's `.md`, its evidence in `loot/`,
`scope.yaml`, and any relevant source. It performs: evidence inventory → claim
decomposition → independent analysis → adversarial falsification → reproducibility
(R0–R4) → impact/severity → counterarguments. Then it writes the verdict back:
```
BB finding set <program> F-xxx --verdict <CONFIRMED|PARTIALLY_CONFIRMED|UNCONFIRMED|REFUTED|INCONCLUSIVE> --repro <R0..R4> --status <validated|rejected>
```
- CONFIRMED / PARTIALLY_CONFIRMED → `--status validated` (goes to report).
- REFUTED / UNCONFIRMED / INCONCLUSIVE → `--status rejected` (terminal; NOT
  reported). If a safe next test could change the verdict, note it in the `.md`
  first — but still mark `rejected` so the loop never stalls on it.
- Append the evidence matrix + counterarguments into the finding `.md`.
- When no `unverified` findings remain → advance to `report`.

## report  → delegate to the `finding-audit` skill (Agent 3)
Goal: turn each `validated` finding into a submittable, dispute-resistant report.
For each `validated` finding, load and follow the **`finding-audit`** skill
(`skill_view(finding-audit)`). It performs: deep audit → narrative strengthening
→ defensible severity (CVSS) → final report, writing into the finding `.md` using
`templates/report.template.md`. Every claim stays traceable to evidence; nothing
is inflated or fabricated. Then:
```
BB finding set <program> F-xxx --status reported
```
- When every `validated` finding is `reported` (i.e. all findings are terminal:
  reported/duplicate/false-positive/rejected) → `monitor` (if `bugbounty.monitor`)
  or `done`. The completion gate (`bb_gate.sh`) enforces exactly this.

> If the `finding-validation` / `finding-audit` skills are not installed, fall
> back to doing their steps inline per this file — but prefer the skills, which
> carry the full adversarial methodology.

## monitor  (continuous, this is what makes it run for days)
Goal: keep watching for change.
- On each tick, re-run a light `recon` pass over the roots. Any **new** asset not
  already seen → queue it at `recon`/`probe` and the machine naturally flows
  through the phases again.
- Diff against `loot/subdomains.txt`/`live.txt`; only new items create work.
- Stays in `monitor` indefinitely until the user pauses
  (`BB state set <program> status paused`) or clears the goal/cron job.

## done
Nothing pending, monitor off. Emit `LOOP_COMPLETE`. The engagement can be
resumed later; data is preserved.

---

### Keeping ticks bounded
Do roughly `bugbounty.tick_budget` meaningful actions per turn, then persist and
hand back with a STATUS line. The loop re-enters and continues. This keeps
context small, cost predictable, and the run resilient to interruption.

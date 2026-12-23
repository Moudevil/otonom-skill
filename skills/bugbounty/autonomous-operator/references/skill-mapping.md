# Mapping your existing bugbounty skills to the workflow

The operator does not reimplement recon/scanning. It **delegates** each phase to
the skills you already have under `~/.hermes/skills/bugbounty/`. There are two
ways it finds the right skill; it uses the explicit map first, then falls back to
discovery.

## 1. Explicit map (preferred, deterministic)

Each engagement has a `skill-map.yaml` (scaffolded by `bb.py init`). Fill it with
the Hermes skill names that perform each phase. Example:

```yaml
recon:     [subdomain-enum, asset-discovery]
probe:     [http-probe]
enumerate: [content-discovery, js-recon]
scan:      [nuclei-scan, idor-hunter]
triage:    [finding-validation]   # shipped: Agents 1+2 adversarial validation
verify:    [finding-validation]
report:    [finding-audit]        # shipped: Agent 3 audit + final report
```

> `finding-validation` and `finding-audit` ship with this package (installed
> alongside `autonomous-operator`). They encode the adversarial, evidence-first
> validation/audit methodology; the operator delegates each finding to them and
> acts on the verdict. Fill recon/probe/enumerate/scan with YOUR discovery and
> scanner skills.

Names are exactly as shown by `skills_list` / `hermes skills list`. Multiple
skills per phase run in listed order. Leave a phase empty to let the operator
handle it with discovery or built-in tools.

At the start of a phase the operator loads the mapped skill with
`skill_view(<name>)` and follows its Procedure, passing the engagement's `loot/`
paths and the current target(s) as inputs.

## 2. Auto-discovery (fallback)

If a phase has no mapping, the operator calls `skills_list`, filters to the
`bugbounty` category, and picks by intent using the skill `description`:

| Phase | Look for descriptions mentioning… |
|-------|-----------------------------------|
| recon | subdomain, asset/attack-surface discovery, OSINT, DNS, CT logs |
| probe | http probe, alive/live hosts, port/tech fingerprint |
| enumerate | content/dir discovery, endpoints, parameters, JS analysis, crawling |
| scan | vulnerability scan, nuclei, template, specific class (xss/ssrf/idor/sqli) |
| triage | triage, dedupe, validate, severity |
| verify | PoC, exploit-check, reproduce |
| report | report, write-up, submission |

If several match, prefer the most specific; if none match, do that phase with
built-in tools (curl, the terminal, and the user's general tooling) following
`workflow.md`, and log the choice.

## 3. Writing results back

Whatever skill runs, the operator is responsible for:
- Scope-gating every active target (`bb.py scope-check`).
- Saving raw output under the engagement's `loot/`.
- Turning results into queue items (`bb.py queue add …`) and findings
  (`bb.py finding add …`).
- Logging the delegation (`bb.py log … actions "ran <skill> on <target>"`).

This keeps the orchestration layer and your technique skills cleanly separated:
you can improve or swap a scanner skill without touching the operator.

## 4. Optional: a bundle for one-command loading

You can create a Hermes skill bundle so a single slash command loads the operator
plus your technique skills together. See `templates/bundle.example.yaml` and
`docs/SETUP.md`.

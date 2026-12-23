#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bb.py - Autonomous bug-bounty engagement state engine for the Hermes
`autonomous-operator` skill.

This is the durable "brain on disk". Hermes cron ticks and /goal turns are
stateless-ish (a cron tick is a fresh session); this script is what lets an
engagement run for hours or days: every tick reads state from disk, does the
next step, and writes state back. Nothing here needs the network or any
third-party package - standard library only, so it runs on any VPS.

Run `python3 bb.py --help` or `python3 bb.py <command> --help`.

Design rules:
  * Default-deny scope: a target is OUT of scope unless it clearly matches an
    in-scope rule, and an explicit out-of-scope rule always wins.
  * Append-only logs and JSONL queues: safe to resume after a crash.
  * No destructive operations on the target: this file only tracks state.
"""

import argparse
import datetime as _dt
import ipaddress
import json
import os
import re
import sys

# --------------------------------------------------------------------------
# Paths / roots
# --------------------------------------------------------------------------

def default_root():
    env = os.environ.get("BB_ROOT")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    return os.path.abspath(os.path.expanduser("~/.hermes/bugbounty"))


def eng_dir(root, program):
    return os.path.join(root, "engagements", program)


def now_iso():
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ts_compact():
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%d-%H%M%S")


# --------------------------------------------------------------------------
# Minimal YAML loader (stdlib fallback)
# --------------------------------------------------------------------------
# PyYAML is used when available. Otherwise a small indentation-based parser
# handles the subset used by our templates: nested mappings, block sequences
# (`- item`), scalars (str/int/float/bool/null), empty flow `[]` and `{}`.
# Scope correctness is safety-critical, so `scope-show` always prints the
# parsed result for human/agent verification.

class MiniYAMLError(Exception):
    pass


def _split_flow(inner):
    """Split a comma list that may contain quoted items. Flow scalars only."""
    out, buf, q = [], [], None
    for ch in inner:
        if q:
            buf.append(ch)
            if ch == q:
                q = None
        elif ch in ("'", '"'):
            q = ch
            buf.append(ch)
        elif ch == ",":
            out.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if "".join(buf).strip():
        out.append("".join(buf))
    return out


def _coerce_scalar(tok):
    t = tok.strip()
    if t == "" or t in ("[]", "{}"):
        return [] if t == "[]" else ({} if t == "{}" else None)
    # inline flow sequence: [a, b, "c"]
    if t[0] == "[" and t[-1] == "]":
        return [_coerce_scalar(x) for x in _split_flow(t[1:-1])]
    if (t[0] == '"' and t[-1] == '"') or (t[0] == "'" and t[-1] == "'"):
        return t[1:-1]
    low = t.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if low in ("null", "~", "none"):
        return None
    try:
        return int(t)
    except ValueError:
        pass
    try:
        return float(t)
    except ValueError:
        pass
    return t


def _strip_comment(line):
    # Remove trailing comments. A '#' only starts a comment when it is at the
    # start of content or preceded by whitespace, and not inside quotes.
    out = []
    in_s = None
    i = 0
    while i < len(line):
        c = line[i]
        if in_s:
            out.append(c)
            if c == in_s:
                in_s = None
        else:
            if c in ("'", '"'):
                in_s = c
                out.append(c)
            elif c == "#" and (i == 0 or line[i - 1] in (" ", "\t")):
                break
            else:
                out.append(c)
        i += 1
    return "".join(out).rstrip()


def _mini_parse(lines, idx, indent):
    """Parse a block at the given indent. Returns (value, next_index)."""
    # Decide list vs map by first meaningful line at this indent.
    # Peek.
    n = len(lines)
    # find first content line
    j = idx
    while j < n:
        raw = lines[j]
        if raw.strip() == "":
            j += 1
            continue
        cur_indent = len(raw) - len(raw.lstrip(" "))
        if cur_indent < indent:
            return (None, idx)  # nothing at this level
        break
    else:
        return (None, idx)

    first = lines[j]
    first_indent = len(first) - len(first.lstrip(" "))
    is_list = first.lstrip(" ").startswith("- ")

    if is_list:
        result = []
    else:
        result = {}

    i = idx
    while i < n:
        raw = lines[i]
        if raw.strip() == "":
            i += 1
            continue
        cur_indent = len(raw) - len(raw.lstrip(" "))
        if cur_indent < indent:
            break
        if cur_indent > first_indent:
            raise MiniYAMLError("bad indentation at line %d: %r" % (i + 1, raw))
        content = raw.strip()
        if is_list:
            if not content.startswith("- "):
                if content == "-":
                    # nested block under a bare dash
                    val, i2 = _mini_parse(lines, i + 1, indent + 2)
                    result.append(val)
                    i = i2
                    continue
                break
            item = content[2:].strip()
            if item == "":
                val, i2 = _mini_parse(lines, i + 1, cur_indent + 2)
                result.append(val)
                i = i2
                continue
            # could be "key: value" (map item) - keep simple: treat as scalar
            result.append(_coerce_scalar(item))
            i += 1
        else:
            if ":" not in content:
                raise MiniYAMLError("expected 'key:' at line %d: %r" % (i + 1, raw))
            key, _, rest = content.partition(":")
            key = key.strip()
            rest = rest.strip()
            if rest == "":
                # nested block
                val, i2 = _mini_parse(lines, i + 1, cur_indent + 1)
                if val is None:
                    val = None
                result[key] = val
                i = i2
            else:
                result[key] = _coerce_scalar(rest)
                i += 1
    return (result, i)


def load_yaml(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    try:
        import yaml  # type: ignore
        return yaml.safe_load(text) or {}
    except ImportError:
        pass
    raw_lines = text.splitlines()
    lines = []
    for ln in raw_lines:
        if ln.strip().startswith("---"):
            continue
        lines.append(_strip_comment(ln))
    val, _ = _mini_parse(lines, 0, 0)
    return val or {}


# --------------------------------------------------------------------------
# IO helpers
# --------------------------------------------------------------------------

def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def append_jsonl(path, obj):
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(obj, ensure_ascii=False) + "\n")


def read_jsonl(path):
    out = []
    if not os.path.exists(path):
        return out
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return out


def rewrite_jsonl(path, rows):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def log_line(root, program, channel, message):
    d = os.path.join(eng_dir(root, program), "logs")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "%s.log" % channel)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("[%s] %s\n" % (now_iso(), message))


def die(msg, code=2):
    sys.stderr.write("bb.py: %s\n" % msg)
    sys.exit(code)


def need_engagement(root, program):
    d = eng_dir(root, program)
    if not os.path.isdir(d):
        die("engagement %r not found under %s (run: bb.py init %s)"
            % (program, os.path.join(root, "engagements"), program))
    return d


# --------------------------------------------------------------------------
# Phases
# --------------------------------------------------------------------------

PHASES = ["intake", "recon", "probe", "enumerate", "scan",
          "triage", "verify", "report", "monitor", "done"]


# --------------------------------------------------------------------------
# init
# --------------------------------------------------------------------------

SCOPE_STUB = """# Scope for program: {program}
# Fill this in from the program's policy page BEFORE running.
# Default-deny: anything not clearly in_scope is treated as OUT of scope.
program: {program}
platform: unknown            # hackerone | bugcrowd | intigriti | private | ...
program_url: ""              # link to the program policy page
in_scope:
  domains: []                # e.g. example.com, "*.example.com"
  ips: []                    # e.g. 203.0.113.0/24
  urls: []                   # e.g. https://api.example.com
  apps: []                   # mobile/app identifiers (tracked, not auto-scanned)
out_of_scope:
  domains: []
  ips: []
  urls: []
rules:
  max_rps: 5                 # global requests/second ceiling
  non_destructive_only: true
  allow_automated_scanning: true
  respect_robots: false
  disallowed:
    - DoS / stress / volumetric testing
    - social engineering / phishing
    - physical attacks
    - attacks on third-party / out-of-scope assets
  allowed_vuln_classes: []   # empty = all standard web classes allowed
"""

ENGAGEMENT_STUB = """# Engagement metadata for: {program}
program: {program}
created: "{created}"
status: active               # active | paused | done
notes: ""
"""

SKILLMAP_STUB = """# Map each workflow phase to the Hermes skill(s) that perform it.
# Leave a phase empty to let the operator auto-discover a skill from the
# `bugbounty` category, or to handle it with built-in tools.
# Values are Hermes skill names (as shown by skills_list / `hermes skills list`).
recon: []                    # subdomain/asset discovery
probe: []                    # live-host + http probing + tech fingerprint
enumerate: []                # content/endpoint/param/JS discovery
scan: []                     # vulnerability scanning per allowed class
triage: [finding-validation] # Agents 1+2 adversarial validation
verify: [finding-validation] # falsification + reproducibility (R0-R4)
report: [finding-audit]      # Agent 3 deep audit + final report
"""


def cmd_init(args):
    root = args.root
    program = args.program
    d = eng_dir(root, program)
    if os.path.isdir(d) and not args.force:
        die("engagement %r already exists at %s (use --force to re-scaffold "
            "metadata; data files are never overwritten)" % (program, d))
    for sub in ("queue", "findings", "loot", "logs"):
        os.makedirs(os.path.join(d, sub), exist_ok=True)

    created = now_iso()

    def maybe_write(path, content):
        if os.path.exists(path) and not args.force:
            return False
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        return True

    maybe_write(os.path.join(d, "scope.yaml"),
                SCOPE_STUB.format(program=program))
    maybe_write(os.path.join(d, "engagement.yaml"),
                ENGAGEMENT_STUB.format(program=program, created=created))
    maybe_write(os.path.join(d, "skill-map.yaml"), SKILLMAP_STUB)

    state_path = os.path.join(d, "state.json")
    if not os.path.exists(state_path):
        write_json(state_path, {
            "program": program,
            "phase": "intake",
            "status": "active",
            "created": created,
            "updated": created,
            "tick": 0,
            "counters": {"targets": 0, "findings": 0, "blocked": 0},
            "notes": "",
        })
    for qf in ("targets.jsonl", "done.jsonl"):
        p = os.path.join(d, "queue", qf)
        if not os.path.exists(p):
            open(p, "a").close()
    idx = os.path.join(d, "findings", "index.jsonl")
    if not os.path.exists(idx):
        open(idx, "a").close()

    log_line(root, program, "actions", "init engagement")
    print("Initialized engagement %r at %s" % (program, d))
    print("Next: edit %s then run `bb.py intake %s`"
          % (os.path.join(d, "scope.yaml"), program))


# --------------------------------------------------------------------------
# scope
# --------------------------------------------------------------------------

def _norm_host(value):
    """Reduce a URL or host[:port] to a bare lowercase hostname."""
    v = value.strip().lower()
    v = re.sub(r"^[a-z0-9+.-]+://", "", v)   # strip scheme
    v = v.split("/", 1)[0]                   # strip path
    v = v.split("@", 1)[-1]                  # strip userinfo
    v = v.split("?", 1)[0].split("#", 1)[0]
    if v.startswith("["):                    # ipv6 literal [..]:port
        v = v[1:].split("]", 1)[0]
    else:
        v = v.split(":", 1)[0]               # strip port
    return v.strip(".")


def _as_ip(host):
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _domain_matches(host, pattern):
    host = host.strip(".").lower()
    pattern = pattern.strip(".").lower()
    if pattern.startswith("*."):
        base = pattern[2:]
        return host == base or host.endswith("." + base)
    return host == pattern


def _ip_in(host_ip, pattern):
    try:
        net = ipaddress.ip_network(pattern, strict=False)
    except ValueError:
        single = _as_ip(pattern)
        return single is not None and single == host_ip
    return host_ip in net


def load_scope(root, program):
    path = os.path.join(eng_dir(root, program), "scope.yaml")
    if not os.path.exists(path):
        die("scope.yaml not found for %r" % program)
    data = load_yaml(path)
    if not isinstance(data, dict):
        die("scope.yaml did not parse to a mapping; check indentation")
    data.setdefault("in_scope", {})
    data.setdefault("out_of_scope", {})
    data.setdefault("rules", {})
    for k in ("in_scope", "out_of_scope"):
        for sub in ("domains", "ips", "urls", "apps"):
            data[k].setdefault(sub, [])
            if data[k][sub] is None:
                data[k][sub] = []
    return data


def scope_decision(scope, value):
    """Return (verdict, reason). verdict in {'in','out'}. Default-deny."""
    host = _norm_host(value)
    if not host:
        return ("out", "empty/unparseable target")
    host_ip = _as_ip(host)

    oos = scope["out_of_scope"]
    # explicit out-of-scope wins
    if host_ip is not None:
        for p in oos.get("ips", []) or []:
            if _ip_in(host_ip, str(p)):
                return ("out", "matches out_of_scope ip %s" % p)
    for p in oos.get("domains", []) or []:
        if _domain_matches(host, str(p)):
            return ("out", "matches out_of_scope domain %s" % p)
    for u in oos.get("urls", []) or []:
        if _norm_host(str(u)) and _domain_matches(host, _norm_host(str(u))):
            return ("out", "matches out_of_scope url %s" % u)

    ins = scope["in_scope"]
    if host_ip is not None:
        for p in ins.get("ips", []) or []:
            if _ip_in(host_ip, str(p)):
                return ("in", "matches in_scope ip %s" % p)
    for p in ins.get("domains", []) or []:
        if _domain_matches(host, str(p)):
            return ("in", "matches in_scope domain %s" % p)
    for u in ins.get("urls", []) or []:
        uh = _norm_host(str(u))
        if uh and _domain_matches(host, uh):
            return ("in", "matches in_scope url %s" % u)

    return ("out", "no in_scope rule matched (default-deny)")


def cmd_scope_show(args):
    scope = load_scope(args.root, args.program)
    print(json.dumps(scope, indent=2, ensure_ascii=False))
    ins = scope["in_scope"]
    oos = scope["out_of_scope"]
    sys.stderr.write(
        "in_scope: %d domains, %d ips, %d urls | out_of_scope: %d domains, "
        "%d ips, %d urls\n" % (
            len(ins.get("domains") or []), len(ins.get("ips") or []),
            len(ins.get("urls") or []), len(oos.get("domains") or []),
            len(oos.get("ips") or []), len(oos.get("urls") or []),
        ))


def cmd_scope_check(args):
    scope = load_scope(args.root, args.program)
    verdict, reason = scope_decision(scope, args.target)
    print("%s\t%s\t%s" % (verdict.upper(), args.target, reason))
    sys.exit(0 if verdict == "in" else 1)


# --------------------------------------------------------------------------
# queue
# --------------------------------------------------------------------------

def _queue_path(root, program):
    return os.path.join(eng_dir(root, program), "queue", "targets.jsonl")


def _done_path(root, program):
    return os.path.join(eng_dir(root, program), "queue", "done.jsonl")


def _next_id(rows):
    mx = 0
    for r in rows:
        try:
            mx = max(mx, int(r.get("id", 0)))
        except (TypeError, ValueError):
            pass
    return mx + 1


def cmd_queue_add(args):
    need_engagement(args.root, args.program)
    # scope-gate every added target unless explicitly skipped (non-host types)
    if args.type in ("domain", "host", "url", "ip") and not args.no_scope_check:
        scope = load_scope(args.root, args.program)
        verdict, reason = scope_decision(scope, args.value)
        if verdict == "out":
            log_line(args.root, args.program, "decisions",
                     "REJECTED out-of-scope target %r (%s)" % (args.value, reason))
            print("SKIPPED (out of scope): %s [%s]" % (args.value, reason))
            sys.exit(1)
    qp = _queue_path(args.root, args.program)
    rows = read_jsonl(qp)
    # de-dupe on (type, value, phase)
    for r in rows:
        if (r.get("type") == args.type and r.get("value") == args.value
                and r.get("phase") == args.phase and r.get("status") in
                ("pending", "in_progress")):
            print("DUPLICATE (already queued id=%s): %s" % (r.get("id"), args.value))
            return
    item = {
        "id": _next_id(rows + read_jsonl(_done_path(args.root, args.program))),
        "type": args.type,
        "value": args.value,
        "phase": args.phase,
        "status": "pending",
        "attempts": 0,
        "reason": "",
        "created": now_iso(),
        "updated": now_iso(),
    }
    append_jsonl(qp, item)
    log_line(args.root, args.program, "actions",
             "queued %s %s (phase=%s id=%s)" %
             (args.type, args.value, args.phase, item["id"]))
    print("QUEUED id=%s %s %s (phase=%s)" %
          (item["id"], args.type, args.value, args.phase))


def cmd_queue_next(args):
    need_engagement(args.root, args.program)
    qp = _queue_path(args.root, args.program)
    rows = read_jsonl(qp)
    chosen = None
    order = {p: i for i, p in enumerate(PHASES)}
    pend = [r for r in rows if r.get("status") == "pending"]
    if args.phase:
        pend = [r for r in pend if r.get("phase") == args.phase]
    pend.sort(key=lambda r: (order.get(r.get("phase"), 99), r.get("id", 0)))
    if pend:
        chosen = pend[0]
        for r in rows:
            if r.get("id") == chosen["id"]:
                r["status"] = "in_progress"
                r["attempts"] = r.get("attempts", 0) + 1
                r["updated"] = now_iso()
                chosen = r
                break
        rewrite_jsonl(qp, rows)
    if not chosen:
        print("{}")
        sys.exit(3)  # 3 = queue empty (for the given filter)
    print(json.dumps(chosen, ensure_ascii=False))


def cmd_queue_done(args):
    need_engagement(args.root, args.program)
    qp = _queue_path(args.root, args.program)
    rows = read_jsonl(qp)
    keep = []
    moved = None
    for r in rows:
        if r.get("id") == args.id:
            r["status"] = args.status
            r["reason"] = args.reason or r.get("reason", "")
            r["updated"] = now_iso()
            moved = r
        else:
            keep.append(r)
    if moved is None:
        die("queue id %s not found" % args.id)
    rewrite_jsonl(qp, keep)
    append_jsonl(_done_path(args.root, args.program), moved)
    log_line(args.root, args.program, "actions",
             "queue id=%s -> %s (%s)" % (args.id, args.status, args.reason or ""))
    print("id=%s moved to done with status=%s" % (args.id, args.status))


def cmd_queue_list(args):
    need_engagement(args.root, args.program)
    rows = read_jsonl(_queue_path(args.root, args.program))
    if args.status:
        rows = [r for r in rows if r.get("status") == args.status]
    if args.phase:
        rows = [r for r in rows if r.get("phase") == args.phase]
    for r in rows:
        print("%-4s %-9s %-10s %-11s a=%s %s" % (
            r.get("id"), r.get("phase"), r.get("status"),
            r.get("type"), r.get("attempts"), r.get("value")))
    if not rows:
        print("(none)")


def cmd_queue_stats(args):
    need_engagement(args.root, args.program)
    rows = read_jsonl(_queue_path(args.root, args.program))
    done = read_jsonl(_done_path(args.root, args.program))
    by_phase = {}
    for r in rows:
        ph = r.get("phase", "?")
        by_phase.setdefault(ph, {"pending": 0, "in_progress": 0})
        st = r.get("status", "pending")
        by_phase[ph][st] = by_phase[ph].get(st, 0) + 1
    done_by_status = {}
    for r in done:
        done_by_status[r.get("status", "?")] = done_by_status.get(r.get("status", "?"), 0) + 1
    out = {
        "pending": sum(1 for r in rows if r.get("status") == "pending"),
        "in_progress": sum(1 for r in rows if r.get("status") == "in_progress"),
        "by_phase": by_phase,
        "done": len(done),
        "done_by_status": done_by_status,
    }
    print(json.dumps(out, indent=2, ensure_ascii=False))


def cmd_queue_requeue(args):
    """Reset in_progress items back to pending (e.g. after a crash mid-tick)."""
    need_engagement(args.root, args.program)
    qp = _queue_path(args.root, args.program)
    rows = read_jsonl(qp)
    done = []
    n = 0
    stuck = 0
    keep = []
    for r in rows:
        if r.get("status") == "in_progress":
            if args.max_attempts and r.get("attempts", 0) >= args.max_attempts:
                # too many attempts -> retire as blocked so the loop moves on
                r["status"] = "blocked"
                r["reason"] = "exceeded %d attempts" % args.max_attempts
                r["updated"] = now_iso()
                done.append(r)
                stuck += 1
                continue
            r["status"] = "pending"
            r["updated"] = now_iso()
            n += 1
        keep.append(r)
    rewrite_jsonl(qp, keep)
    for r in done:
        append_jsonl(_done_path(args.root, args.program), r)
    print("requeued %d in_progress item(s) to pending; retired %d as blocked"
          % (n, stuck))


# --------------------------------------------------------------------------
# findings
# --------------------------------------------------------------------------

SEVERITIES = ["info", "low", "medium", "high", "critical"]

# Finding lifecycle. Terminal statuses end the pipeline for a finding.
FINDING_STATUSES = ["unverified", "validated", "confirmed", "reported",
                    "duplicate", "false-positive", "rejected"]
TERMINAL_STATUSES = {"reported", "duplicate", "false-positive", "rejected"}

# Validation verdicts (from the finding-validation / finding-audit specs).
VERDICTS = ["CONFIRMED", "PARTIALLY_CONFIRMED", "UNCONFIRMED",
            "REFUTED", "INCONCLUSIVE"]
# Reproducibility scale R0..R4 (internal scale, not an industry standard).
REPROS = ["R0", "R1", "R2", "R3", "R4"]


def cmd_finding_add(args):
    d = need_engagement(args.root, args.program)
    if args.severity not in SEVERITIES:
        die("severity must be one of: %s" % ", ".join(SEVERITIES))
    fdir = os.path.join(d, "findings")
    os.makedirs(fdir, exist_ok=True)
    idx_path = os.path.join(fdir, "index.jsonl")
    existing = read_jsonl(idx_path)
    fid = "F-%03d" % (len(existing) + 1)
    slug = re.sub(r"[^a-z0-9]+", "-", args.title.lower()).strip("-")[:48] or "finding"
    md_name = "%s-%s.md" % (fid, slug)
    md_path = os.path.join(fdir, md_name)

    body = ""
    if args.from_file:
        with open(args.from_file, "r", encoding="utf-8") as fh:
            body = fh.read()
    else:
        body = ("## Summary\n\n%s\n\n## Steps to Reproduce\n\n1. \n\n"
                "## Impact\n\n## Remediation\n\n## Evidence\n\n"
                % (args.summary or "(fill in)"))

    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write("# %s - %s\n\n" % (fid, args.title))
        fh.write("- **Severity:** %s\n- **Target:** %s\n- **Type:** %s\n"
                 "- **Status:** %s\n- **Found:** %s\n\n---\n\n"
                 % (args.severity, args.target, args.type,
                    args.status, now_iso()))
        fh.write(body)
        if not body.endswith("\n"):
            fh.write("\n")

    entry = {
        "id": fid, "title": args.title, "severity": args.severity,
        "target": args.target, "type": args.type, "status": args.status,
        "verdict": "", "repro": "", "file": md_name, "created": now_iso(),
    }
    append_jsonl(idx_path, entry)
    log_line(args.root, args.program, "actions",
             "finding %s [%s] %s on %s" %
             (fid, args.severity, args.title, args.target))
    print("RECORDED %s -> %s" % (fid, md_path))


def cmd_finding_set(args):
    d = need_engagement(args.root, args.program)
    idx_path = os.path.join(d, "findings", "index.jsonl")
    rows = read_jsonl(idx_path)
    hit = None
    for r in rows:
        if r.get("id") == args.id:
            if args.status:
                r["status"] = args.status
            if args.severity:
                r["severity"] = args.severity
            if args.verdict:
                r["verdict"] = args.verdict
            if args.repro:
                r["repro"] = args.repro
            r["updated"] = now_iso()
            hit = r
    if hit is None:
        die("finding %s not found" % args.id)
    rewrite_jsonl(idx_path, rows)
    log_line(args.root, args.program, "actions",
             "finding %s -> status=%s severity=%s verdict=%s repro=%s" %
             (args.id, hit.get("status"), hit.get("severity"),
              hit.get("verdict") or "-", hit.get("repro") or "-"))
    print("updated %s: status=%s severity=%s verdict=%s repro=%s"
          % (args.id, hit.get("status"), hit.get("severity"),
             hit.get("verdict") or "-", hit.get("repro") or "-"))


def cmd_finding_list(args):
    d = need_engagement(args.root, args.program)
    rows = read_jsonl(os.path.join(d, "findings", "index.jsonl"))
    if args.severity:
        rows = [r for r in rows if r.get("severity") == args.severity]
    for r in rows:
        print("%-7s %-9s %-13s %-16s %s  (%s)" % (
            r.get("id"), r.get("severity"), r.get("status"),
            (r.get("verdict") or "-"), r.get("title"), r.get("target")))
    if not rows:
        print("(no findings yet)")


# --------------------------------------------------------------------------
# state
# --------------------------------------------------------------------------

def _state_path(root, program):
    return os.path.join(eng_dir(root, program), "state.json")


def load_state(root, program):
    need_engagement(root, program)
    st = read_json(_state_path(root, program), {})
    return st or {}


def cmd_state_get(args):
    st = load_state(args.root, args.program)
    if args.key:
        val = st
        for part in args.key.split("."):
            if isinstance(val, dict) and part in val:
                val = val[part]
            else:
                val = None
                break
        print(json.dumps(val, ensure_ascii=False))
    else:
        print(json.dumps(st, indent=2, ensure_ascii=False))


def cmd_state_set(args):
    st = load_state(args.root, args.program)
    val = _coerce_scalar(args.value)
    parts = args.key.split(".")
    cur = st
    for p in parts[:-1]:
        cur = cur.setdefault(p, {})
    old = cur.get(parts[-1])
    cur[parts[-1]] = val
    st["updated"] = now_iso()
    if args.key == "phase" and val not in PHASES:
        sys.stderr.write("warning: phase %r not in %s\n" % (val, PHASES))
    write_json(_state_path(args.root, args.program), st)
    log_line(args.root, args.program, "decisions",
             "state %s: %r -> %r" % (args.key, old, val))
    print("%s = %s" % (args.key, json.dumps(val, ensure_ascii=False)))


def cmd_tick(args):
    """Increment the tick counter; returns the new tick number."""
    st = load_state(args.root, args.program)
    st["tick"] = int(st.get("tick", 0)) + 1
    st["updated"] = now_iso()
    write_json(_state_path(args.root, args.program), st)
    print(st["tick"])


# --------------------------------------------------------------------------
# log
# --------------------------------------------------------------------------

def cmd_log(args):
    need_engagement(args.root, args.program)
    ch = args.channel
    if ch not in ("decisions", "actions"):
        ch = "actions"
    log_line(args.root, args.program, ch, args.message)
    print("logged to %s" % ch)


# --------------------------------------------------------------------------
# next-action (heuristic planner for each tick)
# --------------------------------------------------------------------------

def cmd_next_action(args):
    """Suggest what the operator should do next this tick, from disk state.
    Pure heuristic - the agent still decides, but this removes guesswork and
    keeps fresh cron sessions oriented."""
    root, program = args.root, args.program
    st = load_state(root, program)
    rows = read_jsonl(_queue_path(root, program))
    pending = [r for r in rows if r.get("status") == "pending"]
    inprog = [r for r in rows if r.get("status") == "in_progress"]
    scope_path = os.path.join(eng_dir(root, program), "scope.yaml")

    result = {"phase": st.get("phase"), "status": st.get("status", "active"),
              "pending": len(pending), "in_progress": len(inprog),
              "action": None, "detail": None}

    # scope not filled?
    try:
        scope = load_scope(root, program)
        total_scope = sum(len(scope["in_scope"].get(k) or [])
                          for k in ("domains", "ips", "urls"))
    except SystemExit:
        total_scope = 0
        scope = None

    if st.get("status") == "paused":
        result["action"] = "halt"
        result["detail"] = "engagement is paused; do nothing"
    elif total_scope == 0:
        result["action"] = "need_scope"
        result["detail"] = ("in_scope is empty in %s - do NOT guess targets. "
                            "Mark phase=done if no scope can be obtained "
                            "autonomously." % scope_path)
    elif inprog and not args.ignore_inprogress:
        result["action"] = "resume_in_progress"
        result["detail"] = ("%d item(s) left in_progress from a previous tick; "
                            "finish or requeue them first (bb.py queue requeue)."
                            % len(inprog))
    elif pending:
        # work the lowest phase with pending items
        order = {p: i for i, p in enumerate(PHASES)}
        nextp = sorted(pending, key=lambda r: (order.get(r.get("phase"), 99),
                                               r.get("id", 0)))[0]
        result["action"] = "work_queue"
        result["detail"] = "next: %s %s (phase=%s id=%s)" % (
            nextp.get("type"), nextp.get("value"),
            nextp.get("phase"), nextp.get("id"))
        result["phase_hint"] = nextp.get("phase")
    else:
        # queue empty -> advance phase or monitor
        ph = st.get("phase")
        if ph in ("intake",):
            result["action"] = "seed_recon"
            result["detail"] = ("queue empty at intake: enqueue in_scope roots "
                                "as recon targets, then set phase=recon")
        elif ph in ("report", "done", "monitor"):
            result["action"] = "monitor_or_done"
            result["detail"] = ("no pending work. If monitor mode is on, "
                                "re-run recon to catch new assets; else "
                                "set phase=done.")
        else:
            result["action"] = "advance_phase"
            cur_i = PHASES.index(ph) if ph in PHASES else 0
            nxt = PHASES[min(cur_i + 1, len(PHASES) - 1)]
            result["detail"] = ("no pending work in phase %s; advance to %s "
                                "and enqueue its inputs." % (ph, nxt))
            result["phase_hint"] = nxt

    print(json.dumps(result, indent=2, ensure_ascii=False))


# --------------------------------------------------------------------------
# status / STATE.md
# --------------------------------------------------------------------------

def cmd_gate(args):
    """Deterministic completion gate for `/goal gate`.
    Exit 0 ONLY when the engagement is genuinely finished:
      * no pending queue items
      * no items stuck in_progress
      * no finding left 'unverified'
      * phase is report/done/monitor
    Otherwise exit 1 and print why (that text becomes the next loop prompt)."""
    root, program = args.root, args.program
    d = need_engagement(root, program)
    st = load_state(root, program)
    rows = read_jsonl(_queue_path(root, program))
    findings = read_jsonl(os.path.join(d, "findings", "index.jsonl"))
    reasons = []
    pending = sum(1 for r in rows if r.get("status") == "pending")
    inprog = sum(1 for r in rows if r.get("status") == "in_progress")
    open_f = [f.get("id") for f in findings
              if f.get("status") not in TERMINAL_STATUSES]
    if pending:
        reasons.append("%d queue item(s) still pending" % pending)
    if inprog:
        reasons.append("%d item(s) stuck in_progress (requeue them)" % inprog)
    if open_f:
        reasons.append("%d finding(s) not in a terminal state "
                       "(reported/duplicate/false-positive/rejected): %s"
                       % (len(open_f), ", ".join(open_f)))
    if st.get("phase") not in ("report", "done", "monitor"):
        reasons.append("phase is %r, not past triage/verify" % st.get("phase"))
    if st.get("status") == "paused":
        # a paused engagement is intentionally not "done"
        reasons.append("engagement is paused")
    if reasons:
        print("NOT DONE: " + "; ".join(reasons))
        sys.exit(1)
    print("DONE: queue empty, nothing in_progress, all findings triaged, "
          "phase=%s" % st.get("phase"))
    sys.exit(0)


def cmd_status(args):
    root, program = args.root, args.program
    d = need_engagement(root, program)
    st = load_state(root, program)
    rows = read_jsonl(_queue_path(root, program))
    done = read_jsonl(_done_path(root, program))
    findings = read_jsonl(os.path.join(d, "findings", "index.jsonl"))

    pending = sum(1 for r in rows if r.get("status") == "pending")
    inprog = sum(1 for r in rows if r.get("status") == "in_progress")
    blocked = sum(1 for r in done if r.get("status") == "blocked")
    sev_counts = {}
    for f in findings:
        sev_counts[f.get("severity", "?")] = sev_counts.get(f.get("severity", "?"), 0) + 1

    lines = []
    lines.append("# Engagement status: %s" % program)
    lines.append("")
    lines.append("- Updated: %s" % now_iso())
    lines.append("- Phase: **%s**   Status: **%s**   Tick: %s"
                 % (st.get("phase"), st.get("status", "active"), st.get("tick", 0)))
    lines.append("- Queue: %d pending, %d in_progress, %d done (%d blocked)"
                 % (pending, inprog, len(done), blocked))
    lines.append("- Findings: %d total  %s"
                 % (len(findings),
                    "  ".join("%s=%d" % (s, sev_counts[s])
                              for s in SEVERITIES if s in sev_counts)))
    lines.append("")
    lines.append("## Pending by phase")
    byp = {}
    for r in rows:
        if r.get("status") == "pending":
            byp[r.get("phase", "?")] = byp.get(r.get("phase", "?"), 0) + 1
    if byp:
        for p in PHASES:
            if p in byp:
                lines.append("- %s: %d" % (p, byp[p]))
    else:
        lines.append("- (queue empty)")
    lines.append("")
    lines.append("## Findings")
    if findings:
        for f in findings:
            lines.append("- %s [%s] %s - %s (%s)"
                         % (f.get("id"), f.get("severity"), f.get("title"),
                            f.get("target"), f.get("status")))
    else:
        lines.append("- (none yet)")
    text = "\n".join(lines) + "\n"

    with open(os.path.join(d, "STATE.md"), "w", encoding="utf-8") as fh:
        fh.write(text)
    sys.stdout.write(text)


# --------------------------------------------------------------------------
# argparse wiring
# --------------------------------------------------------------------------

def build_parser():
    p = argparse.ArgumentParser(
        prog="bb.py",
        description="Autonomous bug-bounty engagement state engine.")
    p.add_argument("--root", default=default_root(),
                   help="workspace root (default: $BB_ROOT or ~/.hermes/bugbounty)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("init", help="scaffold a new engagement")
    sp.add_argument("program")
    sp.add_argument("--force", action="store_true")
    sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("scope-show", help="print parsed scope (verify your YAML)")
    sp.add_argument("program")
    sp.set_defaults(func=cmd_scope_show)

    sp = sub.add_parser("scope-check", help="is a host/url/ip in scope? exit 0=in 1=out")
    sp.add_argument("program")
    sp.add_argument("target")
    sp.set_defaults(func=cmd_scope_check)

    sp = sub.add_parser("intake", help="alias: validate scope and show it")
    sp.add_argument("program")
    sp.set_defaults(func=cmd_scope_show)

    # queue
    sp = sub.add_parser("queue", help="work queue operations")
    qsub = sp.add_subparsers(dest="qcmd", required=True)

    a = qsub.add_parser("add")
    a.add_argument("program")
    a.add_argument("--type", required=True,
                   choices=["domain", "host", "url", "ip", "endpoint",
                            "param", "task"])
    a.add_argument("--value", required=True)
    a.add_argument("--phase", default="recon", choices=PHASES)
    a.add_argument("--no-scope-check", action="store_true")
    a.set_defaults(func=cmd_queue_add)

    a = qsub.add_parser("next")
    a.add_argument("program")
    a.add_argument("--phase", choices=PHASES)
    a.set_defaults(func=cmd_queue_next)

    a = qsub.add_parser("done")
    a.add_argument("program")
    a.add_argument("id", type=int)
    a.add_argument("--status", default="done",
                   choices=["done", "blocked", "skipped"])
    a.add_argument("--reason", default="")
    a.set_defaults(func=cmd_queue_done)

    a = qsub.add_parser("list")
    a.add_argument("program")
    a.add_argument("--status", choices=["pending", "in_progress"])
    a.add_argument("--phase", choices=PHASES)
    a.set_defaults(func=cmd_queue_list)

    a = qsub.add_parser("stats")
    a.add_argument("program")
    a.set_defaults(func=cmd_queue_stats)

    a = qsub.add_parser("requeue", help="reset in_progress items to pending")
    a.add_argument("program")
    a.add_argument("--max-attempts", type=int, default=0)
    a.set_defaults(func=cmd_queue_requeue)

    # finding
    sp = sub.add_parser("finding", help="record/list findings")
    fsub = sp.add_subparsers(dest="fcmd", required=True)
    a = fsub.add_parser("add")
    a.add_argument("program")
    a.add_argument("--title", required=True)
    a.add_argument("--severity", required=True)
    a.add_argument("--target", required=True)
    a.add_argument("--type", default="unknown")
    a.add_argument("--status", default="unverified", choices=FINDING_STATUSES)
    a.add_argument("--summary", default="")
    a.add_argument("--from-file", default="")
    a.set_defaults(func=cmd_finding_add)

    a = fsub.add_parser("set", help="update a finding's status/severity/verdict")
    a.add_argument("program")
    a.add_argument("id")
    a.add_argument("--status", choices=FINDING_STATUSES)
    a.add_argument("--severity", choices=SEVERITIES)
    a.add_argument("--verdict", choices=VERDICTS,
                   help="validation verdict from finding-validation")
    a.add_argument("--repro", choices=REPROS,
                   help="reproducibility level R0..R4")
    a.set_defaults(func=cmd_finding_set)

    a = fsub.add_parser("list")
    a.add_argument("program")
    a.add_argument("--severity", choices=SEVERITIES)
    a.set_defaults(func=cmd_finding_list)

    # state
    sp = sub.add_parser("state", help="read/write engagement state")
    ssub = sp.add_subparsers(dest="scmd", required=True)
    a = ssub.add_parser("get")
    a.add_argument("program")
    a.add_argument("key", nargs="?")
    a.set_defaults(func=cmd_state_get)
    a = ssub.add_parser("set")
    a.add_argument("program")
    a.add_argument("key")
    a.add_argument("value")
    a.set_defaults(func=cmd_state_set)
    a = ssub.add_parser("show")
    a.add_argument("program")
    a.set_defaults(func=cmd_state_get)

    sp = sub.add_parser("tick", help="increment and print the tick counter")
    sp.add_argument("program")
    sp.set_defaults(func=cmd_tick)

    sp = sub.add_parser("log", help="append to a log channel")
    sp.add_argument("program")
    sp.add_argument("channel", choices=["decisions", "actions"])
    sp.add_argument("message")
    sp.set_defaults(func=cmd_log)

    sp = sub.add_parser("next-action", help="suggest the next step from disk state")
    sp.add_argument("program")
    sp.add_argument("--ignore-inprogress", action="store_true")
    sp.set_defaults(func=cmd_next_action)

    sp = sub.add_parser("status", help="regenerate STATE.md and print it")
    sp.add_argument("program")
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("gate", help="deterministic completion check (exit 0=done)")
    sp.add_argument("program")
    sp.set_defaults(func=cmd_gate)

    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    args.root = os.path.abspath(os.path.expanduser(args.root))
    return args.func(args)


if __name__ == "__main__":
    main()

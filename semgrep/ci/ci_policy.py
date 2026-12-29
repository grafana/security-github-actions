#!/usr/bin/env python3
"""Run the CI policy rule packs on a change and report only new findings.

Used by .github/workflows/org-required-ci-policy.yml. Scans two checkouts,
the change (--head) and the commit it merges into (--base). A finding
blocks only if it is new (not on base), unwaived, and HIGH or CRITICAL.
Findings already on base never block.

Why not semgrep --baseline-commit: it needs a merge base in the local
history. Merge queue groups can stack several PRs on the base, and with a
shallow fetch there is no merge base, so semgrep exits with an error. Two
sparse checkouts and a diff of findings avoid deep fetches entirely.

Waivers come from .github/ci-policy-waivers.yaml on the BASE checkout, so
a waiver has to merge (with owner review) before the change it covers.

Only the standard library and ruamel.yaml (shipped in the semgrep image)
are used.
"""

import argparse
import collections
import datetime
import functools
import json
import os
import re
import stat
import subprocess
import sys

WAIVER_FILES = (".github/ci-policy-waivers.yaml", ".github/ci-policy-waivers.yml")
WAIVER_MAX_DAYS = 90
WAIVER_FIELDS = ("rule", "path", "match", "reason", "owner", "expires")
WAIVER_REQUIRED = ("rule", "path", "reason", "owner", "expires")
# Long enough to rule out placeholders like "n/a", "todo" or "temp fix".
# Whether the reason is good is for the reviewer of the waiver PR.
WAIVER_MIN_REASON = 10
RULE_ID = re.compile(r"[a-z0-9-]+\.[a-z0-9-]+")
BLOCKING = ("CRITICAL", "HIGH", "ERROR")
# Version of the ci-policy log event format. Bump it when a field is renamed
# or removed, so dashboards can tell old events from new ones.
LOG_SCHEMA = 1
# GitHub shows at most 10 error and 10 warning annotations per step and drops
# the rest without saying so.
ANNOTATION_LIMIT = 10
# Semgrep's default --max-target-bytes. It skips larger files without
# reporting them.
MAX_TARGET_BYTES = 1_000_000


# ---------------------------------------------------------------------------
# Scanning


def scan(semgrep, config, root):
    """Run semgrep on root. Return (results with matched text added, errors
    Semgrep reported for single files)."""
    if not os.path.isdir(root):
        return [], []
    # The workspace is owned by the runner user, not the container user, so
    # git refuses the repo and semgrep falls back to a walk that resolves
    # anchored paths (/.github/**) differently. Trust it for this process
    # only, without editing any git config file.
    env = dict(os.environ)
    env.update(
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0="safe.directory",
        GIT_CONFIG_VALUE_0="*",
    )
    cmd = [
        semgrep,
        "scan",
        "--config",
        os.path.abspath(config),
        "--json",
        "--quiet",
        "--metrics",
        "off",
        # Inline nosemgrep comments would let a change silence its own
        # findings. Exceptions go through the waiver file instead.
        "--disable-nosem",
        # A repo's .semgrepignore could hide .github/. The flag name is
        # marked experimental; the rules repo CI catches a rename.
        "--x-ignore-semgrepignore-files",
        ".",
    ]
    # Exit code 1 means findings, so the code is checked below instead.
    proc = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True, check=False)
    if proc.returncode not in (0, 1):
        # The prefix keeps a line of Semgrep output that quotes a scanned
        # file from being read as a workflow command (::error and so on).
        for line in proc.stderr[-4000:].splitlines():
            sys.stderr.write(f"semgrep: {line}\n")
        raise RuntimeError(f"semgrep exited {proc.returncode} scanning {root}")
    out = json.loads(proc.stdout)
    # Semgrep exits 0 even when it skips a file it can't parse or that times
    # out, so those files would look clean. Say so instead of hiding it.
    errors = [e for e in out.get("errors") or [] if isinstance(e, dict)]
    if errors:
        types = sorted({error_type(e) for e in errors})
        log_event("scan_errors", root=os.path.basename(root), count=len(errors), types=types)
    results = out["results"]
    for r in results:
        r["_text"], r["_cmd"] = match_texts(root, r)
    return results, errors


def error_type(error):
    # A type can be a list such as ["PartialParsing", [locations]]; keep the
    # name so log fields and the summary stay short.
    t = error.get("type")
    return str(t[0] if isinstance(t, list) and t else t)


# The rest of a command after a match: up to ; & | or the end of the line,
# following backslash continuations. The rules use the same boundary when
# they look for flags.
COMMAND_TAIL = re.compile(rb"(?:\\\n|[^\n;&|])*")
COMMENT = re.compile(r"(?:^|\s)#.*")


def match_texts(root, result):
    """Return (matched text, whole flagged command).

    Semgrep CE redacts extra.lines in JSON output, so both are read from the
    file using the byte offsets. The matched text often stops at the part
    that triggered the rule (npm install), so the command extends it to the
    end of that command (npm install left-pad), without trailing comments.
    """
    try:
        with open(os.path.join(root, result["path"]), "rb") as f:
            data = f.read()
    except OSError:
        return "", ""
    start, end = result["start"]["offset"], result["end"]["offset"]
    tail = COMMAND_TAIL.match(data, end)  # matches the empty string at worst
    cmd_end = tail.end() if tail else end
    text = data[start:end].decode("utf-8", "replace")
    cmd = COMMENT.sub("", data[start:cmd_end].decode("utf-8", "replace"))
    return text, cmd


# ---------------------------------------------------------------------------
# Finding identity


def short_id(result):
    """Turn a path-prefixed check_id into <pack>.<rule>.

    check_id is prefixed with the config's directory path, which differs
    between this repo and consumers. metadata.pack anchors the real id.
    """
    check_id = result["check_id"]
    pack = result.get("extra", {}).get("metadata", {}).get("pack")
    if pack:
        i = check_id.rfind(pack + ".")
        if i != -1:
            return check_id[i:]
    return check_id


def normalize(text):
    # Line continuations and re-indentation should not make a finding new.
    return re.sub(r"(?:\\\n|\s)+", " ", text).strip()


def key(result):
    # Keyed on the whole flagged command, so adding a package or flag to a
    # legacy finding makes it new. Edits to other commands on the line don't.
    cmd = result.get("_cmd") or result.get("_text", "")
    return (short_id(result), result["path"], normalize(cmd))


def new_findings(head, base):
    """Return head findings not present on base.

    Matching is by (rule, path, flagged command), counted, so moving a line
    does not create a new finding but adding a second copy does. When a key
    has extra copies, findings on lines that base did not have are reported
    first.
    """
    base_by_key = collections.defaultdict(list)
    for r in base:
        base_by_key[key(r)].append(r["start"]["line"])
    head_by_key = collections.defaultdict(list)
    for r in head:
        head_by_key[key(r)].append(r)
    out = []
    for k, rs in head_by_key.items():
        extra = len(rs) - len(base_by_key.get(k, []))
        if extra <= 0:
            continue
        base_lines = set(base_by_key.get(k, []))
        ordered = sorted(rs, key=lambda r: (r["start"]["line"] in base_lines, -r["start"]["line"]))
        out.extend(ordered[:extra])
    return sorted(out, key=lambda r: (r["path"], r["start"]["line"]))


# ---------------------------------------------------------------------------
# Env settings that make a flagged command safe
#
# How a rule opts in: it lists env vars in its metadata, for example
#
#   - id: frozen-installs.uv-sync
#     metadata:
#       env_flags: [UV_LOCKED, UV_FROZEN]
#
# Semgrep copies rule metadata into each result (extra.metadata), so every
# uv-sync finding carries that list. covering_env_var() reads it, finds the
# step the finding is in, and checks the env: of that step, its job and the
# workflow. If one of the listed vars is 1 or true there, main() drops the
# finding. Rules without env_flags are never affected.
#
# The nearest scope that sets the var wins, as in GitHub. Composite actions
# only have step env.
#
# It fails closed: anything not understood keeps the finding. That covers a
# file that doesn't parse, a line that isn't in exactly one step (including
# steps reused across jobs through YAML aliases), an env: that's an
# expression, any scope that uses a merge key (<<:), ${{ }} values, env set
# through $GITHUB_ENV, and container or service env. An unexpected error
# here also keeps the finding, so it can't crash the check.

# Where a YAML block starts. step and job are set only for a step's start.
Start = collections.namedtuple("Start", "line step job")


def load_yaml(text):
    from ruamel.yaml import YAML

    # Round-trip mode keeps the line of every mapping key and sequence item.
    return YAML(typ="rt").load(text)


def block_starts(doc, is_action):
    """List a Start for every top-level key, job, job key and step.

    Lines are 0-based. Entries without a step are only there to mark where
    the step above them ends. Example:

        jobs:              0  -
          build:           1  -
            steps:         2  -
              - run: |     3  step 1
                  uv sync
            outputs:       5  -

    Line 4 (uv sync) is in step 1, the last start above it. A line under
    outputs: is in no step, because outputs: starts after step 1.
    """
    # Round-trip types carry line numbers (.lc); plain dicts and lists don't.
    from ruamel.yaml.comments import CommentedMap, CommentedSeq

    def key_starts(mapping):
        # lc.data holds the mapping's own keys only. Iterating the mapping
        # would also yield keys pulled in by a merge key, which have no line.
        return [Start(pos[0], None, None) for pos in mapping.lc.data.values()]

    if not isinstance(doc, CommentedMap):
        return []
    starts = key_starts(doc)
    if is_action:
        runs = doc.get("runs")
        jobs = [runs] if isinstance(runs, CommentedMap) else []
    else:
        by_name = doc.get("jobs")
        if not isinstance(by_name, CommentedMap):
            return starts
        starts += key_starts(by_name)
        jobs = list(by_name.values())
    for job in jobs:
        if not isinstance(job, CommentedMap):
            continue
        starts += key_starts(job)
        steps = job.get("steps")
        if isinstance(steps, CommentedSeq):
            starts += [Start(steps.lc.item(n)[0], step, job) for n, step in enumerate(steps)]
    return starts


def step_for_line(doc, line, is_action):
    """Return (step, job) that the 0-based line is in, or (None, None).

    The line is in whatever starts last at or above it. If exactly one step
    starts there, the line is in that step. For a composite action, job is
    None.
    """
    above = [s for s in block_starts(doc, is_action) if s.line <= line]
    if not above:
        return None, None
    last = max(s.line for s in above)
    # More than one step on the last line means flow style, like
    # steps: [{run: a}, {run: b}]. Which one holds the command is ambiguous.
    steps = [s for s in above if s.line == last and s.step is not None]
    if len(steps) != 1 or not isinstance(steps[0].step, dict):
        return None, None
    return steps[0].step, (None if is_action else steps[0].job)


def is_true(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return v == 1
    return isinstance(v, str) and v.strip().lower() in ("1", "true")


def shell_may_override(var, text):
    """True if a shell command anywhere in the file could change var."""
    v = re.escape(var)
    pattern = rf"""
        (?<![\w$]){v}=              # VAR=x, export VAR=x, "VAR=x" >> $GITHUB_ENV
      | \bunset\b[^\n;&|]*\b{v}\b   # unset VAR
      | -u\s*{v}\b                  # env -u VAR
    """
    return re.search(pattern, text, re.VERBOSE) is not None


def nearest_env_value(scopes, var):
    """The value of var in the nearest scope's env: that sets it.

    Returns None if no scope sets it, or if a scope that could set it can't
    be read: its env: is an expression, or it uses a merge key, which GitHub
    may not read the way ruamel does.
    """
    for scope in scopes:
        if not isinstance(scope, dict) or getattr(scope, "merge", None):
            return None
        env = scope.get("env")
        if env is None:
            continue
        if not isinstance(env, dict) or getattr(env, "merge", None):
            return None
        if var in env:
            return env[var]
    return None


def flag_set_for_step(doc, text, line, flags, is_action):
    """The first of flags set to true for the step at the 0-based line, or None."""
    step, job = step_for_line(doc, line, is_action)
    if step is None:
        return None
    scopes = [step] if is_action else [step, job, doc]  # nearest first
    for var in flags:
        if not shell_may_override(var, text) and is_true(nearest_env_value(scopes, var)):
            return var
    return None


def covering_env_var(root, result, cache):
    """The env var that makes this finding safe, or None."""
    flags = result.get("extra", {}).get("metadata", {}).get("env_flags")
    if not flags:
        return None
    path = result["path"]
    if path not in cache:
        try:
            with open(os.path.join(root, path), encoding="utf-8", errors="replace") as f:
                text = f.read()
            cache[path] = (load_yaml(text), text)
        except Exception:  # unreadable or not YAML: keep the finding
            cache[path] = (None, "")
    doc, text = cache[path]
    is_action = os.path.basename(path) in ("action.yml", "action.yaml")
    try:
        # Semgrep lines are 1-based; the YAML line numbers are 0-based.
        return flag_set_for_step(doc, text, result["start"]["line"] - 1, flags, is_action)
    except Exception:  # a bug here must not crash the check: keep the finding
        return None


# ---------------------------------------------------------------------------
# Waivers


def load_waiver_file(root):
    """Return (path, document, problems), each problem a (message, line) pair.

    A file that can't be read gives no waivers and one problem. Raising here
    would end the check, which passes on errors, so one bad waiver file
    would turn the check off for the repo.
    """
    for rel in WAIVER_FILES:
        p = os.path.join(root, rel)
        if os.path.isfile(p):
            from ruamel.yaml import YAML

            try:
                with open(p, encoding="utf-8") as f:
                    return rel, YAML(typ="safe").load(f) or {}, []
            except Exception as e:
                # ruamel errors carry the position of the problem.
                mark = getattr(e, "problem_mark", None) or getattr(e, "context_mark", None)
                line = mark.line + 1 if mark is not None else None
                what = (getattr(e, "problem", None) or str(e).strip().partition("\n")[0]).strip()
                where = f" at line {line}" if line else ""
                msg = f"can't read the file{where} ({type(e).__name__}: {what}), so no waivers apply"
                return rel, {}, [(msg, line)]
    return None, {}, []


def validate_waivers(doc, today):
    """Return (valid, problems). Problems are human-readable strings."""
    entries = doc.get("waivers") if isinstance(doc, dict) else None
    if entries is None:
        return [], (["missing top-level 'waivers' list"] if doc else [])
    if not isinstance(entries, list):
        return [], ["'waivers' must be a list"]
    valid, problems = [], []
    for i, w in enumerate(entries, 1):
        if not isinstance(w, dict):
            problems.append(f"waiver {i}: must be a mapping")
            continue
        errs = check_fields(w) + check_rule(w) + check_reason(w)
        expires, exp_errs = check_expiry(w, today)
        errs += exp_errs
        if errs:
            label = f"{w.get('rule') or '?'} {w.get('path', '?')}"
            problems.append(f"waiver {i} ({label}): " + "; ".join(errs))
        else:
            valid.append(dict(w, expires=expires))
    return valid, problems


def check_fields(w):
    # A misspelled optional key (say "macth") would otherwise be dropped and
    # widen the waiver to every finding of the rule in the file.
    errs = [f"'{f}' is required" for f in WAIVER_REQUIRED if not w.get(f)]
    unknown = sorted(str(k) for k in w if k not in WAIVER_FIELDS)
    if unknown:
        errs.append(f"unknown field(s) {', '.join(unknown)}; allowed: {', '.join(WAIVER_FIELDS)}")
    return errs


def check_rule(w):
    rule = str(w.get("rule") or "")
    if rule and not RULE_ID.fullmatch(rule):
        return [f"'rule' must be a full rule id like frozen-installs.npx, got {rule!r}"]
    return []


def check_reason(w):
    reason = str(w.get("reason") or "").strip()
    if reason and len(reason) < WAIVER_MIN_REASON:
        return [f"'reason' must say why ({WAIVER_MIN_REASON}+ characters)"]
    return []


def check_expiry(w, today):
    """Return (date or None, errors). Missing is reported by check_fields."""
    if not w.get("expires"):
        return None, []
    exp = parse_date(w["expires"])
    if exp is None:
        return None, ["'expires' must be a date (YYYY-MM-DD)"]
    if exp < today:
        return exp, [f"expired on {exp}"]
    if exp > today + datetime.timedelta(days=WAIVER_MAX_DAYS):
        return exp, [f"'expires' is more than {WAIVER_MAX_DAYS} days away ({exp})"]
    return exp, []


def parse_date(v):
    if isinstance(v, datetime.datetime):
        return v.date()
    if isinstance(v, datetime.date):
        return v
    try:
        return datetime.date.fromisoformat(str(v))
    except ValueError:
        return None


def waiver_for(result, waivers):
    rid = short_id(result)
    for w in waivers:
        if w["rule"] != rid or w["path"] != result["path"]:
            continue
        m = w.get("match")
        if m and normalize(str(m)) not in normalize(result.get("_text", "")) + " " + line_text(result):
            continue
        return w
    return None


def line_text(result):
    return normalize(result.get("_line", ""))


# ---------------------------------------------------------------------------
# Reporting


def severity(result):
    return result.get("extra", {}).get("severity", "INFO").upper()


def doc_url(result):
    return result.get("extra", {}).get("metadata", {}).get("doc_url", "")


# GitHub workflow commands (::error file=...::message) have their own
# escaping, with no Python library for it. These mirror escapeData and
# escapeProperty in @actions/core (actions/toolkit, packages/core/src/command.ts).
def escape_data(s):
    return s.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def escape_property(s):
    return escape_data(s).replace(":", "%3A").replace(",", "%2C")


def md_code(text):
    """text as a markdown code span that can't break out of it or its table.

    File paths come from the PR, so a crafted name could otherwise add links
    or headings to the job summary.
    """
    text = re.sub(r"[\x00-\x1f\x7f]", "?", str(text)).replace("`", "'").replace("|", "\\|")
    return f"`{text}`"


def md_text(text):
    """text as plain markdown: no links, emphasis, headings or line breaks."""
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(text))
    return re.sub(r"([\\`*_\[\]<>#!|])", r"\\\1", text)


def command(level, title, msg, file=None, line=None, end_line=None):
    """A workflow command such as ::error file=...,line=...,title=...::msg."""
    props = []
    if file:
        props.append(f"file={escape_property(file)}")
    if line:
        props.append(f"line={line}")
    if end_line:
        props.append(f"endLine={end_line}")
    props.append(f"title={escape_property(title)}")
    return f"::{level} {','.join(props)}::{escape_data(msg)}"


def annotation(result):
    level = "error" if severity(result) in BLOCKING else "warning"
    msg = " ".join(result.get("extra", {}).get("message", "").split())
    if doc_url(result):
        msg += f" Docs: {doc_url(result)}"
    return command(
        level,
        f"CI policy: {short_id(result)} ({severity(result)})",
        msg,
        result["path"],
        result["start"]["line"],
        result["end"]["line"],
    )


def capped(commands, level, limit, noun):
    """At most limit commands, the last one saying how many were left out."""
    limit = max(limit, 1)
    if len(commands) <= limit:
        return commands
    rest = len(commands) - (limit - 1)
    note = command(
        level, f"CI policy: more {noun}s", f"More {noun}s not annotated here: {rest}. The job summary lists all of them."
    )
    return commands[: limit - 1] + [note]


def run_url():
    env = os.environ
    if env.get("GITHUB_SERVER_URL") and env.get("GITHUB_REPOSITORY") and env.get("GITHUB_RUN_ID"):
        return f"{env['GITHUB_SERVER_URL']}/{env['GITHUB_REPOSITORY']}/actions/runs/{env['GITHUB_RUN_ID']}"
    return None


@functools.cache
def pr_number():
    try:
        with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
            number = (json.load(f).get("pull_request") or {}).get("number")
        return number if isinstance(number, int) else None
    except (KeyError, OSError, ValueError, AttributeError):
        return None


def as_int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def log_event(event, **fields):
    # One JSON object per line, prefixed so log queries can find them. Every
    # event has the same context fields, null when unknown, so a query that
    # filters on one never drops events silently. gh_actor and gh_event split
    # results by who triggered the run (for example Renovate) and by
    # pull_request vs merge_group; "event" is already this record's type,
    # hence the gh_ prefix.
    env = os.environ
    record = dict(
        schema=LOG_SCHEMA,
        repo=env.get("GITHUB_REPOSITORY"),
        pr=pr_number(),
        sha=env.get("GITHUB_SHA"),
        run_id=as_int(env.get("GITHUB_RUN_ID")),
        run_attempt=as_int(env.get("GITHUB_RUN_ATTEMPT")),
        gh_actor=env.get("GITHUB_ACTOR"),
        gh_event=env.get("GITHUB_EVENT_NAME"),
        # Commit of the rules and this script. They load from main at run
        # time, so this ties a change in results to the merge that caused it.
        policy_sha=env.get("CI_POLICY_SHA") or None,
        event=event,
        **fields,
    )
    print("ci-policy " + json.dumps(record, sort_keys=True, default=str))


def write_summary(md):
    out = os.environ.get("GITHUB_STEP_SUMMARY")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(md)
    else:
        print(md)


def summary_md(*, blocking, warnings, waived, legacy_count, problems, waiver_file, docs_url=None, unchecked=()):
    lines = ["## CI policy", ""]
    if blocking:
        lines.append(f"**New blocking findings: {len(blocking)}.** This change can't merge until each one is fixed or waived.")
    else:
        lines.append("No new blocking findings.")
    lines.append("")
    if (blocking or warnings) and docs_url:
        lines.extend(
            [
                f"Each rule's docs link says how to fix it. If a finding can't be fixed, add a [waiver]({docs_url}#waivers)"
                " in a separate PR and merge it first: waivers are read from the target branch, so one added in this PR doesn't count.",
                "",
            ]
        )

    def table(title, rs):
        if not rs:
            return
        lines.extend([f"### {title}", "", "| Rule | Location | Docs |", "| --- | --- | --- |"])
        for r in rs:
            loc = md_code(f"{r['path']}:{r['start']['line']}")
            url = doc_url(r)
            lines.append(f"| `{short_id(r)}` | {loc} | {f'[docs]({url})' if url else ''} |")
        lines.append("")

    table("Blocking (new, HIGH or CRITICAL)", blocking)
    table("Warnings (new, not blocking)", warnings)
    if unchecked:
        lines.extend(["### Not fully checked", "", "Findings in these files may be missing.", ""])
        lines.extend(f"- {md_code(path)}: {md_text(why)}" for path, why in unchecked)
        lines.append("")
    if waived:
        lines.extend(["### Waived", "", "| Rule | Location | Owner | Expires |", "| --- | --- | --- | --- |"])
        for r, w in waived:
            lines.append(
                f"| `{short_id(r)}` | {md_code(r['path'] + ':' + str(r['start']['line']))} | {md_code(w['owner'])} | {w['expires']} |"
            )
        lines.append("")
    if problems:
        lines.extend([f"### Waivers ignored in `{waiver_file}`", ""])
        lines.extend(f"- {md_text(p)}" for p in problems)
        lines.append("")
    legacy = f"Findings already on the target branch, not checked here: {legacy_count}."
    if docs_url:
        legacy += f" To list and fix them, see [Fixing findings already on your branch]({docs_url}#fixing-findings-already-on-your-branch)."
    lines.append(legacy)
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------


def target_files(root):
    """Workflow and action files under root, as relative paths."""
    for dirpath, dirnames, files in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        rel_dir = os.path.relpath(dirpath, root)
        in_github = rel_dir == ".github" or rel_dir.startswith(".github" + os.sep)
        for name in files:
            if name in ("action.yml", "action.yaml") or (in_github and name.endswith((".yml", ".yaml"))):
                yield os.path.relpath(os.path.join(dirpath, name), root)


def unchecked_targets(root):
    """(path, reason) for each target file Semgrep skips without an error.

    Only regular files are opened, and reads are capped: a symlink to
    /dev/zero must not hang or crash the check, which passes on errors.
    """
    out = []
    for rel in sorted(target_files(root)):
        p = os.path.join(root, rel)
        try:
            st = os.lstat(p)
            if not stat.S_ISREG(st.st_mode):
                out.append((rel, "a symlink or special file, which the check doesn't follow"))
            elif st.st_size > MAX_TARGET_BYTES:
                out.append((rel, f"larger than {MAX_TARGET_BYTES} bytes, which Semgrep skips"))
            else:
                with open(p, "rb") as f:
                    f.read(MAX_TARGET_BYTES + 1).decode("utf-8")
        except UnicodeDecodeError:
            out.append((rel, "not valid UTF-8, which Semgrep skips"))
        except OSError:
            out.append((rel, "unreadable"))
    return out


def has_targets(root):
    if os.path.isdir(os.path.join(root, ".github")):
        return True
    for _, _, files in os.walk(root):
        if "action.yml" in files or "action.yaml" in files:
            return True
    return False


def main(argv=None):
    p = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    p.add_argument("--config", required=True, help="rules file or directory")
    p.add_argument("--head", required=True, help="checkout of the change")
    p.add_argument("--base", required=True, help="checkout of the commit it merges into")
    p.add_argument("--semgrep", default="semgrep")
    p.add_argument("--docs-url", help="CI policy docs, linked from the job summary")
    p.add_argument("--today", help="override today's date (tests)")
    a = p.parse_args(argv)
    today = parse_date(a.today) if a.today else datetime.date.today()

    if not has_targets(a.head):
        # Still log an end event, so a run that logged nothing can be read as
        # one that never got here.
        log_event("skipped", reason="no workflow or action files")
        print("No workflow or action files to check.")
        return 0

    # Annotations are collected and printed after the group, capped. The
    # group holds the log events, which log queries still see when it's
    # collapsed.
    error_cmds, warning_cmds = [], []
    print("::group::CI policy details")
    unchecked = unchecked_targets(a.head)
    for path, why in unchecked:
        warning_cmds.append(command("warning", "CI policy can't check this file", f"The file is {why}.", path))
        log_event("unchecked", path=path, reason=why)
    head_all, head_errors = scan(a.semgrep, a.config, a.head)
    for e in head_errors:
        unchecked.append((e.get("path") or "a file", f"Semgrep error ({error_type(e)})"))
    if head_errors:
        warning_cmds.append(command("warning", "CI policy scan incomplete", f"Semgrep errors: {len(head_errors)}. Some files may not have been checked. The job summary lists them."))
    base_all, base_errors = scan(a.semgrep, a.config, a.base) if has_targets(a.base) else ([], [])
    if base_errors:
        # Missing base findings can only make head findings look new, so this
        # can't hide anything. Say so in case it causes a surprise block.
        warning_cmds.append(command("warning", "CI policy scan incomplete", f"Semgrep errors on the target branch: {len(base_errors)}. Some findings there may show as new."))
    for root, results in ((a.head, head_all), (a.base, base_all)):
        cache = {}
        for r in results:
            r["_env"] = covering_env_var(root, r, cache)
    # A finding covered by an env setting doesn't count on either side, so
    # removing the setting makes the finding new.
    head = [r for r in head_all if not r["_env"]]
    base = [r for r in base_all if not r["_env"]]
    for r in new_findings([r for r in head_all if r["_env"]], base_all):
        log_event("env", rule=short_id(r), severity=severity(r), path=r["path"], line=r["start"]["line"], var=r["_env"])
    new = new_findings(head, base)
    file_lines = {}
    for r in new:
        # Waiver 'match' may quote any part of the flagged line.
        if r["path"] not in file_lines:
            try:
                with open(os.path.join(a.head, r["path"]), encoding="utf-8", errors="replace") as f:
                    file_lines[r["path"]] = f.read(MAX_TARGET_BYTES).splitlines()
            except OSError:
                file_lines[r["path"]] = []
        lines = file_lines[r["path"]]
        n = r["start"]["line"]
        r["_line"] = lines[n - 1] if 0 < n <= len(lines) else ""

    waiver_file, doc, problems = load_waiver_file(a.base)
    waivers, invalid = validate_waivers(doc, today)
    problems += [(p, None) for p in invalid]
    for prob, line in problems:
        warning_cmds.append(command("warning", "CI policy waiver ignored", prob, waiver_file, line))

    blocking, warnings, waived = [], [], []
    for r in new:
        w = waiver_for(r, waivers)
        if w:
            waived.append((r, w))
            log_event(
                "waiver",
                rule=short_id(r),
                severity=severity(r),
                path=r["path"],
                line=r["start"]["line"],
                owner=str(w["owner"]),
                expires=w["expires"],
                reason=str(w["reason"]),
            )
            continue
        is_blocking = severity(r) in BLOCKING
        (blocking if is_blocking else warnings).append(r)
        (error_cmds if is_blocking else warning_cmds).append(annotation(r))
        log_event(
            "finding",
            rule=short_id(r),
            severity=severity(r),
            path=r["path"],
            line=r["start"]["line"],
            blocking=is_blocking,
        )
    legacy = len(head) - len(new)
    log_event(
        "summary",
        new_count=len(new),
        blocking_count=len(blocking),
        warning_count=len(warnings),
        waived_count=len(waived),
        legacy_count=legacy,
        unchecked_count=len(unchecked),
        waivers_valid=len(waivers),
        waivers_ignored=len(problems),
    )
    print("::endgroup::")
    code = 1 if blocking else 0

    # The decision is made. A bug in reporting it must not reach run(), which
    # would turn a block into a pass.
    try:
        report(
            error_cmds=error_cmds,
            warning_cmds=warning_cmds,
            md=summary_md(
                blocking=blocking,
                warnings=warnings,
                waived=waived,
                legacy_count=legacy,
                problems=[p for p, _ in problems],
                waiver_file=waiver_file,
                docs_url=a.docs_url,
                unchecked=unchecked,
            ),
            blocking_count=len(blocking),
            warning_count=len(warnings),
        )
    except Exception as e:
        print(command("warning", "CI policy report incomplete", f"{type(e).__name__}: {e}"))
    return code


def report(*, error_cmds, warning_cmds, md, blocking_count, warning_count):
    """Print the capped annotations and the verdict, and write the summary."""
    # The verdict is an error annotation too, so it takes one of the slots.
    for c in capped(error_cmds, "error", ANNOTATION_LIMIT - (1 if blocking_count else 0), "finding"):
        print(c)
    for c in capped(warning_cmds, "warning", ANNOTATION_LIMIT, "warning"):
        print(c)
    if blocking_count:
        url = run_url()
        where = f" The job summary lists each one and how to fix or waive it: {url}" if url else ""
        msg = f"New blocking findings: {blocking_count}.{where}"
        print(command("error", "CI policy", msg))
    else:
        print(f"CI policy: no new blocking findings. New warnings: {warning_count}.")
    write_summary(md)


def run(argv=None):
    """Run the check, passing it if the check itself fails.

    While the check is new, a bug in this script or a Semgrep failure must
    not block merges org-wide. The error shows as a warning, in the job
    summary and as an "error" log event, so it can be found and fixed.
    Blocking on errors can come back once the check has a track record.
    """
    try:
        return main(argv)
    except Exception as e:
        print("::endgroup::")
        detail = f"{type(e).__name__}: {e}"
        print(command("warning", "CI policy couldn't run", f"This change wasn't checked. The check passes so that a bug in it can't block merges. Error: {detail}"))
        log_event("error", error=type(e).__name__, detail=str(e))
        try:
            write_summary(f"## CI policy\n\nThe check couldn't run, so this change wasn't checked. It passes so that a bug in the check can't block merges.\n\nError: `{detail}`\n")
        except OSError:
            pass
        return 0


if __name__ == "__main__":
    sys.exit(run())

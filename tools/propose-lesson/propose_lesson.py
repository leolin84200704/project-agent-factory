#!/usr/bin/env python3
"""Submit cross-instance lessons via ephemeral git worktree PRs (exit 3 queues offline outbox)."""

from __future__ import annotations

import argparse
import datetime as dt
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

TOOL_DIR = Path(__file__).resolve().parent
FACTORY_ROOT = TOOL_DIR.parent.parent
DEFAULT_OUTBOX_DIR = Path.home() / ".local" / "state" / "paf" / "outbox"
DEFAULT_PUSH_TIMEOUT_SEC = 600
EXIT_QUEUED_OUTBOX = 3

KIND_TO_REPO = {
    "runtime-rule": "project-agent-factory",
    "scaffold-pattern": "personal-agent-factory",
}
SAFE_INSTANCE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
SAFE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
SLUG_STOPWORDS = frozenset({
    "a",
    "an",
    "and",
    "as",
    "at",
    "before",
    "after",
    "by",
    "for",
    "from",
    "in",
    "into",
    "is",
    "it",
    "just",
    "not",
    "of",
    "on",
    "or",
    "over",
    "that",
    "the",
    "their",
    "then",
    "this",
    "to",
    "via",
    "when",
    "while",
    "with",
})
PR_BODY_TARGET_RE = re.compile(r"^-\s+\*\*Target\*\*:\s+`([^`\r\n]+)`", re.MULTILINE)
PR_BODY_SOURCE_RE = re.compile(r"^-\s+\*\*Source\*\*:\s+([^\r\n]+)", re.MULTILINE)
SOURCE_PATH_RE = re.compile(r"[A-Za-z0-9_./-]*\d{4}-\d{2}-\d{2}[A-Za-z0-9_./-]*\.(?:md|json|jsonl|txt|log)")
# Match ONLY terminal hook failure lines — never the bare "[pre-push]" progress prefix
# printed before git contacts the remote, or post-hook transport failures would never queue.
PRE_PUSH_FAILURE_MARKERS = (
    "verification failed -- not pushing",
    "pre-push hook declined",
    "paf binary missing or not executable",
    "prisma generate failed",
    "build failed -- not pushing",
)
PAF_WATCHER_PATH = FACTORY_ROOT / "framework" / "scripts" / "paf_watcher.py"
GIT_LOCAL_ENV_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
)


class ValidationError(ValueError):
    """Input, policy, or collision error that must fail fast without retrying."""


class PrePushVerificationError(RuntimeError):
    """Push rejected by the local pre-push verification hook (retryable on outbox flush)."""


class TransportError(RuntimeError):
    """Network, remote push, or gh CLI failure eligible for offline outbox queuing."""


def _clean_git_env() -> dict[str, str]:
    env = dict(os.environ)
    for var in GIT_LOCAL_ENV_VARS:
        env.pop(var, None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _git(repo: Path, *args: str, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            env=_clean_git_env(),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TransportError(f"git {' '.join(args)} failed: {exc}") from exc


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _check_single_line(field: str, value: str) -> str:
    if "\n" in value or "\r" in value:
        raise ValidationError(f"{field} must be a single line without newlines")
    cleaned = value.strip()
    if not cleaned:
        raise ValidationError(f"{field} must not be empty")
    return cleaned


def _yaml_scalar(value: str) -> str:
    needs_quote = (
        any(ch in value for ch in (":", "#", '"', "'", "[", "]", "{", "}"))
        or value[0] in ("-", "*", "&", "!", "?", "@", "`", "|", ">", "%", ",")
    )
    if needs_quote:
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


def resolve_factory_dir(kind: str, override: Path | None = None) -> Path:
    if override is not None:
        resolved = override.expanduser().resolve()
        if not resolved.is_dir():
            raise ValidationError(f"factory directory does not exist: {resolved}")
        return resolved

    repo_name = KIND_TO_REPO[kind]
    candidates = [
        FACTORY_ROOT if repo_name == FACTORY_ROOT.name else FACTORY_ROOT.parent / repo_name,
        Path.home() / "src" / repo_name,
        Path.home() / "personal_project" / repo_name,
    ]
    for cand in candidates:
        if cand.is_dir() and (cand / ".git").exists():
            return cand.resolve()
    raise ValidationError(
        f"could not locate {repo_name} checkout in ~/src or ~/personal_project; pass --factory-dir"
    )


def validate_proposal(
    *,
    kind: str,
    instance: str,
    slug: str,
    source: str,
    target: str,
    cases: int,
    provenance_untrusted: str,
    body: str,
) -> dict[str, Any]:
    if kind not in KIND_TO_REPO:
        raise ValidationError(f"unsupported kind '{kind}'")
    inst = _check_single_line("instance", instance).lower()
    if not SAFE_INSTANCE_RE.match(inst):
        raise ValidationError(f"invalid instance code '{inst}' (expected lowercase kebab-case)")
    sl = _check_single_line("slug", slug).lower()
    if not SAFE_SLUG_RE.match(sl):
        raise ValidationError(f"invalid slug '{sl}' (expected lowercase kebab-case)")
    src = _check_single_line("source", source)
    if not ISO_DATE_RE.search(src):
        raise ValidationError("source must include a YYYY-MM-DD dated artifact")
    tgt = _check_single_line("target", target)
    if "core.md" in tgt.lower() or ".." in tgt or "/" in tgt or "\\" in tgt:
        raise ValidationError(f"refused target '{tgt}': CORE.md and path-like targets are forbidden")
    if cases < 1:
        raise ValidationError("cases must be >= 1")
    untrusted = _check_single_line("provenance_untrusted", provenance_untrusted).lower()
    if untrusted not in ("yes", "no"):
        raise ValidationError("provenance_untrusted must be 'yes' or 'no'")
    body_clean = body.strip()
    if not body_clean:
        raise ValidationError("lesson body must not be empty")
    return {
        "kind": kind,
        "instance": inst,
        "slug": sl,
        "source": src,
        "target": tgt,
        "cases": int(cases),
        "provenance_untrusted": untrusted,
        "body": body_clean,
    }


def render_inbox_markdown(proposal: dict[str, Any]) -> str:
    return (
        "---\n"
        f"instance: {proposal['instance']}\n"
        f"kind: {proposal['kind']}\n"
        f"source: {_yaml_scalar(proposal['source'])}\n"
        f"target: {_yaml_scalar(proposal['target'])}\n"
        f"cases: {proposal['cases']}\n"
        f"untrusted_input: {proposal['provenance_untrusted']}\n"
        "---\n\n"
        f"{proposal['body']}\n"
    )


def _escape_html_comment_tokens(text: str) -> str:
    return text.replace("<!--", "&lt;!--").replace("-->", "--&gt;")


def _load_paf_watcher() -> Any | None:
    if not PAF_WATCHER_PATH.is_file():
        return None
    import importlib.util

    name = "paf_propose_watcher"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, PAF_WATCHER_PATH)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _repo_requires_hmac(factory_dir: Path) -> bool:
    verify_cfg = factory_dir / ".agent-verify.json"
    if not verify_cfg.is_file():
        return False
    try:
        data = json.loads(verify_cfg.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    cons = data.get("consensus")
    return isinstance(cons, dict) and bool(cons.get("require_hmac", False))


def render_pr_body(
    proposal: dict[str, Any],
    inbox_rel: str,
    head_sha: str,
    *,
    author_family: str | None = None,
    base_branch: str = "main",
    factory_dir: Path | None = None,
    key_file: Path | None = None,
) -> str:
    safe_target = _escape_html_comment_tokens(str(proposal["target"]))
    safe_source = _escape_html_comment_tokens(str(proposal["source"]))
    lines = [
        f"Automated lesson proposal filed via `paf propose-lesson` into `{inbox_rel}`.",
        "",
        f"- **Kind**: `{proposal['kind']}`",
        f"- **Instance**: `{proposal['instance']}`",
        f"- **Target**: `{safe_target}`",
        f"- **Source**: {safe_source}",
        f"- **Cases**: {proposal['cases']}",
        f"- **Provenance (untrusted external input)**: `{proposal['provenance_untrusted']}`",
    ]
    if author_family:
        marker: dict[str, Any] = {
            "v": 1,
            "role": "author",
            "model_family": author_family,
            "verdict": "open",
            "head_sha": head_sha,
            "round": 1,
            "base_branch": base_branch,
        }
        require_hmac = _repo_requires_hmac(factory_dir) if factory_dir is not None else False
        emit_marker = True
        pw = _load_paf_watcher()
        if pw is not None:
            try:
                secret = pw.load_consensus_secret(key_file)
            except Exception:  # noqa: BLE001 - unreadable/shielded key degrades safely when optional
                secret = None
            if secret:
                pw.sign_marker_in_place(marker, secret, key_file=key_file, require_hmac=True)
            elif require_hmac:
                # Never emit an unsigned consensus marker on a repo that enforces require_hmac.
                emit_marker = False
        elif require_hmac:
            emit_marker = False
        if emit_marker:
            lines.extend(["", f"<!-- paf-consensus: {json.dumps(marker, separators=(',', ':'))} -->"])
    lines.append("")
    return "\n".join(lines)


def _detect_default_branch(factory_dir: Path) -> str:
    verify_cfg = factory_dir / ".agent-verify.json"
    if verify_cfg.is_file():
        try:
            data = json.loads(verify_cfg.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("default_branch"), str) and data["default_branch"].strip():
                return data["default_branch"].strip()
        except (OSError, ValueError):
            pass
    for candidate in ("main", "master"):
        res = _git(factory_dir, "rev-parse", "--verify", f"origin/{candidate}")
        if res.returncode == 0:
            return candidate
    return "main"


def _content_tokens(text: str) -> set[str]:
    cleaned = re.sub(r"^\[lesson:[a-z0-9-]+\]\s*", "", text.strip().lower())
    return {
        tok
        for tok in re.findall(r"[a-z0-9]+", cleaned)
        if len(tok) >= 2 and tok not in SLUG_STOPWORDS
    }


def _extract_body_heading(body: str) -> str:
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            return stripped.lstrip("#").strip()
    return ""


def _extract_source_artifacts(source: str) -> set[str]:
    return {m.group(0).lower() for m in SOURCE_PATH_RE.finditer(source or "")}


def find_duplicate_open_pr(
    proposal: dict[str, Any],
    open_prs: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Match an incoming proposal against open `lesson/<instance>/*` PRs."""
    prefix = f"lesson/{proposal['instance']}/"
    prop_slug = proposal["slug"].strip().lower()
    prop_slug_tokens = _content_tokens(prop_slug)
    prop_title_tokens = prop_slug_tokens | _content_tokens(_extract_body_heading(proposal.get("body", "")))
    prop_target = str(proposal.get("target") or "new").strip().lower()
    prop_sources = _extract_source_artifacts(str(proposal.get("source") or ""))

    for pr in open_prs:
        if not isinstance(pr, dict):
            continue
        head_ref = str(pr.get("headRefName") or "").strip()
        if not head_ref.startswith(prefix):
            continue
        open_slug = head_ref[len(prefix) :].strip().lower()
        open_title = str(pr.get("title") or "").strip()
        open_body = str(pr.get("body") or "")
        open_slug_tokens = _content_tokens(open_slug)
        open_all_tokens = open_slug_tokens | _content_tokens(open_title)

        target_match = PR_BODY_TARGET_RE.search(open_body)
        open_target = target_match.group(1).strip().lower() if target_match else ""
        source_match = PR_BODY_SOURCE_RE.search(open_body)
        open_sources = _extract_source_artifacts(source_match.group(1) if source_match else "")

        shared_slug = prop_slug_tokens & open_slug_tokens
        min_slug_len = min(len(prop_slug_tokens), len(open_slug_tokens)) if (prop_slug_tokens and open_slug_tokens) else 0
        slug_overlap = (len(shared_slug) / min_slug_len) if min_slug_len else 0.0
        seq_ratio = difflib.SequenceMatcher(None, prop_slug, open_slug).ratio()
        shared_all = prop_title_tokens & open_all_tokens
        union_all = prop_title_tokens | open_all_tokens
        jaccard_all = (len(shared_all) / len(union_all)) if union_all else 0.0
        min_all_len = min(len(prop_title_tokens), len(open_all_tokens)) if (prop_title_tokens and open_all_tokens) else 0
        all_overlap = (len(shared_all) / min_all_len) if min_all_len else 0.0
        shared_sources = prop_sources & open_sources
        has_topic_overlap = (
            (len(shared_all) >= 2 and (jaccard_all >= 0.20 or all_overlap >= 0.34))
            or seq_ratio >= 0.55
        )

        reason = ""
        if prop_slug == open_slug or (prop_slug_tokens and prop_slug_tokens == open_slug_tokens):
            reason = f"normalized_slug_match ({open_slug})"
        elif (len(shared_slug) >= 2 and slug_overlap >= 0.5) or seq_ratio >= 0.72 or (len(shared_all) >= 3 and jaccard_all >= 0.35):
            reason = f"title_or_slug_similarity ({open_slug})"
        elif shared_sources and has_topic_overlap:
            shared_src = sorted(shared_sources)[0]
            reason = f"same_source_artifact ({shared_src})"
        elif prop_target != "new" and open_target == prop_target and has_topic_overlap:
            reason = f"same_target_with_topic_overlap ({proposal['target']})"

        if reason:
            return {
                "number": pr.get("number"),
                "title": open_title,
                "branch": head_ref,
                "pr_url": str(pr.get("url") or ""),
                "reason": reason,
            }
    return None


def _list_open_instance_prs(factory_dir: Path, gh_bin: str) -> list[dict[str, Any]]:
    try:
        proc = subprocess.run(
            [
                gh_bin,
                "pr",
                "list",
                "--state",
                "open",
                "--limit",
                "200",
                "--json",
                "number,title,headRefName,body,url",
            ],
            cwd=factory_dir,
            env=_clean_git_env(),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TransportError(f"gh pr list failed to execute: {exc}") from exc

    if proc.returncode != 0:
        raise TransportError(
            f"gh pr list failed (exit {proc.returncode}): {(proc.stderr or proc.stdout).strip()[:300]}"
        )
    raw = (proc.stdout or "").strip()
    if not raw.startswith("["):
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    return parsed if isinstance(parsed, list) else []


def submit_in_ephemeral_worktree(
    factory_dir: Path,
    proposal: dict[str, Any],
    *,
    today: dt.date,
    author_family: str | None = None,
    key_file: Path | None = None,
    gh_bin: str = "gh",
    push_timeout_sec: int = DEFAULT_PUSH_TIMEOUT_SEC,
) -> dict[str, Any]:
    branch = f"lesson/{proposal['instance']}/{proposal['slug']}"
    inbox_rel = f"lessons-inbox/{today.isoformat()}-{proposal['instance']}-{proposal['slug']}.md"
    default_branch = _detect_default_branch(factory_dir)

    # Refuse to overwrite an existing local branch that may hold unmerged human/prior commits.
    if _git(factory_dir, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}").returncode == 0:
        raise ValidationError(
            f"local branch '{branch}' already exists; delete or rename it before reusing this slug"
        )

    # Check remote branch collision; transport failures queue to outbox while true collisions fail fast.
    ls_rem = _git(factory_dir, "ls-remote", "--heads", "origin", branch)
    if ls_rem.returncode != 0:
        raise TransportError(
            f"unable to query origin for {branch}: {(ls_rem.stderr or ls_rem.stdout).strip()[:300]}"
        )
    if ls_rem.stdout.strip():
        raise ValidationError(f"remote branch '{branch}' already exists on origin; choose a new slug")

    fetch = _git(factory_dir, "fetch", "--quiet", "origin", default_branch)
    if fetch.returncode != 0:
        raise TransportError(
            f"git fetch origin {default_branch} failed: {(fetch.stderr or fetch.stdout).strip()[:300]}"
        )

    dup_pr = find_duplicate_open_pr(proposal, _list_open_instance_prs(factory_dir, gh_bin))
    if dup_pr is not None:
        return {
            "status": "duplicate_open_pr",
            "factory": str(factory_dir),
            "branch": dup_pr["branch"],
            "existing_pr": dup_pr["number"],
            "pr_url": dup_pr["pr_url"],
            "duplicate_reason": dup_pr["reason"],
        }

    tmp_parent = Path(tempfile.mkdtemp(prefix="paf-lesson-wt-"))
    wt_dir = tmp_parent / "wt"
    worktree_created = False
    local_branch_created = False
    remote_pushed = False
    pr_opened = False

    try:
        wt_add = _git(
            factory_dir,
            "worktree",
            "add",
            "-b",
            branch,
            str(wt_dir),
            f"origin/{default_branch}",
        )
        if wt_add.returncode != 0:
            raise TransportError(
                f"git worktree add failed: {(wt_add.stderr or wt_add.stdout).strip()[:300]}"
            )
        worktree_created = True
        local_branch_created = True

        target_file = wt_dir / inbox_rel
        target_file.parent.mkdir(parents=True, exist_ok=True)
        target_file.write_text(render_inbox_markdown(proposal), encoding="utf-8")

        add_res = _git(wt_dir, "add", "--", inbox_rel)
        if add_res.returncode != 0:
            raise ValidationError(f"git add failed: {(add_res.stderr or add_res.stdout).strip()[:300]}")

        commit_msg = f"[lesson:{proposal['instance']}] {proposal['slug']}"
        commit_res = _git(wt_dir, "commit", "-m", commit_msg)
        if commit_res.returncode != 0:
            raise ValidationError(
                f"git commit failed: {(commit_res.stderr or commit_res.stdout).strip()[:300]}"
            )

        sha_res = _git(wt_dir, "rev-parse", "HEAD")
        if sha_res.returncode != 0 or not sha_res.stdout.strip():
            raise ValidationError("failed to resolve ephemeral worktree HEAD sha")
        head_sha = sha_res.stdout.strip()

        # Respect the repository's pre-push verification hook (never pass --no-verify) with
        # enough timeout headroom for full factory verification suites.
        push_res = _git(wt_dir, "push", "-u", "origin", branch, timeout=max(60, int(push_timeout_sec)))
        if push_res.returncode != 0:
            combined_push = ((push_res.stdout or "") + "\n" + (push_res.stderr or "")).strip()
            lower_push = combined_push.lower()
            if any(marker in lower_push for marker in PRE_PUSH_FAILURE_MARKERS):
                raise PrePushVerificationError(
                    f"git push rejected by pre-push verification: {combined_push[-400:]}"
                )
            raise TransportError(f"git push origin {branch} failed: {combined_push[-400:]}")
        remote_pushed = True

        pr_body = render_pr_body(
            proposal,
            inbox_rel,
            head_sha,
            author_family=author_family,
            base_branch=default_branch,
            factory_dir=factory_dir,
            key_file=key_file,
        )
        try:
            gh_proc = subprocess.run(
                [
                    gh_bin,
                    "pr",
                    "create",
                    "--base",
                    default_branch,
                    "--head",
                    branch,
                    "--title",
                    commit_msg,
                    "--body",
                    pr_body,
                ],
                cwd=wt_dir,
                env=_clean_git_env(),
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise TransportError(f"gh pr create failed to execute: {exc}") from exc

        if gh_proc.returncode != 0:
            raise TransportError(
                f"gh pr create failed (exit {gh_proc.returncode}): "
                f"{(gh_proc.stderr or gh_proc.stdout).strip()[:300]}"
            )
        pr_opened = True
        pr_url = (gh_proc.stdout or "").strip().splitlines()[-1] if (gh_proc.stdout or "").strip() else ""
        return {
            "status": "pr_opened",
            "factory": str(factory_dir),
            "branch": branch,
            "inbox_file": inbox_rel,
            "head_sha": head_sha,
            "pr_url": pr_url,
        }
    finally:
        # Never leave orphan remote branches if push succeeded before gh pr create failed,
        # and never let cleanup transport errors mask the primary error or skip temp removal.
        if remote_pushed and not pr_opened:
            try:
                _git(factory_dir, "push", "origin", "--delete", branch, timeout=max(60, int(push_timeout_sec)))
            except TransportError:
                pass
        if worktree_created:
            try:
                _git(factory_dir, "worktree", "remove", "--force", str(wt_dir))
                _git(factory_dir, "worktree", "prune")
            except TransportError:
                pass
        if local_branch_created:
            try:
                _git(factory_dir, "branch", "-D", branch)
            except TransportError:
                pass
        shutil.rmtree(tmp_parent, ignore_errors=True)


def queue_to_outbox(
    outbox_dir: Path,
    proposal: dict[str, Any],
    *,
    today: dt.date,
    factory_dir: Path,
    author_family: str | None,
    reason: str,
) -> Path:
    outbox_dir = outbox_dir.expanduser().resolve()
    outbox_dir.mkdir(parents=True, exist_ok=True)
    base_name = f"{today.isoformat()}-{proposal['instance']}-{proposal['slug']}"
    dest = outbox_dir / f"{base_name}.json"
    if dest.exists():
        # Disambiguate same-day proposals sharing a slug instead of silently overwriting prior work.
        now_stamp = dt.datetime.now(dt.timezone.utc).strftime("%H%M%S")
        digest = hashlib.sha256(
            json.dumps(proposal, sort_keys=True).encode("utf-8")
        ).hexdigest()[:6]
        dest = outbox_dir / f"{base_name}-{now_stamp}-{digest}.json"
        counter = 1
        while dest.exists():
            dest = outbox_dir / f"{base_name}-{now_stamp}-{digest}-{counter}.json"
            counter += 1
    record = {
        "schema_version": 1,
        "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "date": today.isoformat(),
        "factory_dir": str(factory_dir),
        "author_family": author_family,
        "queued_reason": reason,
        "proposal": proposal,
    }
    _atomic_write_json(dest, record)
    return dest


def record_deduped_proposal(
    outbox_dir: Path,
    proposal: dict[str, Any],
    *,
    today: dt.date,
    duplicate_info: dict[str, Any],
) -> Path:
    """Persist deduplicated proposal content under `<outbox_dir>/deduped/` so nothing is silently lost."""
    dedup_dir = outbox_dir.expanduser().resolve() / "deduped"
    dedup_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{today.isoformat()}-{proposal['instance']}-{proposal['slug']}"
    dest = dedup_dir / f"{stem}.md"
    if dest.exists():
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        dest = dedup_dir / f"{stem}-{stamp}.md"
    header = (
        f"<!-- deduped_against_pr: #{duplicate_info.get('existing_pr')} "
        f"url={duplicate_info.get('pr_url') or ''} "
        f"reason={duplicate_info.get('duplicate_reason') or ''} -->\n"
    )
    dest.write_text(header + render_inbox_markdown(proposal), encoding="utf-8")
    return dest


def _quarantine_outbox_item(item_path: Path, reason: str) -> Path:
    q_dir = item_path.parent / "quarantine"
    q_dir.mkdir(parents=True, exist_ok=True)
    dest = q_dir / item_path.name
    if dest.exists():
        dest = q_dir / f"{item_path.stem}-{int(dt.datetime.now(dt.timezone.utc).timestamp())}.json"
    shutil.move(str(item_path), str(dest))
    note = dest.with_suffix(".reason.txt")
    note.write_text(reason + "\n", encoding="utf-8")
    return dest


def flush_outbox(
    outbox_dir: Path,
    *,
    gh_bin: str = "gh",
    key_file: Path | None = None,
    push_timeout_sec: int = DEFAULT_PUSH_TIMEOUT_SEC,
    as_json: bool = False,
) -> int:
    outbox_dir = outbox_dir.expanduser().resolve()
    if not outbox_dir.is_dir():
        if as_json:
            print(json.dumps({"status": "empty", "flushed": 0, "failed": 0, "quarantined": 0, "items": []}))
        else:
            print(f"OUTBOX_EMPTY: {outbox_dir}")
        return 0

    files = sorted(outbox_dir.glob("*.json"))
    if not files:
        if as_json:
            print(json.dumps({"status": "empty", "flushed": 0, "failed": 0, "quarantined": 0, "items": []}))
        else:
            print(f"OUTBOX_EMPTY: {outbox_dir}")
        return 0

    flushed: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    quarantined: list[dict[str, Any]] = []
    for item_path in files:
        try:
            rec = json.loads(item_path.read_text(encoding="utf-8"))
            if not isinstance(rec, dict) or not isinstance(rec.get("proposal"), dict):
                raise ValidationError("corrupt outbox record: missing proposal object")
            proposal = validate_proposal(**rec["proposal"])
            factory_dir = resolve_factory_dir(
                proposal["kind"],
                Path(rec["factory_dir"]) if rec.get("factory_dir") else None,
            )
            item_date = dt.date.fromisoformat(str(rec.get("date") or dt.date.today().isoformat())[:10])
            res = submit_in_ephemeral_worktree(
                factory_dir,
                proposal,
                today=item_date,
                author_family=rec.get("author_family"),
                key_file=key_file,
                gh_bin=gh_bin,
                push_timeout_sec=push_timeout_sec,
            )
            if res.get("status") == "duplicate_open_pr":
                res["dedup_record"] = str(
                    record_deduped_proposal(outbox_dir, proposal, today=item_date, duplicate_info=res)
                )
            item_path.unlink()
            flushed.append({"file": item_path.name, **res})
        except (ValueError, KeyError, TypeError, ValidationError) as exc:
            q_path = _quarantine_outbox_item(item_path, str(exc))
            quarantined.append({"file": item_path.name, "quarantined_to": str(q_path), "error": str(exc)})
        except (OSError, PrePushVerificationError, TransportError) as exc:
            # Keep pre-push verification failures (e.g. transiently red main) and transport
            # failures in the outbox so a later flush retries them cleanly.
            failed.append({"file": item_path.name, "error": str(exc)})

    summary = {
        "status": "ok" if not failed else "partial_failure",
        "flushed": len(flushed),
        "failed": len(failed),
        "quarantined": len(quarantined),
        "items": flushed,
        "quarantined_items": quarantined,
        "errors": failed,
    }
    if as_json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"OUTBOX_FLUSH: flushed={len(flushed)} failed={len(failed)} quarantined={len(quarantined)}")
        for err in failed:
            print(f"  FAIL {err['file']}: {err['error']}", file=sys.stderr)
        for q in quarantined:
            print(f"  QUARANTINED {q['file']}: {q['error']}", file=sys.stderr)
    return 0 if not failed else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=tuple(KIND_TO_REPO.keys()), default=None)
    parser.add_argument("--instance", default=None)
    parser.add_argument("--slug", default=None)
    parser.add_argument("--source", default=None)
    parser.add_argument("--target", default="new")
    parser.add_argument("--cases", type=int, default=2)
    parser.add_argument("--provenance-untrusted", choices=("yes", "no"), default=None)
    parser.add_argument("--body-file", type=Path, default=None)
    parser.add_argument("--factory-dir", type=Path, default=None)
    parser.add_argument("--outbox-dir", type=Path, default=DEFAULT_OUTBOX_DIR)
    parser.add_argument("--author-family", choices=("claude", "gemini", "openai"), default=None)
    parser.add_argument("--key-file", type=Path, default=None)
    parser.add_argument("--gh-bin", default="gh")
    parser.add_argument("--push-timeout-sec", type=int, default=DEFAULT_PUSH_TIMEOUT_SEC)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--flush-outbox", action="store_true")
    parser.add_argument("--json", action="store_true", dest="as_json")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.flush_outbox:
        return flush_outbox(
            args.outbox_dir,
            gh_bin=args.gh_bin,
            key_file=args.key_file,
            push_timeout_sec=args.push_timeout_sec,
            as_json=args.as_json,
        )

    missing = [
        flag
        for flag, val in (
            ("--kind", args.kind),
            ("--instance", args.instance),
            ("--slug", args.slug),
            ("--source", args.source),
            ("--provenance-untrusted", args.provenance_untrusted),
            ("--body-file", args.body_file),
        )
        if val is None
    ]
    if missing:
        print(f"paf propose-lesson ERROR: missing required arguments: {', '.join(missing)}", file=sys.stderr)
        return 1

    body_path = args.body_file.expanduser()
    if not body_path.is_file():
        print(f"paf propose-lesson ERROR: body file not found: {body_path}", file=sys.stderr)
        return 1
    try:
        body_text = body_path.read_text(encoding="utf-8")
        proposal = validate_proposal(
            kind=args.kind,
            instance=args.instance,
            slug=args.slug,
            source=args.source,
            target=args.target,
            cases=args.cases,
            provenance_untrusted=args.provenance_untrusted,
            body=body_text,
        )
        factory_dir = resolve_factory_dir(proposal["kind"], args.factory_dir)
    except (OSError, UnicodeDecodeError, ValidationError) as exc:
        print(f"paf propose-lesson ERROR: {exc}", file=sys.stderr)
        return 1

    today = dt.date.today()
    inbox_rel = f"lessons-inbox/{today.isoformat()}-{proposal['instance']}-{proposal['slug']}.md"
    rendered = render_inbox_markdown(proposal)

    if args.dry_run:
        preview = {
            "status": "dry_run",
            "factory": str(factory_dir),
            "branch": f"lesson/{proposal['instance']}/{proposal['slug']}",
            "inbox_file": inbox_rel,
            "content": rendered,
        }
        if args.as_json:
            print(json.dumps(preview, indent=2))
        else:
            print(f"DRY_RUN_PROPOSE_LESSON: {preview['branch']} -> {factory_dir / inbox_rel}")
        return 0

    try:
        res = submit_in_ephemeral_worktree(
            factory_dir,
            proposal,
            today=today,
            author_family=args.author_family,
            key_file=args.key_file,
            gh_bin=args.gh_bin,
            push_timeout_sec=args.push_timeout_sec,
        )
        if res.get("status") == "duplicate_open_pr":
            res["dedup_record"] = str(
                record_deduped_proposal(args.outbox_dir, proposal, today=today, duplicate_info=res)
            )
        if args.as_json:
            print(json.dumps(res, indent=2))
        elif res.get("status") == "duplicate_open_pr":
            ref = res.get("pr_url") or f"PR #{res.get('existing_pr')}" or res["branch"]
            print(f"LESSON_PR_ALREADY_OPEN: {ref} ({res.get('duplicate_reason')}; saved={res.get('dedup_record')})")
        else:
            print(f"LESSON_PR_OPENED: {res['pr_url'] or res['branch']} ({res['inbox_file']})")
        return 0
    except (ValidationError, PrePushVerificationError) as exc:
        print(f"paf propose-lesson REFUSED: {exc}", file=sys.stderr)
        return 1
    except TransportError as exc:
        queued = queue_to_outbox(
            args.outbox_dir,
            proposal,
            today=today,
            factory_dir=factory_dir,
            author_family=args.author_family,
            reason=str(exc),
        )
        payload = {
            "status": "queued_outbox",
            "outbox_file": str(queued),
            "reason": str(exc),
        }
        if args.as_json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"QUEUED_TO_OUTBOX: {queued} ({exc})")
        return EXIT_QUEUED_OUTBOX


if __name__ == "__main__":
    sys.exit(main())

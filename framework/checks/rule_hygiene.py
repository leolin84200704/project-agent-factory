#!/usr/bin/env python3
"""Deterministic rule and markdown bloat guardrail (`rule_hygiene.py`).

Enforces repo-wide markdown ceilings, per-file byte/bullet/section caps,
forbidden legacy paths, and incident-narrative bans declared under
`rule_hygiene` in `.agent-verify.json`.
"""

from __future__ import annotations

import argparse
from datetime import date
import fnmatch
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Any

GIT_LOCAL_ENV_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
)
ENFORCED_BY_RE = re.compile(r"\benforced-by\s*:", re.IGNORECASE)
LIST_ITEM_RE = re.compile(r"^(?:[-*]|\d+\.)\s+")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MD_LINK_RE = re.compile(r"^\[[^\]]*\]\(([^)]+)\)$")
MD_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
LIFECYCLE_PLACEHOLDERS = {"tbd", "todo", "n/a", "na", "none", "-", "\u2014", "unknown"}
DEFAULT_SCRIPT_EXTS = (".py", ".sh", ".js", ".ts", ".mjs", ".cjs")
DEFAULT_IGNORE_GLOBS = (
    "**/test_*.py",
    "**/*_test.py",
    "**/*.test.*",
    "**/*.spec.*",
    "**/__init__.py",
    "**/conftest.py",
)
GADGET_ALLOWED_KEYS = {"path", "purpose", "run_when", "retire_when", "expires_on", "thin_shim", "notes"}
INCIDENT_STORY_RES = (
    re.compile(r"\u771f\u5be6\u6848\u4f8b|\u771f\u5be6\u4e8b\u6545|\u7576\u65e5\u5be6\u4f8b|\u5be6\u6e2c"),
    re.compile(r"(?<![0-9A-Za-z_-])(?:VP-\d+|PR\s*#\d+)(?![0-9A-Za-z_-])"),
    re.compile(r"(?<![0-9A-Za-z_-])202\d-\d{2}-\d{2}(?![0-9A-Za-z_-])"),
)


def _is_pos_int(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, int) and val > 0


def _norm_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _safe_rel_path(repo: Path, raw: str) -> tuple[str | None, Path | None]:
    clean = raw.strip().replace("\\", "/")
    while clean.startswith("./"):
        clean = clean[2:]
    if not clean or clean.startswith("/") or ".." in PurePosixPath(clean).parts:
        return None, None
    resolved = (repo / clean).resolve()
    try:
        resolved.relative_to(repo.resolve())
    except ValueError:
        return None, None
    return clean, resolved


def _matches_any_glob(rel: str, patterns: list[str]) -> bool:
    p = PurePosixPath(rel)
    for pat in patterns:
        if fnmatch.fnmatch(rel, pat) or p.match(pat):
            return True
        if pat.startswith("**/") and fnmatch.fnmatch(rel, pat[3:]):
            return True
    return False


def _is_script_file(path: Path, exts: set[str]) -> bool:
    if path.suffix.lower() in exts:
        return True
    if path.suffix == "" and path.is_file():
        try:
            with path.open("rb") as fh:
                return fh.read(2) == b"#!"
        except OSError:
            return False
    return False


def _code_line_count(path: Path) -> int:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return 0
    count = 0
    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("#") or s.startswith("//"):
            continue
        count += 1
    return count


def _clean_md_path_cell(cell: str) -> str:
    s = cell.strip()
    m = MD_LINK_RE.match(s)
    if m:
        s = m.group(1).strip()
    if len(s) >= 2 and s[0] == "`" and s[-1] == "`":
        s = s[1:-1].strip()
    return s


def _split_md_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [c.strip() for c in stripped.split("|")]


def _parse_feature_map_gadgets(
    repo: Path,
    rel_file: str,
    problems: list[str],
) -> list[tuple[str, dict[str, Any]]]:
    clean_rel, fpath = _safe_rel_path(repo, rel_file)
    if clean_rel is None or fpath is None or not fpath.is_file():
        problems.append(f"gadget_lifecycle: feature_map_tables file missing or invalid: {rel_file}")
        return []
    try:
        lines = fpath.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        problems.append(f"gadget_lifecycle: unreadable UTF-8 table file {clean_rel} ({exc})")
        return []

    records: list[tuple[str, dict[str, Any]]] = []
    tables_found = 0
    i = 0
    n = len(lines)
    while i + 1 < n:
        if "|" in lines[i] and MD_SEP_RE.match(lines[i + 1]):
            raw_headers = _split_md_row(lines[i])
            headers = [_norm_key(c) for c in raw_headers]
            path_col = next((idx for idx, h in enumerate(headers) if h in ("path", "script", "file", "gadget")), None)
            purpose_col = next((idx for idx, h in enumerate(headers) if h == "purpose"), None)
            run_col = next((idx for idx, h in enumerate(headers) if h == "run_when"), None)
            retire_col = next((idx for idx, h in enumerate(headers) if h == "retire_when"), None)
            exp_col = next((idx for idx, h in enumerate(headers) if h == "expires_on"), None)
            shim_col = next((idx for idx, h in enumerate(headers) if h in ("thin_shim", "shim")), None)
            if None not in (path_col, purpose_col, run_col, retire_col):
                tables_found += 1
                for idx, h in enumerate(headers):
                    if h.startswith("expire") and h != "expires_on":
                        problems.append(
                            f"gadget_lifecycle: {clean_rel}:{i + 1}: misspelled expiry column header "
                            f"{raw_headers[idx]!r}; use 'Expires On'"
                        )
                i += 2
                while i < n and "|" in lines[i] and lines[i].strip():
                    cells = _split_md_row(lines[i])
                    if len(cells) >= max(path_col, purpose_col, run_col, retire_col) + 1:
                        rec: dict[str, Any] = {
                            "path": _clean_md_path_cell(cells[path_col]),
                            "purpose": cells[purpose_col].strip(),
                            "run_when": cells[run_col].strip(),
                            "retire_when": cells[retire_col].strip(),
                            "_source": f"{clean_rel}:{i + 1}",
                            "_from_md": True,
                        }
                        if exp_col is not None and exp_col < len(cells):
                            exp_raw = cells[exp_col].strip().strip("`")
                            if exp_raw and exp_raw not in ("-", "\u2014"):
                                rec["expires_on"] = exp_raw
                        if shim_col is not None and shim_col < len(cells):
                            rec["thin_shim"] = cells[shim_col].strip().lower() in ("true", "yes", "shim", "1")
                        records.append((rec["_source"], rec))
                    i += 1
                continue
        i += 1

    if tables_found == 0:
        problems.append(
            f"gadget_lifecycle: {clean_rel} has no lifecycle table with Path/Purpose/Run When/Retire When columns"
        )
    return records


def _parse_json_manifest_gadgets(
    repo: Path,
    manifest_rel: str,
    problems: list[str],
) -> list[tuple[str, dict[str, Any]]]:
    clean_rel, mpath = _safe_rel_path(repo, manifest_rel)
    if clean_rel is None or mpath is None or not mpath.is_file():
        problems.append(f"gadget_lifecycle: manifest missing or invalid path: {manifest_rel}")
        return []
    try:
        raw = json.loads(mpath.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(f"gadget_lifecycle: invalid JSON in {clean_rel}: {exc}")
        return []

    records: list[tuple[str, dict[str, Any]]] = []
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict) and isinstance(raw.get("gadgets"), list):
        items = raw["gadgets"]
    elif isinstance(raw, dict):
        items = []
        for k, v in raw.items():
            if not isinstance(v, dict):
                problems.append(f"gadget_lifecycle: {clean_rel}[{k!r}] must be an object")
                continue
            merged = dict(v)
            merged.setdefault("path", k)
            items.append(merged)
    else:
        problems.append(f"gadget_lifecycle: {clean_rel} must be a JSON object or list")
        return []

    for idx, entry in enumerate(items):
        src = f"{clean_rel}[{idx}]"
        if not isinstance(entry, dict):
            problems.append(f"gadget_lifecycle: {src} must be an object")
            continue
        unknown = sorted(set(entry.keys()) - GADGET_ALLOWED_KEYS)
        if unknown:
            problems.append(f"gadget_lifecycle: {src} has unknown field(s): {', '.join(unknown)}")
        rec = dict(entry)
        rec["_source"] = src
        rec["_from_md"] = False
        records.append((src, rec))
    return records


def check_gadget_lifecycle(
    repo: Path,
    cfg: Any,
    tracked: set[str],
    today: date,
    problems: list[str],
) -> None:
    """Verify child-repo script lifecycle metadata, expiry dates, registration, and factory deduplication."""
    if not isinstance(cfg, dict):
        problems.append("`rule_hygiene.gadget_lifecycle` must be an object")
        return

    manifest_rel = cfg.get("manifest")
    table_files = cfg.get("feature_map_tables") or []
    if not manifest_rel and not table_files:
        problems.append("gadget_lifecycle requires `manifest` and/or `feature_map_tables`")
        return
    if table_files and not isinstance(table_files, list):
        problems.append("`gadget_lifecycle.feature_map_tables` must be a list of paths")
        return

    raw_records: list[tuple[str, dict[str, Any]]] = []
    if manifest_rel is not None:
        if not isinstance(manifest_rel, str) or not manifest_rel.strip():
            problems.append("`gadget_lifecycle.manifest` must be a non-empty string")
        else:
            raw_records.extend(_parse_json_manifest_gadgets(repo, manifest_rel, problems))
    for tf in table_files:
        if not isinstance(tf, str) or not tf.strip():
            problems.append("`gadget_lifecycle.feature_map_tables` entries must be non-empty strings")
            continue
        raw_records.extend(_parse_feature_map_gadgets(repo, tf, problems))

    allow_shims_raw = cfg.get("allow_shims") or []
    if not isinstance(allow_shims_raw, list) or not all(isinstance(x, str) for x in allow_shims_raw):
        problems.append("`gadget_lifecycle.allow_shims` must be a list of strings")
        allow_shims: set[str] = set()
    else:
        allow_shims = {x.strip().lstrip("./").replace("\\", "/") for x in allow_shims_raw if x.strip()}

    max_shim_lines = cfg.get("max_shim_lines", 40)
    if not _is_pos_int(max_shim_lines):
        problems.append("`gadget_lifecycle.max_shim_lines` must be a positive integer")
        max_shim_lines = 40

    registered: dict[str, dict[str, Any]] = {}
    for src, rec in raw_records:
        raw_path = rec.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            problems.append(f"gadget_lifecycle: {src} missing or empty 'path'")
            continue
        clean_path, resolved = _safe_rel_path(repo, raw_path)
        if clean_path is None or resolved is None:
            problems.append(f"gadget_lifecycle: {src} path {raw_path!r} must be relative inside repo")
            continue
        if clean_path in registered:
            problems.append(f"gadget_lifecycle: duplicate registration for '{clean_path}' ({src})")
            continue
        registered[clean_path] = rec
        if not resolved.is_file():
            problems.append(f"gadget_lifecycle: declared gadget '{clean_path}' does not exist ({src})")

        for field in ("purpose", "run_when", "retire_when"):
            val = rec.get(field)
            if not isinstance(val, str) or not val.strip():
                problems.append(f"gadget_lifecycle: '{clean_path}' missing or empty '{field}' ({src})")
            elif val.strip().lower() in LIFECYCLE_PLACEHOLDERS:
                problems.append(
                    f"gadget_lifecycle: '{clean_path}' field '{field}' cannot be placeholder {val.strip()!r}"
                )

        if "expires_on" in rec and rec["expires_on"] is not None:
            exp_val = rec["expires_on"]
            if not isinstance(exp_val, str) or not ISO_DATE_RE.match(exp_val.strip()):
                problems.append(
                    f"gadget_lifecycle: '{clean_path}' expires_on must be ISO YYYY-MM-DD ({src})"
                )
            else:
                exp_str = exp_val.strip()
                try:
                    exp_date = date.fromisoformat(exp_str)
                except ValueError:
                    problems.append(
                        f"gadget_lifecycle: '{clean_path}' expires_on has invalid calendar date '{exp_str}'"
                    )
                else:
                    if exp_date < today:
                        problems.append(
                            f"gadget_lifecycle: expired zombie gadget '{clean_path}' "
                            f"(expires_on={exp_str} < today={today.isoformat()}); delete or renew"
                        )

    watched_dirs = cfg.get("watched_dirs") or []
    if not isinstance(watched_dirs, list):
        problems.append("`gadget_lifecycle.watched_dirs` must be a list of directories")
        watched_dirs = []
    exts_cfg = cfg.get("script_extensions")
    exts = (
        {e.lower() if e.startswith(".") else f".{e.lower()}" for e in exts_cfg if isinstance(e, str) and e.strip()}
        if isinstance(exts_cfg, list) and exts_cfg
        else set(DEFAULT_SCRIPT_EXTS)
    )
    ignore_cfg = cfg.get("ignore_globs")
    ignore_globs = (
        [g for g in ignore_cfg if isinstance(g, str) and g.strip()]
        if isinstance(ignore_cfg, list)
        else list(DEFAULT_IGNORE_GLOBS)
    )

    visible_git_files = tracked | untracked_files(repo) if tracked else set()
    discovered_scripts: list[str] = []
    for raw_dir in watched_dirs:
        if not isinstance(raw_dir, str) or not raw_dir.strip():
            problems.append("`gadget_lifecycle.watched_dirs` entries must be non-empty strings")
            continue
        clean_dir, dir_path = _safe_rel_path(repo, raw_dir.rstrip("/"))
        if clean_dir is None or dir_path is None or not dir_path.is_dir():
            problems.append(f"gadget_lifecycle: watched_dir missing or invalid: {raw_dir}")
            continue
        prefix = f"{clean_dir}/"
        if visible_git_files:
            candidates = [repo / r for r in sorted(visible_git_files) if r.startswith(prefix)]
        else:
            candidates = sorted(p for p in dir_path.rglob("*") if p.is_file() and ".git" not in p.parts)
        for cand in candidates:
            if not cand.is_file() or cand.is_symlink():
                continue
            rel = cand.relative_to(repo).as_posix()
            if _matches_any_glob(rel, ignore_globs):
                continue
            if _is_script_file(cand, exts):
                discovered_scripts.append(rel)
                if rel not in registered:
                    problems.append(f"gadget_lifecycle: unregistered zombie script in watched_dirs: {rel}")

    shared_raw = cfg.get("shared_tool_names") or []
    if not isinstance(shared_raw, list) or not all(isinstance(x, str) for x in shared_raw):
        problems.append("`gadget_lifecycle.shared_tool_names` must be a list of strings")
        shared_map: dict[str, str] = {}
    else:
        shared_map = {_norm_key(x): x for x in shared_raw if x.strip()}

    if shared_map:
        all_script_rels = sorted(set(discovered_scripts) | set(registered.keys()))
        for rel in all_script_rels:
            stem_key = _norm_key(PurePosixPath(rel).stem)
            matched_tool = shared_map.get(stem_key)
            if matched_tool is None and stem_key.startswith("run_"):
                matched_tool = shared_map.get(stem_key[4:])
            if matched_tool is None:
                continue
            rec = registered.get(rel, {})
            is_shim = rel in allow_shims or rec.get("thin_shim") is True
            if not is_shim:
                problems.append(
                    f"gadget_lifecycle: '{rel}' duplicates shared factory tool '{matched_tool}' "
                    "(remove duplicate or declare as thin shim delegating to factory)"
                )
            else:
                lines_cnt = _code_line_count(repo / rel)
                if lines_cnt > max_shim_lines:
                    problems.append(
                        f"gadget_lifecycle: thin shim '{rel}' has {lines_cnt} code lines "
                        f"(> {max_shim_lines} limit); delegate to factory tool instead of duplicating logic"
                    )


def _clean_git_env() -> dict[str, str]:
    env = dict(os.environ)
    for var in GIT_LOCAL_ENV_VARS:
        env.pop(var, None)
    return env


def tracked_files(repo: Path) -> set[str]:
    if not (repo / ".git").exists():
        return set()
    res = subprocess.run(
        ["git", "-C", str(repo), "ls-files"],
        capture_output=True,
        text=True,
        env=_clean_git_env(),
        check=True,
    )
    return {ln.strip() for ln in res.stdout.splitlines() if ln.strip()}


def untracked_files(repo: Path) -> set[str]:
    if not (repo / ".git").exists():
        return set()
    res = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "--others", "--exclude-standard"],
        capture_output=True,
        text=True,
        env=_clean_git_env(),
        check=True,
    )
    return {ln.strip() for ln in res.stdout.splitlines() if ln.strip()}


def check_rule_hygiene(repo: Path, *, today: date | None = None) -> tuple[bool, list[str]]:
    effective_today = today or date.today()
    repo = repo.expanduser().resolve()
    cfg_path = repo / ".agent-verify.json"
    if not cfg_path.is_file():
        return False, [f"missing {cfg_path}"]
    try:
        contract = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, [f"invalid JSON in {cfg_path}: {exc}"]

    hygiene = contract.get("rule_hygiene")
    if not isinstance(hygiene, dict) or not hygiene:
        return False, [".agent-verify.json has no `rule_hygiene` object"]

    tracked = tracked_files(repo)
    problems: list[str] = []

    forbidden = hygiene.get("forbidden_paths") or []
    if not isinstance(forbidden, list):
        problems.append("`rule_hygiene.forbidden_paths` must be a list of paths")
    else:
        for rel in forbidden:
            if not isinstance(rel, str) or not rel.strip():
                problems.append("`rule_hygiene.forbidden_paths` entries must be non-empty strings")
                continue
            rel_clean = rel.strip()
            if rel_clean in tracked or (repo / rel_clean).exists():
                problems.append(f"forbidden legacy/duplicate file still exists: {rel_clean}")

    max_total_md = hygiene.get("max_total_md_bytes")
    if max_total_md is not None:
        if not _is_pos_int(max_total_md):
            problems.append("`rule_hygiene.max_total_md_bytes` must be a positive integer")
        else:
            md_candidates = (
                [repo / r for r in sorted(tracked) if r.endswith(".md")]
                if tracked
                else sorted(p for p in repo.rglob("*.md") if ".git" not in p.parts)
            )
            total_md_bytes = sum(
                p.stat().st_size for p in md_candidates if p.is_file() and not p.is_symlink()
            )
            print(f"rule_hygiene total markdown: {total_md_bytes:,} / {max_total_md:,} bytes")
            if total_md_bytes > max_total_md:
                problems.append(
                    f"total markdown is {total_md_bytes:,} bytes, over {max_total_md:,} ceiling "
                    f"by {total_md_bytes - max_total_md:,} (trim obsolete prose before adding new text)"
                )

    file_limits = hygiene.get("file_limits") or {}
    if not isinstance(file_limits, dict):
        problems.append("`rule_hygiene.file_limits` must be an object")
    else:
        for rel, spec in file_limits.items():
            if not isinstance(spec, dict):
                problems.append(f"`rule_hygiene.file_limits[{rel!r}]` must be an object")
                continue
            fpath = repo / rel
            if not fpath.is_file():
                problems.append(f"configured rule file missing: {rel}")
                continue
            raw_bytes = fpath.stat().st_size
            try:
                text = fpath.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                problems.append(f"{rel}: unreadable UTF-8 rule file ({exc})")
                continue

            max_b = spec.get("max_bytes")
            if max_b is not None:
                if not _is_pos_int(max_b):
                    problems.append(f"{rel}: `max_bytes` must be a positive integer")
                else:
                    print(f"rule_hygiene ({rel}): {raw_bytes:,} / {max_b:,} bytes")
                    if raw_bytes > max_b:
                        problems.append(
                            f"{rel} is {raw_bytes:,} bytes, over {max_b:,} ceiling by {raw_bytes - max_b:,}"
                        )

            max_bullet = spec.get("max_bullet_chars")
            if max_bullet is not None and not _is_pos_int(max_bullet):
                problems.append(f"{rel}: `max_bullet_chars` must be a positive integer")
            enforced_max = spec.get("enforced_by_max_chars")
            if enforced_max is not None and not _is_pos_int(enforced_max):
                problems.append(f"{rel}: `enforced_by_max_chars` must be a positive integer")
            forbid_stories = bool(spec.get("forbid_incident_narratives", False))
            in_frontmatter = False
            inspected_lines = 0
            bullet_count = 0
            lines = text.splitlines()
            for idx, line in enumerate(lines, start=1):
                if idx == 1 and line.strip() == "---":
                    in_frontmatter = True
                    continue
                if in_frontmatter:
                    if line.strip() == "---":
                        in_frontmatter = False
                    continue
                stripped = line.rstrip()
                if stripped:
                    inspected_lines += 1
                if forbid_stories and stripped:
                    for rx in INCIDENT_STORY_RES:
                        m = rx.search(stripped)
                        if m:
                            problems.append(
                                f"{rel}:{idx}: incident narrative or date marker {m.group(0)!r} "
                                "is forbidden inside active rules (leave history in git/PRs)"
                            )
                            break
                if line.startswith("## ") or not LIST_ITEM_RE.match(line.lstrip()):
                    continue
                bullet_count += 1
                if _is_pos_int(max_bullet) and len(stripped) > max_bullet:
                    problems.append(
                        f"{rel}:{idx}: bullet length {len(stripped)} exceeds {max_bullet} chars"
                    )
                if _is_pos_int(enforced_max) and ENFORCED_BY_RE.search(stripped):
                    if len(stripped) > enforced_max:
                        problems.append(
                            f"{rel}:{idx}: enforced-by bullet length {len(stripped)} exceeds "
                            f"{enforced_max} chars (keep only title + enforced-by pointer)"
                        )

            if in_frontmatter:
                problems.append(f"{rel}: unclosed YAML frontmatter (missing closing '---')")
            else:
                if (_is_pos_int(max_bullet) or _is_pos_int(enforced_max)) and bullet_count == 0:
                    problems.append(f"{rel}: guard inspected 0 bullets (empty or unparseable rule file)")
                if forbid_stories and inspected_lines == 0:
                    problems.append(f"{rel}: guard inspected 0 content lines")

            max_sec_b = spec.get("max_section_bytes")
            if max_sec_b is not None:
                if not _is_pos_int(max_sec_b):
                    problems.append(f"{rel}: `max_section_bytes` must be a positive integer")
                else:
                    sections = re.split(r"(?m)(?=^## )", text)
                    for sec in sections:
                        if not sec.startswith("## "):
                            continue
                        hdr = sec.splitlines()[0].strip()
                        sec_bytes = len(sec.encode("utf-8"))
                        if sec_bytes > max_sec_b:
                            problems.append(
                                f"{rel} ({hdr[:50]}): section size {sec_bytes:,} bytes exceeds {max_sec_b:,}"
                            )

    if "journal" in hygiene and hygiene["journal"] is not None:
        journal_cfg = hygiene["journal"]
        if not isinstance(journal_cfg, dict):
            problems.append("`rule_hygiene.journal` must be an object")
        elif journal_cfg.get("enabled") is not False:
            jh_path = Path(__file__).resolve().parent / "journal_hygiene.py"
            spec = importlib.util.spec_from_file_location("paf_journal_hygiene", jh_path)
            if spec is None or spec.loader is None:
                problems.append(f"cannot load journal_hygiene from {jh_path}")
            else:
                jh = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(jh)
                j_ok, j_findings, _ = jh.check_journal_hygiene(repo, cfg=journal_cfg)
                if not j_ok:
                    for item in j_findings:
                        problems.append(f"journal:{item['rule']}: {item['message']}")

    if "gadget_lifecycle" in hygiene and hygiene["gadget_lifecycle"] is not None:
        check_gadget_lifecycle(repo, hygiene["gadget_lifecycle"], tracked, effective_today, problems)

    return len(problems) == 0, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--today", default="", help="override YYYY-MM-DD date for gadget expiry checks")
    args = parser.parse_args(argv)
    today_val: date | None = None
    if args.today:
        if not ISO_DATE_RE.match(args.today.strip()):
            print(f"FAILED rule_hygiene: invalid --today '{args.today}' (expected YYYY-MM-DD)")
            return 1
        try:
            today_val = date.fromisoformat(args.today.strip())
        except ValueError:
            print(f"FAILED rule_hygiene: invalid calendar date --today '{args.today}'")
            return 1
    ok, problems = check_rule_hygiene(args.repo, today=today_val)
    if not ok:
        print(f"FAILED rule_hygiene with {len(problems)} finding(s):")
        for p in problems:
            print(f"  [rule_hygiene] {p}")
        return 1
    print("rule_hygiene: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())

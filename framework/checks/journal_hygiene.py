#!/usr/bin/env python3
"""Deterministic journal hygiene, bi-temporal schema, and overlap admission check."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path
from typing import Any

DEFAULT_REQUIRED_SECTIONS = ("## Facts", "## Decisions", "## Next", "## Refs")
DEFAULT_MAX_BYTES = 4000
DEFAULT_MAX_CODE_BLOCK_LINES = 10
DEFAULT_DEDUP_WINDOW_DAYS = 3
DEFAULT_MAX_SIMILARITY = 0.55
OVERLAP_GUIDANCE = "UPDATE the existing journal instead of creating an overlapping file"

JOURNAL_NAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-(.+)\.md$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})")


def _is_pos_int(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, int) and val > 0


def _is_nonneg_int(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, int) and val >= 0


def parse_iso_date(val: Any) -> dt.date | None:
    if isinstance(val, dt.datetime):
        return val.date()
    if isinstance(val, dt.date):
        return val
    if isinstance(val, str):
        s = val.strip()
        if ISO_DATE_RE.match(s):
            try:
                return dt.date.fromisoformat(s)
            except ValueError:
                return None
    return None


def _parse_scalar(raw: str) -> Any:
    s = raw.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        inner = s[1:-1]
        if s[0] == '"':
            return inner.replace('\\"', '"').replace("\\\\", "\\")
        return inner.replace("''", "'")
    if s in ("", "null", "~"):
        return None
    if s.lower() == "true":
        return True
    if s.lower() == "false":
        return False
    return s


def _split_flow_list(inner: str) -> list[Any]:
    if not inner.strip():
        return []
    items: list[Any] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if quote is not None:
            buf.append(ch)
            if quote == '"' and ch == "\\" and i + 1 < n:
                buf.append(inner[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            buf.append(ch)
        elif ch == ",":
            tok = "".join(buf).strip()
            if tok:
                items.append(_parse_scalar(tok))
            buf = []
        else:
            buf.append(ch)
        i += 1
    tok = "".join(buf).strip()
    if tok:
        items.append(_parse_scalar(tok))
    return items


def parse_frontmatter(text: str) -> tuple[dict[str, Any] | None, str, str | None]:
    norm = text.replace("\r\n", "\n")
    if not norm.startswith("---\n"):
        return None, norm, "missing YAML frontmatter opening '---'"
    lines = norm.split("\n")
    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return None, norm, "unclosed YAML frontmatter (missing closing '---')"

    meta: dict[str, Any] = {}
    list_key: str | None = None
    for line in lines[1:end_idx]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and list_key is not None:
            meta.setdefault(list_key, []).append(_parse_scalar(stripped[2:]))
            continue
        if line[0].isspace():
            continue
        if ":" not in line:
            continue
        key, _, raw = line.partition(":")
        key = key.strip()
        raw = raw.strip()
        list_key = None
        if raw.startswith("[") and raw.endswith("]"):
            meta[key] = _split_flow_list(raw[1:-1])
        elif not raw:
            list_key = key
            meta[key] = []
        else:
            meta[key] = _parse_scalar(raw)

    body = "\n".join(lines[end_idx + 1 :])
    return meta, body, None


def load_journal_config(
    repo: Path, override_cfg: dict[str, Any] | None = None
) -> tuple[dict[str, Any], list[str]]:
    raw: dict[str, Any] = {}
    errors: list[str] = []
    configured = False
    if override_cfg is not None:
        if not isinstance(override_cfg, dict):
            return {}, ["`rule_hygiene.journal` must be an object"]
        raw = override_cfg
        configured = True
    else:
        cfg_path = repo / ".agent-verify.json"
        if cfg_path.is_file():
            try:
                contract = json.loads(cfg_path.read_text(encoding="utf-8"))
                rh = contract.get("rule_hygiene") if isinstance(contract, dict) else None
                if isinstance(rh, dict) and "journal" in rh and rh["journal"] is not None:
                    if not isinstance(rh["journal"], dict):
                        return {}, ["`rule_hygiene.journal` must be an object"]
                    raw = rh["journal"]
                    configured = True
            except (OSError, ValueError) as exc:
                return {}, [f"invalid JSON in {cfg_path}: {exc}"]

    enabled_raw = raw.get("enabled", True)
    if not isinstance(enabled_raw, bool):
        errors.append("`rule_hygiene.journal.enabled` must be a boolean")
        enabled = True
    else:
        enabled = enabled_raw
    if not enabled:
        configured = False

    journal_dir = raw.get("dir", "journal")
    if not isinstance(journal_dir, str) or not journal_dir.strip():
        errors.append("`rule_hygiene.journal.dir` must be a non-empty string")
        journal_dir = "journal"

    enforce_since_raw = raw.get("enforce_since")
    enforce_since_date: dt.date | None = None
    if enforce_since_raw is not None:
        enforce_since_date = parse_iso_date(enforce_since_raw)
        if enforce_since_date is None:
            errors.append("`rule_hygiene.journal.enforce_since` must be an ISO YYYY-MM-DD date")

    req_sections = raw.get("required_sections", list(DEFAULT_REQUIRED_SECTIONS))
    if not isinstance(req_sections, list) or not all(
        isinstance(s, str) and s.strip() for s in req_sections
    ):
        errors.append("`rule_hygiene.journal.required_sections` must be a list of non-empty strings")
        req_sections = list(DEFAULT_REQUIRED_SECTIONS)
    else:
        req_sections = [s.strip() for s in req_sections]

    max_bytes = raw.get("max_bytes", DEFAULT_MAX_BYTES)
    if not _is_pos_int(max_bytes):
        errors.append("`rule_hygiene.journal.max_bytes` must be a positive integer")
        max_bytes = DEFAULT_MAX_BYTES

    max_code_lines = raw.get("max_code_block_lines", DEFAULT_MAX_CODE_BLOCK_LINES)
    if not _is_nonneg_int(max_code_lines):
        errors.append("`rule_hygiene.journal.max_code_block_lines` must be a non-negative integer")
        max_code_lines = DEFAULT_MAX_CODE_BLOCK_LINES

    dedup_days = raw.get("dedup_window_days", DEFAULT_DEDUP_WINDOW_DAYS)
    if not _is_nonneg_int(dedup_days):
        errors.append("`rule_hygiene.journal.dedup_window_days` must be a non-negative integer")
        dedup_days = DEFAULT_DEDUP_WINDOW_DAYS

    max_sim = raw.get("max_similarity", DEFAULT_MAX_SIMILARITY)
    if isinstance(max_sim, bool) or not isinstance(max_sim, (int, float)) or not (0.0 < float(max_sim) <= 1.0):
        errors.append("`rule_hygiene.journal.max_similarity` must be a number in (0, 1]")
        max_sim = DEFAULT_MAX_SIMILARITY

    return {
        "configured": configured,
        "enabled": enabled,
        "dir": journal_dir.strip(),
        "enforce_since": enforce_since_date,
        "required_sections": req_sections,
        "max_bytes": int(max_bytes),
        "max_code_block_lines": int(max_code_lines),
        "dedup_window_days": int(dedup_days),
        "max_similarity": float(max_sim),
    }, errors


def _normalize_for_trigrams(text: str, strip_headings: set[str]) -> str:
    _, body, err = parse_frontmatter(text)
    raw = body if err is None else text
    kept: list[str] = []
    for line in raw.splitlines():
        s = line.strip()
        if not s or s in strip_headings:
            continue
        kept.append(s.lower())
    return re.sub(r"\s+", " ", " ".join(kept)).strip()


def trigram_jaccard(text_a: str, text_b: str, *, strip_headings: set[str] | None = None) -> float:
    headings = strip_headings or set(DEFAULT_REQUIRED_SECTIONS)
    na = _normalize_for_trigrams(text_a, headings)
    nb = _normalize_for_trigrams(text_b, headings)
    if len(na) < 3 or len(nb) < 3:
        return 0.0
    ga = {na[i : i + 3] for i in range(len(na) - 2)}
    gb = {nb[i : i + 3] for i in range(len(nb) - 2)}
    union = ga | gb
    return (len(ga & gb) / len(union)) if union else 0.0


def _normalized_tasks(meta: dict[str, Any]) -> set[str]:
    raw = meta.get("related_tasks")
    if isinstance(raw, list):
        return {str(x).strip().lower() for x in raw if x is not None and str(x).strip()}
    if isinstance(raw, str) and raw.strip():
        return {raw.strip().lower()}
    return set()


def _slug_prefix(slug: str) -> tuple[str, str] | None:
    tokens = [t for t in slug.strip().lower().split("-") if t]
    if len(tokens) < 2:
        return None
    return (tokens[0], tokens[1])


def _scan_body_structure(body: str, max_code_lines: int) -> tuple[set[str], list[tuple[int, int]]]:
    headings: set[str] = set()
    oversized_blocks: list[tuple[int, int]] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_start = 0
    fence_lines = 0

    for idx, line in enumerate(body.splitlines(), start=1):
        stripped = line.strip()
        if not in_fence:
            m = FENCE_OPEN_RE.match(line)
            if m:
                in_fence = True
                fence_char = m.group(1)[0]
                fence_len = len(m.group(1))
                fence_start = idx
                fence_lines = 0
                continue
            if stripped.startswith("#"):
                headings.add(stripped)
        else:
            if (
                stripped
                and set(stripped) == {fence_char}
                and len(stripped) >= fence_len
            ):
                if fence_lines > max_code_lines:
                    oversized_blocks.append((fence_start, fence_lines))
                in_fence = False
            else:
                fence_lines += 1

    if in_fence and fence_lines > max_code_lines:
        oversized_blocks.append((fence_start, fence_lines))

    return headings, oversized_blocks


def _load_siblings(repo: Path, journal_dir_rel: str) -> list[dict[str, Any]]:
    jdir = repo / journal_dir_rel
    if not jdir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(jdir.glob("*.md")):
        if path.name.startswith("_") or not path.is_file():
            continue
        m = JOURNAL_NAME_RE.match(path.name)
        if not m:
            continue
        fdate = parse_iso_date(m.group(1))
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        meta, _, _ = parse_frontmatter(text)
        meta = meta or {}
        rel = path.resolve().relative_to(repo.resolve()).as_posix()
        out.append(
            {
                "path": path.resolve(),
                "rel": rel,
                "date": parse_iso_date(meta.get("date")) or fdate,
                "slug": str(meta.get("slug") or m.group(2)).strip(),
                "meta": meta,
                "text": text,
            }
        )
    return out


def _validate_bitemporal_fields(rel_path: str, meta: dict[str, Any], add: Any) -> None:
    vf_date: dt.date | None = None
    vu_date: dt.date | None = None
    if "valid_from" in meta and meta["valid_from"] is not None:
        vf_date = parse_iso_date(meta["valid_from"])
        if vf_date is None:
            add("bitemporal_valid_from", f"{rel_path}: invalid ISO date for `valid_from`: {meta['valid_from']!r}")
    if "valid_until" in meta and meta["valid_until"] is not None:
        vu_date = parse_iso_date(meta["valid_until"])
        if vu_date is None:
            add("bitemporal_valid_until", f"{rel_path}: invalid ISO date for `valid_until`: {meta['valid_until']!r}")
    if vf_date is not None and vu_date is not None and vu_date < vf_date:
        add(
            "bitemporal_order",
            f"{rel_path}: `valid_until` ({vu_date.isoformat()}) precedes `valid_from` ({vf_date.isoformat()})",
        )
    if "superseded_by" in meta and meta["superseded_by"] is not None:
        sup = meta["superseded_by"]
        if not isinstance(sup, str) or not sup.strip():
            add("bitemporal_superseded_by", f"{rel_path}: `superseded_by` must be a non-empty string")


def _validate_journal_record(
    rel_path: str,
    target_path: Path,
    text: str,
    cfg: dict[str, Any],
    siblings: list[dict[str, Any]],
    *,
    respect_enforce_since: bool = False,
    existing_file: bool = False,
    seen_overlap_pairs: set[tuple[str, str]] | None = None,
) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []

    def add(rule: str, msg: str) -> None:
        findings.append({"file": rel_path, "rule": rule, "message": msg})

    m = JOURNAL_NAME_RE.match(target_path.name)
    file_date = parse_iso_date(m.group(1)) if m else None
    file_slug = m.group(2) if m else ""

    meta, body, fm_err = parse_frontmatter(text)
    meta_date = parse_iso_date(meta.get("date")) if isinstance(meta, dict) else None
    effective_date = file_date or meta_date

    enforce_since = cfg.get("enforce_since")
    skip_legacy_schema = existing_file and (
        not cfg.get("configured", False)
        or (
            respect_enforce_since
            and isinstance(enforce_since, dt.date)
            and effective_date is not None
            and effective_date < enforce_since
        )
    )
    if skip_legacy_schema:
        if isinstance(meta, dict):
            _validate_bitemporal_fields(rel_path, meta, add)
        return findings

    if (
        respect_enforce_since
        and isinstance(enforce_since, dt.date)
        and effective_date is not None
        and effective_date < enforce_since
    ):
        return []

    if not m or file_date is None or not file_slug.strip():
        add("filename", f"{rel_path}: journal filename must match YYYY-MM-DD-<slug>.md with a valid ISO date")

    size_bytes = len(text.encode("utf-8"))
    if size_bytes > cfg["max_bytes"]:
        add(
            "max_bytes",
            f"{rel_path}: size {size_bytes:,} bytes exceeds limit {cfg['max_bytes']:,} bytes",
        )

    if fm_err is not None or meta is None:
        add("frontmatter", f"{rel_path}: {fm_err or 'invalid frontmatter'}")
        meta = {}
    else:
        if "date" not in meta or meta_date is None:
            add("frontmatter_date", f"{rel_path}: missing or invalid ISO `date` in frontmatter")
        elif file_date is not None and meta_date != file_date:
            add(
                "frontmatter_date",
                f"{rel_path}: frontmatter `date` ({meta_date.isoformat()}) does not match filename prefix ({file_date.isoformat()})",
            )

        slug_val = meta.get("slug")
        if not isinstance(slug_val, str) or not slug_val.strip():
            add("frontmatter_slug", f"{rel_path}: missing or empty `slug` in frontmatter")

        topics_val = meta.get("topics")
        topics_ok = (
            isinstance(topics_val, list)
            and len(topics_val) > 0
            and all(isinstance(t, str) and t.strip() for t in topics_val)
        ) or (isinstance(topics_val, str) and bool(topics_val.strip()))
        if not topics_ok:
            add("frontmatter_topics", f"{rel_path}: missing or empty `topics` in frontmatter")

        if "related_tasks" not in meta or not isinstance(meta.get("related_tasks"), list):
            add("frontmatter_related_tasks", f"{rel_path}: `related_tasks` must be present as a list in frontmatter")

        if "distilled" not in meta or not isinstance(meta.get("distilled"), bool):
            add("frontmatter_distilled", f"{rel_path}: `distilled` must be a boolean (true/false) in frontmatter")

        _validate_bitemporal_fields(rel_path, meta, add)

    headings, oversized_blocks = _scan_body_structure(body, cfg["max_code_block_lines"])
    for req in cfg["required_sections"]:
        if req not in headings:
            add("required_sections", f"{rel_path}: missing required section heading `{req}`")
    for line_no, count in oversized_blocks:
        add(
            "code_block_limit",
            f"{rel_path}:{line_no}: fenced code block has {count} lines (limit {cfg['max_code_block_lines']}); summarize instead of pasting raw logs",
        )

    target_resolved = target_path.resolve()
    target_tasks = _normalized_tasks(meta)
    target_slug = str(meta.get("slug") or file_slug).strip()
    target_prefix = _slug_prefix(target_slug)
    strip_set = set(cfg["required_sections"]) | set(DEFAULT_REQUIRED_SECTIONS)

    if effective_date is not None and not existing_file:
        for sib in siblings:
            if sib["path"] == target_resolved:
                continue
            sib_date = sib["date"]
            if sib_date is None:
                continue
            if abs((effective_date - sib_date).days) > cfg["dedup_window_days"]:
                continue

            pair_key = tuple(sorted((rel_path, sib["rel"])))
            if seen_overlap_pairs is not None and pair_key in seen_overlap_pairs:
                continue

            reasons: list[str] = []
            if sib_date == effective_date:
                shared_tasks = sorted(target_tasks & _normalized_tasks(sib["meta"]))
                if shared_tasks:
                    reasons.append(f"same-day overlapping related_tasks ({', '.join(shared_tasks)})")
                sib_prefix = _slug_prefix(sib["slug"])
                if target_prefix is not None and sib_prefix == target_prefix:
                    reasons.append(f"same-day matching slug prefix ({'-'.join(target_prefix)})")

            sim = trigram_jaccard(text, sib["text"], strip_headings=strip_set)
            if sim >= cfg["max_similarity"]:
                reasons.append(f"trigram Jaccard similarity {sim:.2f} >= {cfg['max_similarity']:.2f}")

            if reasons:
                if seen_overlap_pairs is not None:
                    seen_overlap_pairs.add(pair_key)
                add(
                    "overlap",
                    f"{rel_path}: overlaps with {sib['rel']} ({'; '.join(reasons)}). {OVERLAP_GUIDANCE}",
                )

    return findings


def check_journal_content(
    repo: Path,
    target_path: Path,
    content: str,
    *,
    cfg: dict[str, Any] | None = None,
    respect_enforce_since: bool = False,
    existing_file: bool = False,
) -> tuple[bool, list[dict[str, str]]]:
    repo = repo.expanduser().resolve()
    resolved_cfg, cfg_errors = load_journal_config(repo, override_cfg=cfg)
    if cfg_errors:
        return False, [{"file": ".agent-verify.json", "rule": "config", "message": e} for e in cfg_errors]
    if not resolved_cfg.get("enabled", True):
        return True, []
    target_abs = target_path if target_path.is_absolute() else (repo / target_path)
    try:
        rel = target_abs.resolve().relative_to(repo).as_posix()
    except ValueError:
        rel = target_path.as_posix()
    siblings = _load_siblings(repo, resolved_cfg["dir"])
    findings = _validate_journal_record(
        rel,
        target_abs,
        content,
        resolved_cfg,
        siblings,
        respect_enforce_since=respect_enforce_since,
        existing_file=existing_file,
    )
    return len(findings) == 0, findings


def check_journal_hygiene(
    repo: Path,
    *,
    files: list[Path] | None = None,
    cfg: dict[str, Any] | None = None,
    respect_enforce_since: bool = False,
) -> tuple[bool, list[dict[str, str]], list[str]]:
    repo = repo.expanduser().resolve()
    resolved_cfg, cfg_errors = load_journal_config(repo, override_cfg=cfg)
    if cfg_errors:
        return False, [{"file": ".agent-verify.json", "rule": "config", "message": e} for e in cfg_errors], []
    if not resolved_cfg.get("enabled", True):
        return True, [], []

    siblings = _load_siblings(repo, resolved_cfg["dir"])
    targets: list[Path] = []
    if files:
        for raw_f in files:
            p = raw_f if raw_f.is_absolute() else (repo / raw_f)
            targets.append(p)
    else:
        jdir = repo / resolved_cfg["dir"]
        if jdir.is_dir():
            for p in sorted(jdir.glob("*.md")):
                if p.name.startswith("_") or not p.is_file():
                    continue
                if JOURNAL_NAME_RE.match(p.name):
                    targets.append(p)

    all_findings: list[dict[str, str]] = []
    checked_files: list[str] = []
    seen_pairs: set[tuple[str, str]] = set()
    apply_since = True if not files else respect_enforce_since

    for target in targets:
        try:
            rel = target.resolve().relative_to(repo).as_posix()
        except ValueError:
            rel = target.as_posix()
        if not target.is_file():
            all_findings.append({"file": rel, "rule": "missing", "message": f"{rel}: file not found"})
            continue
        try:
            text = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            all_findings.append({"file": rel, "rule": "encoding", "message": f"{rel}: unreadable UTF-8 ({exc})"})
            continue
        m = JOURNAL_NAME_RE.match(target.name)
        fdate = parse_iso_date(m.group(1)) if m else None
        meta, _, _ = parse_frontmatter(text)
        eff_date = fdate or (parse_iso_date(meta.get("date")) if isinstance(meta, dict) else None)
        enforce_since = resolved_cfg.get("enforce_since")
        if (
            apply_since
            and isinstance(enforce_since, dt.date)
            and eff_date is not None
            and eff_date < enforce_since
        ):
            continue
        checked_files.append(rel)
        all_findings.extend(
            _validate_journal_record(
                rel,
                target,
                text,
                resolved_cfg,
                siblings,
                respect_enforce_since=apply_since,
                seen_overlap_pairs=seen_pairs,
            )
        )

    return len(all_findings) == 0, all_findings, checked_files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--files", nargs="*", type=Path, default=None)
    parser.add_argument("--content-file", type=Path, default=None)
    parser.add_argument("--respect-enforce-since", action="store_true")
    parser.add_argument("--existing-file", action="store_true")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)

    if args.content_file is not None:
        if not args.files or len(args.files) != 1:
            print("ERROR: --content-file requires exactly one --files target", file=sys.stderr)
            return 2
        content = args.content_file.read_text(encoding="utf-8")
        ok, findings = check_journal_content(
            args.repo,
            args.files[0],
            content,
            respect_enforce_since=args.respect_enforce_since,
            existing_file=args.existing_file,
        )
        checked = [args.files[0].as_posix()]
    else:
        ok, findings, checked = check_journal_hygiene(
            args.repo,
            files=args.files,
            respect_enforce_since=args.respect_enforce_since,
        )

    if args.as_json:
        print(json.dumps({"ok": ok, "checked_files": checked, "findings": findings}, indent=2))
    elif ok:
        print(f"journal_hygiene: OK ({len(checked)} file(s) checked)")
    else:
        print(f"FAILED journal_hygiene with {len(findings)} finding(s):")
        for item in findings:
            print(f"  [journal_hygiene:{item['rule']}] {item['message']}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

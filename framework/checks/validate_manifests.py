#!/usr/bin/env python3
"""Validate Mets-style tool manifests (`tools/*/manifest.yaml`) and skill frontmatter
(`skills/*/SKILL.md`), and verify or regenerate the auto-generated `framework/_catalog.md`.

Uses Python stdlib only so CI runs hermetically without third-party YAML packages.

Usage:
  python3 framework/checks/validate_manifests.py --repo . --check-catalog
  python3 framework/checks/validate_manifests.py --repo . --write-catalog
"""

from __future__ import annotations

import argparse
from datetime import date
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

SEMVER_RE = re.compile(r"^\d+\.\d+(?:\.\d+)?$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ALLOWED_REVERSIBILITY = ("reversible", "semi-reversible", "irreversible")
KEY_LINE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):(?:\s*(.*))?$")
MAX_TOOL_DESCRIPTION_CHARS = 360
MAX_SKILL_DESCRIPTION_CHARS = 1024
YAML_LEADING_INDICATORS = ("{", "}", "]", "|", ">", "*", "&", "%", "`", "!", "?", "@", ",")

COMMON_STRING_FIELDS = ("name", "description", "version", "owner", "reversibility")
COMMON_LIST_FIELDS = ("inputs", "outputs", "used_by")
COMMON_STR_OR_LIST_FIELDS = ("trigger", "limitations")
LIFECYCLE_REQUIRED_FIELDS = ("purpose", "run_when", "retire_when")
LIFECYCLE_ALLOWED_FIELDS = ("purpose", "run_when", "retire_when", "expires_on")
LIFECYCLE_PLACEHOLDERS = {"tbd", "todo", "n/a", "na", "none", "-", "\u2014", "unknown"}


class ManifestParseError(ValueError):
    """Raised when a YAML manifest or frontmatter block is structurally invalid."""


def _is_quoted(raw: str) -> bool:
    s = raw.strip()
    if len(s) < 2 or s[0] not in ('"', "'"):
        return False
    quote = s[0]
    i = 1
    n = len(s)
    if quote == '"':
        while i < n:
            ch = s[i]
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                return i == n - 1
            i += 1
        return False
    while i < n:
        if s[i] == "'":
            if i + 1 < n and s[i + 1] == "'":
                i += 2
                continue
            return i == n - 1
        i += 1
    return False


def _unquote(raw: str) -> str:
    s = raw.strip()
    if _is_quoted(s):
        inner = s[1:-1]
        if s[0] == '"':
            inner = inner.replace('\\"', '"').replace("\\\\", "\\")
        elif s[0] == "'":
            inner = inner.replace("''", "'")
        return inner
    return s


def _parse_scalar_value(raw: str, line_no: int) -> str:
    s = raw.strip()
    if _is_quoted(s):
        return _unquote(s)
    if s and s[0] in ("'", '"'):
        raise ManifestParseError(f"line {line_no}: unterminated or malformed quoted scalar")
    if s and (s[0] in YAML_LEADING_INDICATORS or s == "-" or s.startswith("- ")):
        raise ManifestParseError(
            f"line {line_no}: unquoted scalar starts with YAML indicator '{s[0]}'; quote it or use '>-'"
        )
    if ": " in s or s.endswith(":"):
        raise ManifestParseError(
            f"line {line_no}: unquoted scalar contains ': ' or trailing ':'; quote it or use '>-'"
        )
    if " #" in s or s.startswith("#"):
        raise ManifestParseError(
            f"line {line_no}: unquoted scalar contains YAML comment marker '#'; quote it or remove comment"
        )
    return s


def _parse_inline_list(raw: str, line_no: int) -> list[str]:
    inner = raw.strip()[1:-1].strip()
    if not inner:
        return []
    items: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if quote == '"':
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(inner[i + 1])
                i += 2
                continue
            if ch == '"':
                quote = None
            i += 1
            continue
        if quote == "'":
            buf.append(ch)
            if ch == "'":
                if i + 1 < n and inner[i + 1] == "'":
                    buf.append(inner[i + 1])
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == ",":
            token_raw = "".join(buf).strip()
            if token_raw:
                items.append(_parse_scalar_value(token_raw, line_no))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    if quote is not None:
        raise ManifestParseError(f"line {line_no}: unterminated quote in inline list")
    tail_raw = "".join(buf).strip()
    if tail_raw:
        items.append(_parse_scalar_value(tail_raw, line_no))
    return items


def parse_simple_yaml(text: str) -> dict[str, Any]:
    """Parse flat key-value YAML with lists and block scalars, failing loud on broken indentation."""
    lines = text.splitlines()
    data: dict[str, Any] = {}
    i = 0
    n = len(lines)

    while i < n:
        raw = lines[i]
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        if raw[0].isspace():
            raise ManifestParseError(f"line {i + 1}: unexpected indentation '{raw}'")
        m = KEY_LINE_RE.match(raw)
        if not m:
            raise ManifestParseError(f"line {i + 1}: invalid YAML key syntax '{raw}'")
        key = m.group(1)
        val_raw = (m.group(2) or "").strip()
        if key in data:
            raise ManifestParseError(f"line {i + 1}: duplicate key '{key}'")

        if val_raw in ("|", ">", "|-", ">-"):
            i += 1
            block_lines: list[str] = []
            block_indent: int | None = None
            while i < n:
                nxt = lines[i]
                if not nxt.strip():
                    block_lines.append("")
                    i += 1
                    continue
                indent = len(nxt) - len(nxt.lstrip(" "))
                if indent == 0:
                    break
                if block_indent is None:
                    block_indent = indent
                if indent < block_indent:
                    raise ManifestParseError(f"line {i + 1}: inconsistent block scalar indentation")
                block_lines.append(nxt[block_indent:])
                i += 1
            if val_raw.startswith(">"):
                folded_parts: list[str] = []
                para: list[str] = []
                for bl in block_lines:
                    if bl == "":
                        if para:
                            folded_parts.append(" ".join(para))
                            para = []
                    else:
                        para.append(bl.strip())
                if para:
                    folded_parts.append(" ".join(para))
                joined = "\n\n".join(folded_parts).strip()
            else:
                joined = "\n".join(block_lines).strip()
            data[key] = joined
            continue

        if val_raw == "":
            i += 1
            block_kind: str | None = None
            child_indent: int | None = None
            items: list[str] = []
            mapping: dict[str, Any] = {}
            while i < n:
                nxt = lines[i]
                if not nxt.strip() or nxt.strip().startswith("#"):
                    i += 1
                    continue
                indent = len(nxt) - len(nxt.lstrip(" "))
                if indent == 0:
                    break
                if child_indent is None:
                    child_indent = indent
                if indent != child_indent:
                    kind_label = block_kind or "nested"
                    raise ManifestParseError(
                        f"line {i + 1}: inconsistent {kind_label} indentation under '{key}'"
                    )
                item_text = nxt.strip()
                if block_kind is None:
                    if item_text.startswith("- "):
                        block_kind = "list"
                    elif KEY_LINE_RE.match(item_text):
                        block_kind = "mapping"
                    else:
                        raise ManifestParseError(
                            f"line {i + 1}: expected '- <item>' or 'key: value' under '{key}', got '{item_text}'"
                        )
                if block_kind == "list":
                    if not item_text.startswith("- "):
                        raise ManifestParseError(
                            f"line {i + 1}: expected '- <item>' list entry under '{key}', got '{item_text}'"
                        )
                    items.append(_parse_scalar_value(item_text[2:], i + 1))
                else:
                    sub_m = KEY_LINE_RE.match(item_text)
                    if not sub_m:
                        raise ManifestParseError(
                            f"line {i + 1}: expected 'key: value' mapping entry under '{key}', got '{item_text}'"
                        )
                    sub_key = sub_m.group(1)
                    sub_raw = (sub_m.group(2) or "").strip()
                    if sub_key in mapping:
                        raise ManifestParseError(f"line {i + 1}: duplicate key '{key}.{sub_key}'")
                    if sub_raw == "":
                        mapping[sub_key] = None
                    else:
                        mapping[sub_key] = _parse_scalar_value(sub_raw, i + 1)
                i += 1
            data[key] = mapping if block_kind == "mapping" else items
            continue

        # Reject nested indented lines immediately following a scalar value (broken YAML shape).
        if val_raw.startswith("["):
            if not val_raw.endswith("]"):
                raise ManifestParseError(f"line {i + 1}: unterminated inline list under '{key}'")
            data[key] = _parse_inline_list(val_raw, i + 1)
        else:
            data[key] = _parse_scalar_value(val_raw, i + 1)
        i += 1
        while i < n and (not lines[i].strip() or lines[i].strip().startswith("#")):
            i += 1
        if i < n and lines[i][0].isspace():
            raise ManifestParseError(
                f"line {i + 1}: unexpected indented content after scalar value for '{key}'"
            )

    return data


def extract_frontmatter(markdown_text: str) -> dict[str, Any]:
    lines = markdown_text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ManifestParseError("SKILL.md must begin with a '---' YAML frontmatter fence on line 1")
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise ManifestParseError("SKILL.md frontmatter is missing a closing '---' fence")
    return parse_simple_yaml("\n".join(lines[1:end_idx]))


def tracked_files(repo: Path) -> tuple[bool, set[str], str | None]:
    if not (repo / ".git").exists():
        return False, set(), None
    try:
        res = subprocess.run(
            ["git", "-C", str(repo), "ls-files"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return True, set(), f"failed to invoke git ls-files: {exc}"
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip() or f"exit {res.returncode}"
        return True, set(), f"git ls-files failed: {detail}"
    return True, {line.strip() for line in res.stdout.splitlines() if line.strip()}, None


def _as_nonempty_list(val: Any) -> list[str] | None:
    if isinstance(val, list) and val and all(isinstance(x, str) and x.strip() for x in val):
        return [x.strip() for x in val]
    return None


def _as_str_or_list(val: Any) -> list[str] | None:
    if isinstance(val, str) and val.strip():
        return [val.strip()]
    return _as_nonempty_list(val)


def _safe_repo_rel_path(repo: Path, rel_str: str) -> Path | None:
    rel = Path(rel_str)
    if rel.is_absolute() or ".." in rel.parts:
        return None
    repo_root = repo.resolve()
    resolved = (repo_root / rel).resolve()
    try:
        resolved.relative_to(repo_root)
    except ValueError:
        return None
    return resolved


def _validate_lifecycle(
    rel_manifest: str,
    meta: dict[str, Any],
    today: date,
    local_errors: list[str],
) -> None:
    lc = meta.get("lifecycle")
    if not isinstance(lc, dict):
        local_errors.append(
            f"{rel_manifest}: tool manifest requires mapping 'lifecycle' "
            f"with {', '.join(LIFECYCLE_REQUIRED_FIELDS)}"
        )
        return
    for key in lc:
        if key not in LIFECYCLE_ALLOWED_FIELDS:
            local_errors.append(
                f"{rel_manifest}: unknown field 'lifecycle.{key}' "
                f"(allowed: {', '.join(LIFECYCLE_ALLOWED_FIELDS)})"
            )
    for field in LIFECYCLE_REQUIRED_FIELDS:
        val = lc.get(field)
        if not isinstance(val, str) or not val.strip():
            local_errors.append(f"{rel_manifest}: missing or empty string field 'lifecycle.{field}'")
        elif val.strip().lower() in LIFECYCLE_PLACEHOLDERS:
            local_errors.append(
                f"{rel_manifest}: 'lifecycle.{field}' cannot be placeholder {val.strip()!r}"
            )
    if "expires_on" in lc:
        raw_exp = lc["expires_on"]
        if not isinstance(raw_exp, str) or not ISO_DATE_RE.match(raw_exp.strip()):
            local_errors.append(
                f"{rel_manifest}: 'lifecycle.expires_on' must be an ISO YYYY-MM-DD date string"
            )
        else:
            exp_str = raw_exp.strip()
            try:
                exp_date = date.fromisoformat(exp_str)
            except ValueError:
                local_errors.append(
                    f"{rel_manifest}: 'lifecycle.expires_on' has invalid calendar date '{exp_str}'"
                )
            else:
                if exp_date < today:
                    local_errors.append(
                        f"{rel_manifest}: tool expired on {exp_str} (< {today.isoformat()}); "
                        "delete zombie code or explicitly renew expires_on"
                    )


def validate_entry(
    kind: str,
    rel_manifest: str,
    parent_dir_name: str,
    meta: dict[str, Any],
    repo: Path,
    enforce_tracked: bool,
    tracked: set[str],
    errors: list[str],
    *,
    today: date | None = None,
) -> dict[str, Any] | None:
    local_errors: list[str] = []

    for field in COMMON_STRING_FIELDS:
        val = meta.get(field)
        if not isinstance(val, str) or not val.strip():
            local_errors.append(f"{rel_manifest}: missing or empty string field '{field}'")

    name = str(meta.get("name") or "").strip()
    if name and name != parent_dir_name:
        local_errors.append(
            f"{rel_manifest}: name '{name}' must match directory name '{parent_dir_name}'"
        )

    desc = str(meta.get("description") or "").strip()
    desc_limit = MAX_SKILL_DESCRIPTION_CHARS if kind == "skill" else MAX_TOOL_DESCRIPTION_CHARS
    if len(desc) > desc_limit:
        local_errors.append(
            f"{rel_manifest}: description length {len(desc)} exceeds {desc_limit} chars"
        )

    version = str(meta.get("version") or "").strip()
    if version and not SEMVER_RE.match(version):
        local_errors.append(f"{rel_manifest}: version '{version}' must match X.Y or X.Y.Z")

    rev = str(meta.get("reversibility") or "").strip()
    if rev and rev not in ALLOWED_REVERSIBILITY:
        local_errors.append(
            f"{rel_manifest}: reversibility '{rev}' must be one of {', '.join(ALLOWED_REVERSIBILITY)}"
        )

    for field in COMMON_LIST_FIELDS:
        if _as_nonempty_list(meta.get(field)) is None:
            local_errors.append(f"{rel_manifest}: '{field}' must be a non-empty list of strings")

    for field in COMMON_STR_OR_LIST_FIELDS:
        if _as_str_or_list(meta.get(field)) is None:
            local_errors.append(f"{rel_manifest}: '{field}' must be a non-empty string or list")

    entrypoint = ""
    if kind == "tool":
        ep = meta.get("entrypoint")
        if not isinstance(ep, str) or not ep.strip():
            local_errors.append(f"{rel_manifest}: tool manifest requires non-empty 'entrypoint'")
        else:
            entrypoint = ep.strip()
            ep_path = _safe_repo_rel_path(repo, entrypoint)
            if ep_path is None:
                local_errors.append(
                    f"{rel_manifest}: entrypoint '{entrypoint}' must be a relative path inside the repository"
                )
            elif not ep_path.is_file():
                local_errors.append(f"{rel_manifest}: entrypoint '{entrypoint}' does not exist")
            elif enforce_tracked and entrypoint not in tracked:
                local_errors.append(f"{rel_manifest}: entrypoint '{entrypoint}' is not git-tracked")

        tests = _as_nonempty_list(meta.get("tests"))
        if tests is None:
            local_errors.append(f"{rel_manifest}: tool manifest requires non-empty 'tests' list")
        else:
            for t in tests:
                t_path = _safe_repo_rel_path(repo, t)
                if t_path is None:
                    local_errors.append(
                        f"{rel_manifest}: declared test '{t}' must be a relative path inside the repository"
                    )
                elif not t_path.is_file():
                    local_errors.append(f"{rel_manifest}: declared test '{t}' does not exist")
                elif enforce_tracked and t not in tracked:
                    local_errors.append(f"{rel_manifest}: declared test '{t}' is not git-tracked")

        _validate_lifecycle(rel_manifest, meta, today or date.today(), local_errors)
    else:
        entrypoint = rel_manifest

    if local_errors:
        errors.extend(local_errors)
        return None

    return {
        "kind": kind,
        "name": name,
        "version": version,
        "reversibility": rev,
        "trigger": "; ".join(_as_str_or_list(meta["trigger"]) or []),
        "used_by": ", ".join(_as_nonempty_list(meta["used_by"]) or []),
        "entrypoint": entrypoint,
        "description": desc,
    }


def _escape_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def render_catalog(tools: list[dict[str, Any]], skills: list[dict[str, Any]]) -> str:
    lines = [
        "# Factory Tool & Skill Catalog",
        "",
        "<!-- Generated by framework/checks/validate_manifests.py --write-catalog; do not hand-edit. -->",
        "> Scope: registered core tool manifests (`tools/*/manifest.yaml`) and all skills (`skills/*/SKILL.md`).",
        "",
        "## Tools (`tools/*/manifest.yaml`)",
        "",
        "| Name | Version | Reversibility | Entrypoint | Trigger | Used By |",
        "|---|---|---|---|---|---|",
    ]
    for item in sorted(tools, key=lambda x: x["name"]):
        lines.append(
            f"| `{_escape_cell(item['name'])}` | `{_escape_cell(item['version'])}` | "
            f"`{_escape_cell(item['reversibility'])}` | `{_escape_cell(item['entrypoint'])}` | "
            f"{_escape_cell(item['trigger'])} | {_escape_cell(item['used_by'])} |"
        )
    lines.extend(
        [
            "",
            "## Skills (`skills/*/SKILL.md`)",
            "",
            "| Name | Version | Reversibility | Doc | Trigger | Used By |",
            "|---|---|---|---|---|---|",
        ]
    )
    for item in sorted(skills, key=lambda x: x["name"]):
        lines.append(
            f"| `{_escape_cell(item['name'])}` | `{_escape_cell(item['version'])}` | "
            f"`{_escape_cell(item['reversibility'])}` | `{_escape_cell(item['entrypoint'])}` | "
            f"{_escape_cell(item['trigger'])} | {_escape_cell(item['used_by'])} |"
        )
    lines.append("")
    return "\n".join(lines)


def validate_repo(
    repo: Path,
    *,
    check_catalog: bool,
    write_catalog: bool,
    today: date | None = None,
) -> int:
    effective_today = today or date.today()
    is_git, tracked, git_err = tracked_files(repo)
    errors: list[str] = []
    if git_err is not None:
        errors.append(git_err)
    enforce_tracked = is_git and git_err is None
    tools_dir = repo / "tools"
    skills_dir = repo / "skills"

    tools_ok: list[dict[str, Any]] = []
    skills_ok: list[dict[str, Any]] = []

    if not tools_dir.is_dir():
        errors.append("tools/ directory is missing")
    else:
        tool_dirs = sorted(p for p in tools_dir.iterdir() if p.is_dir() and not p.name.startswith("."))
        if not tool_dirs:
            errors.append("tools/ contains zero tool directories")
        for td in tool_dirs:
            mf = td / "manifest.yaml"
            rel = mf.relative_to(repo).as_posix()
            if not mf.is_file():
                errors.append(f"{td.relative_to(repo).as_posix()}: missing manifest.yaml")
                continue
            try:
                meta = parse_simple_yaml(mf.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ManifestParseError) as exc:
                errors.append(f"{rel}: {exc}")
                continue
            entry = validate_entry(
                "tool", rel, td.name, meta, repo, enforce_tracked, tracked, errors,
                today=effective_today,
            )
            if entry is not None:
                tools_ok.append(entry)

    if not skills_dir.is_dir():
        errors.append("skills/ directory is missing")
    else:
        skill_dirs = sorted(p for p in skills_dir.iterdir() if p.is_dir() and not p.name.startswith("."))
        if not skill_dirs:
            errors.append("skills/ contains zero skill directories")
        for sd in skill_dirs:
            sk = sd / "SKILL.md"
            rel = sk.relative_to(repo).as_posix()
            if not sk.is_file():
                errors.append(f"{sd.relative_to(repo).as_posix()}: missing SKILL.md")
                continue
            try:
                meta = extract_frontmatter(sk.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ManifestParseError) as exc:
                errors.append(f"{rel}: {exc}")
                continue
            entry = validate_entry(
                "skill", rel, sd.name, meta, repo, enforce_tracked, tracked, errors
            )
            if entry is not None:
                skills_ok.append(entry)

    catalog_path = repo / "framework" / "_catalog.md"
    if not errors:
        expected_catalog = render_catalog(tools_ok, skills_ok)
        if write_catalog:
            catalog_path.parent.mkdir(parents=True, exist_ok=True)
            catalog_path.write_text(expected_catalog, encoding="utf-8")
            print(f"Wrote {catalog_path} ({len(tools_ok)} tools, {len(skills_ok)} skills)")
        elif check_catalog:
            if not catalog_path.is_file():
                errors.append(
                    "framework/_catalog.md is missing; run "
                    "`python3 framework/checks/validate_manifests.py --repo . --write-catalog`"
                )
            else:
                try:
                    actual = catalog_path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    errors.append(f"framework/_catalog.md: {exc}")
                else:
                    if actual != expected_catalog:
                        errors.append(
                            "framework/_catalog.md is out of sync with tools/ and skills/; run "
                            "`python3 framework/checks/validate_manifests.py --repo . --write-catalog`"
                        )

    if errors:
        print(f"FAILED manifest validation with {len(errors)} error(s):")
        for err in errors:
            print(f"  [manifest] {err}")
        return 1

    print(f"manifest validation: {len(tools_ok)} tools, {len(skills_ok)} skills — OK")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".", help="repository root (default: cwd)")
    parser.add_argument("--today", default="", help="override YYYY-MM-DD date for expiry checks")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-catalog", action="store_true", help="fail if framework/_catalog.md drifted")
    mode.add_argument("--write-catalog", action="store_true", help="regenerate framework/_catalog.md")
    args = parser.parse_args()
    today_val: date | None = None
    if args.today:
        if not ISO_DATE_RE.match(args.today.strip()):
            print(f"FAILED manifest validation: invalid --today '{args.today}' (expected YYYY-MM-DD)")
            return 1
        try:
            today_val = date.fromisoformat(args.today.strip())
        except ValueError:
            print(f"FAILED manifest validation: invalid calendar date --today '{args.today}'")
            return 1
    return validate_repo(
        Path(args.repo).resolve(),
        check_catalog=args.check_catalog,
        write_catalog=args.write_catalog,
        today=today_val,
    )


if __name__ == "__main__":
    sys.exit(main())

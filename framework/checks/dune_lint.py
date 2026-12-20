#!/usr/bin/env python3
"""Dune Architecture deterministic static linter.

Rules:
  DUNE001  Uncaught floating `void fn()` promise in TypeScript/JavaScript
  DUNE002  Silent hardcoded URL fallback on environment variable outside tests
  DUNE003  NestJS `@Injectable` optional constructor param missing `@Optional()`/`@Inject()`
  DUNE004  Non-English (CJK) text in source code (configurable allowlist)
  DUNE005  Hardcoded API credential / secret token literal in tracked source
  DUNE006  Excessive code comment or docstring bloat (block/docstring lines or ratio)
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    "coverage",
    ".turbo",
    ".next",
    "Library",
    "Temp",
    "Obj",
    "Logs",
}

CODE_EXTS = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".cs",
    ".sql",
    ".go",
    ".sh",
}
TS_JS_EXTS = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}

VOID_CALL_RE = re.compile(r"^\s*void\s+[A-Za-z_$][\w$.]*\s*\(")
JS_ENV_URL_RE = re.compile(
    r"""process\.env\.[A-Z0-9_]+\s*(?:\|\||\?\?)\s*['"`]https?://"""
)
PY_ENV_URL_RE = re.compile(
    r"""os\.(?:getenv|environ\.get)\(\s*['"][A-Z0-9_]+['"]\s*(?:,\s*['"]https?://|\)\s+or\s+['"]https?://)"""
)
INJECTABLE_RE = re.compile(r"@Injectable\s*\(")
CONSTRUCTOR_HEAD_RE = re.compile(r"\bconstructor\s*\(")
OPTIONAL_CTOR_PARAM_RE = re.compile(
    r"(?:private|public|protected|readonly|\s|^)+([A-Za-z_$][\w$]*)\s*\?\s*:\s*([A-Z][\w$]*)"
)
CJK_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
SECRET_RES = [
    re.compile(r"\bAIzaSy[0-9A-Za-z_-]{33}\b"),
    re.compile(r"\bghp_[0-9A-Za-z]{36}\b"),
    re.compile(r"\bsk-(?:proj-)?[0-9A-Za-z_-]{32,}\b"),
    re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{20,}\b"),
]
DEFAULT_COMMENT_LIMITS = {
    "max_comment_block_lines": 6,
    "max_module_docstring_lines": 10,
    "max_func_docstring_lines": 5,
    "max_comment_ratio": 0.20,
    "min_lines_for_ratio": 40,
}
HASH_COMMENT_EXTS = {".py", ".sh"}
SLASH_COMMENT_EXTS = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".cs", ".go"}


@dataclass(frozen=True)
class Finding:
    code: str
    rel_path: str
    line: int
    message: str
    remediation: str

    def format(self) -> str:
        return (
            f"{self.rel_path}:{self.line}: [{self.code}] {self.message}\n"
            f"  Remediation: {self.remediation}"
        )


def _is_test_path(rel_path: str) -> bool:
    low = rel_path.lower()
    parts = low.split("/")
    if any(p in ("test", "tests", "__tests__", "fixtures", "evals") for p in parts):
        return True
    name = parts[-1]
    return (
        ".spec." in name
        or ".test." in name
        or name.startswith("test_")
        or name.endswith("_test.py")
        or name.endswith(".test.py")
        or name.endswith(".test.sh")
    )


def _glob_to_regex(pat: str) -> re.Pattern[str]:
    out = ["^"]
    i = 0
    n = len(pat)
    while i < n:
        if pat[i : i + 3] == "**/":
            out.append("(?:.+/)?")
            i += 3
        elif pat[i : i + 3] == "/**":
            out.append("(?:/.*)?")
            i += 3
        elif pat[i : i + 2] == "**":
            out.append(".*")
            i += 2
        elif pat[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pat[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pat[i]))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def _matches_any(rel_path: str, globs: Iterable[str]) -> bool:
    for pat in globs:
        if fnmatch.fnmatch(rel_path, pat) or _glob_to_regex(pat).match(rel_path):
            return True
    return False


def _load_lint_config(repo_root: Path) -> dict:
    cfg_path = repo_root / ".agent-verify.json"
    if not cfg_path.is_file():
        return {}
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        return data.get("dune_lint") or {}
    except (OSError, json.JSONDecodeError):
        return {}


def _detect_effective_ext(file_path: Path, first_line: str) -> str:
    ext = file_path.suffix.lower()
    if ext:
        return ext
    if first_line.startswith("#!"):
        low = first_line.lower()
        if "python" in low:
            return ".py"
        if any(sh in low for sh in ("bash", "/sh", " env sh", "zsh")):
            return ".sh"
        if "node" in low or "ts-node" in low:
            return ".js"
    return ""


def _extract_balanced_constructors(content: str) -> list[tuple[int, str]]:
    """Extract `(line_number, params_blob)` for every `constructor(...)` with balanced parens."""
    results: list[tuple[int, str]] = []
    n = len(content)
    for m in CONSTRUCTOR_HEAD_RE.finditer(content):
        open_idx = m.end() - 1
        line_no = content.count("\n", 0, m.start()) + 1
        depth = 1
        i = open_idx + 1
        quote: str | None = None
        while i < n and depth > 0:
            ch = content[i]
            if quote is not None:
                if ch == "\\":
                    i += 2
                    continue
                if ch == quote:
                    quote = None
                i += 1
                continue
            if ch in ("'", '"', "`"):
                quote = ch
                i += 1
                continue
            if ch == "/" and i + 1 < n and content[i + 1] == "/":
                nl = content.find("\n", i + 2)
                i = n if nl == -1 else nl + 1
                continue
            if ch == "/" and i + 1 < n and content[i + 1] == "*":
                end_c = content.find("*/", i + 2)
                i = n if end_c == -1 else end_c + 2
                continue
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    results.append((line_no, content[open_idx + 1 : i]))
                    break
            i += 1
    return results


def _split_top_level_commas(blob: str) -> list[str]:
    """Split a parameter list by `,` only when nested `()[]{}<>` and quotes are at depth 0."""
    parts: list[str] = []
    cur: list[str] = []
    paren = bracket = brace = angle = 0
    quote: str | None = None
    i = 0
    n = len(blob)
    while i < n:
        ch = blob[i]
        if quote is not None:
            cur.append(ch)
            if ch == "\\" and i + 1 < n:
                cur.append(blob[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            cur.append(ch)
            i += 1
            continue
        if ch == "(":
            paren += 1
        elif ch == ")" and paren > 0:
            paren -= 1
        elif ch == "[":
            bracket += 1
        elif ch == "]" and bracket > 0:
            bracket -= 1
        elif ch == "{":
            brace += 1
        elif ch == "}" and brace > 0:
            brace -= 1
        elif ch == "<":
            angle += 1
        elif ch == ">" and angle > 0:
            angle -= 1
        elif ch == "," and paren == 0 and bracket == 0 and brace == 0 and angle == 0:
            parts.append("".join(cur))
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    if cur:
        parts.append("".join(cur))
    return parts


GIT_LOCAL_ENV_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
)


def _clean_git_env() -> dict[str, str]:
    env = os.environ.copy()
    for var in GIT_LOCAL_ENV_VARS:
        env.pop(var, None)
    return env


def _iter_repo_files(repo_root: Path, changed_only: bool = False, tracked_only: bool = False) -> list[Path]:
    """Files to lint; `tracked_only` skips untracked scratch files for push gates."""
    git_env = _clean_git_env()
    if changed_only and (repo_root / ".git").exists():
        try:
            diff_proc = subprocess.run(
                ["git", "diff", "--name-only", "--diff-filter=ACMR", "HEAD"],
                cwd=repo_root,
                env=git_env,
                capture_output=True,
                text=True,
                check=False,
            )
            untracked_proc = subprocess.run(
                ["git", "ls-files", "--others", "--exclude-standard"],
                cwd=repo_root,
                env=git_env,
                capture_output=True,
                text=True,
                check=False,
            )
            rels = {
                p.strip()
                for p in (diff_proc.stdout.splitlines() + untracked_proc.stdout.splitlines())
                if p.strip()
            }
            return sorted(
                repo_root / rel for rel in rels if (repo_root / rel).is_file()
            )
        except OSError:
            pass

    if (repo_root / ".git").exists():
        try:
            proc = subprocess.run(
                ["git", "ls-files", "--cached"] + ([] if tracked_only else ["--others", "--exclude-standard"]),
                cwd=repo_root,
                env=git_env,
                capture_output=True,
                text=True,
                check=True,
            )
            rels = {p.strip() for p in proc.stdout.splitlines() if p.strip()}
            return sorted(
                repo_root / rel for rel in rels if (repo_root / rel).is_file()
            )
        except (OSError, subprocess.CalledProcessError):
            pass

    results: list[Path] = []
    for cur_root, dirs, files in os.walk(repo_root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        base = Path(cur_root)
        for fname in files:
            results.append(base / fname)
    return sorted(results)


def _check_comment_bloat(
    rel_path: str,
    ext: str,
    content: str,
    lines: list[str],
    cfg: dict,
) -> list[Finding]:
    raw_lim = cfg.get("comment_limits") if isinstance(cfg.get("comment_limits"), dict) else {}
    max_block = int(raw_lim.get("max_comment_block_lines", DEFAULT_COMMENT_LIMITS["max_comment_block_lines"]))
    max_mod_doc = int(raw_lim.get("max_module_docstring_lines", DEFAULT_COMMENT_LIMITS["max_module_docstring_lines"]))
    max_fn_doc = int(raw_lim.get("max_func_docstring_lines", DEFAULT_COMMENT_LIMITS["max_func_docstring_lines"]))
    max_ratio = float(raw_lim.get("max_comment_ratio", DEFAULT_COMMENT_LIMITS["max_comment_ratio"]))
    min_lines_ratio = int(raw_lim.get("min_lines_for_ratio", DEFAULT_COMMENT_LIMITS["min_lines_for_ratio"]))
    remediation = (
        "Delete narrative/history comments and verbose docstrings; keep only short "
        "invariants an LLM cannot infer from code."
    )
    out: list[Finding] = []
    comment_line_count = 0

    if ext == ".py":
        comment_lines: set[int] = set()
        try:
            for tok in tokenize.generate_tokens(io.StringIO(content).readline):
                if tok.type == tokenize.COMMENT:
                    ln_no = tok.start[0]
                    s = lines[ln_no - 1].lstrip() if 0 < ln_no <= len(lines) else ""
                    if s.startswith("#") and not (ln_no == 1 and s.startswith("#!")):
                        comment_lines.add(ln_no)
        except (tokenize.TokenError, IndentationError, SyntaxError):
            for idx, ln in enumerate(lines, start=1):
                s = ln.lstrip()
                if s.startswith("#") and not (idx == 1 and s.startswith("#!")):
                    comment_lines.add(idx)
        comment_line_count = len(comment_lines)
        run_len = 0
        run_start = 1
        for idx in range(1, len(lines) + 1):
            if idx in comment_lines:
                if run_len == 0:
                    run_start = idx
                run_len += 1
            else:
                if run_len > max_block:
                    out.append(
                        Finding(
                            code="DUNE006",
                            rel_path=rel_path,
                            line=run_start,
                            message=f"Contiguous comment block has {run_len} lines (limit {max_block}).",
                            remediation=remediation,
                        )
                    )
                run_len = 0
        if run_len > max_block:
            out.append(
                Finding(
                    code="DUNE006",
                    rel_path=rel_path,
                    line=run_start,
                    message=f"Contiguous comment block has {run_len} lines (limit {max_block}).",
                    remediation=remediation,
                )
            )
    elif ext in HASH_COMMENT_EXTS:
        run_len = 0
        run_start = 1
        for idx, ln in enumerate(lines, start=1):
            s = ln.lstrip()
            if s.startswith("#") and not (idx == 1 and s.startswith("#!")):
                if run_len == 0:
                    run_start = idx
                run_len += 1
                comment_line_count += 1
            else:
                if run_len > max_block:
                    out.append(
                        Finding(
                            code="DUNE006",
                            rel_path=rel_path,
                            line=run_start,
                            message=f"Contiguous comment block has {run_len} lines (limit {max_block}).",
                            remediation=remediation,
                        )
                    )
                run_len = 0
        if run_len > max_block:
            out.append(
                Finding(
                    code="DUNE006",
                    rel_path=rel_path,
                    line=run_start,
                    message=f"Contiguous comment block has {run_len} lines (limit {max_block}).",
                    remediation=remediation,
                )
            )
    elif ext in SLASH_COMMENT_EXTS:
        run_len = 0
        run_start = 1
        in_block = False
        block_len = 0
        block_start = 1
        for idx, ln in enumerate(lines, start=1):
            s = ln.lstrip()
            if in_block:
                comment_line_count += 1
                block_len += 1
                if "*/" in s:
                    if block_len > max_block:
                        out.append(
                            Finding(
                                code="DUNE006",
                                rel_path=rel_path,
                                line=block_start,
                                message=f"Block comment has {block_len} lines (limit {max_block}).",
                                remediation=remediation,
                            )
                        )
                    in_block = False
                    block_len = 0
                continue
            if s.startswith("/*"):
                if run_len > max_block:
                    out.append(
                        Finding(
                            code="DUNE006",
                            rel_path=rel_path,
                            line=run_start,
                            message=f"Contiguous comment block has {run_len} lines (limit {max_block}).",
                            remediation=remediation,
                        )
                    )
                run_len = 0
                comment_line_count += 1
                if "*/" not in s[2:]:
                    in_block = True
                    block_start = idx
                    block_len = 1
                continue
            if s.startswith("//"):
                if run_len == 0:
                    run_start = idx
                run_len += 1
                comment_line_count += 1
            else:
                if run_len > max_block:
                    out.append(
                        Finding(
                            code="DUNE006",
                            rel_path=rel_path,
                            line=run_start,
                            message=f"Contiguous comment block has {run_len} lines (limit {max_block}).",
                            remediation=remediation,
                        )
                    )
                run_len = 0
        if run_len > max_block:
            out.append(
                Finding(
                    code="DUNE006",
                    rel_path=rel_path,
                    line=run_start,
                    message=f"Contiguous comment block has {run_len} lines (limit {max_block}).",
                    remediation=remediation,
                )
            )

    doc_line_count = 0
    if ext == ".py":
        try:
            tree = ast.parse(content)
        except SyntaxError as exc:
            out.append(
                Finding(
                    code="DUNE006",
                    rel_path=rel_path,
                    line=exc.lineno or 1,
                    message=f"Python syntax error prevents AST inspection: {exc.msg}.",
                    remediation="Fix the syntax error before committing.",
                )
            )
            tree = None
        if tree is not None:
            for node in ast.walk(tree):
                if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if not node.body:
                    continue
                first = node.body[0]
                if not (
                    isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)
                ):
                    continue
                end_ln = getattr(first, "end_lineno", None) or first.lineno
                ds_lines = max(1, end_ln - first.lineno + 1)
                doc_line_count += ds_lines
                limit = max_mod_doc if isinstance(node, ast.Module) else max_fn_doc
                if ds_lines > limit:
                    kind = "Module" if isinstance(node, ast.Module) else "Function/class"
                    out.append(
                        Finding(
                            code="DUNE006",
                            rel_path=rel_path,
                            line=getattr(first, "lineno", 1),
                            message=f"{kind} docstring has {ds_lines} lines (limit {limit}).",
                            remediation=remediation,
                        )
                    )

    total_lines = len(lines)
    if total_lines >= min_lines_ratio and (ext in HASH_COMMENT_EXTS or ext in SLASH_COMMENT_EXTS):
        ratio = (comment_line_count + doc_line_count) / total_lines
        if ratio > max_ratio:
            out.append(
                Finding(
                    code="DUNE006",
                    rel_path=rel_path,
                    line=1,
                    message=(
                        f"Comment/docstring ratio is {ratio * 100:.1f}% "
                        f"({comment_line_count + doc_line_count}/{total_lines} lines, limit {max_ratio * 100:.0f}%)."
                    ),
                    remediation=remediation,
                )
            )
    return out


def _changed_rel_paths_for_d6(repo_root: Path, cfg: dict, tracked_only: bool) -> set[str] | None:
    """Return relative paths subject to DUNE006 under `changed` scope, or None to check all files."""
    scope = str(cfg.get("comment_bloat_scope") or "changed").strip().lower()
    if scope != "changed" or not (repo_root / ".git").exists():
        return None
    git_env = _clean_git_env()
    base_ref = None
    candidates: list[str] = []
    gh_base = (os.environ.get("GITHUB_BASE_REF") or "").strip()
    if gh_base:
        candidates.append(f"origin/{gh_base}")
    candidates.extend(("origin/main", "origin/master"))
    for cand in candidates:
        res = subprocess.run(
            ["git", "rev-parse", "-q", "--verify", f"{cand}^{{commit}}"],
            cwd=repo_root,
            env=git_env,
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0:
            base_ref = cand
            break
    if base_ref is None:
        return None
    rels: set[str] = set()
    cmds = [
        ["git", "diff", "--name-only", "--diff-filter=ACMR", f"{base_ref}...HEAD"],
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"],
    ]
    if not tracked_only:
        cmds.append(["git", "diff", "--name-only", "--diff-filter=ACMR", "HEAD"])
        cmds.append(["git", "ls-files", "--others", "--exclude-standard"])
    for cmd in cmds:
        proc = subprocess.run(
            cmd,
            cwd=repo_root,
            env=git_env,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            for ln in proc.stdout.splitlines():
                if ln.strip():
                    rels.add(ln.strip())
    return rels


def lint_file(
    repo_root: Path,
    file_path: Path,
    cfg: dict,
    *,
    d6_allowed_rels: set[str] | None = None,
) -> list[Finding]:
    rel_path = file_path.relative_to(repo_root).as_posix()
    ignore_globs = cfg.get("ignore_globs") or []
    disabled_rules = set(cfg.get("disable_rules") or [])
    cjk_allow_globs = cfg.get("cjk_allow_globs") or []

    if _matches_any(rel_path, ignore_globs):
        return []

    is_test = _is_test_path(rel_path)

    try:
        content = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []

    lines = content.splitlines()
    first_line = lines[0] if lines else ""
    ext = _detect_effective_ext(file_path, first_line)

    findings: list[Finding] = []

    # DUNE005: secret literal scan across non-test text/code/markdown files
    if (
        "DUNE005" not in disabled_rules
        and not is_test
        and ext in (CODE_EXTS | {".json", ".yaml", ".yml", ".toml", ".md"})
    ):
        for idx, line in enumerate(lines, start=1):
            if any(rx.search(line) for rx in SECRET_RES):
                findings.append(
                    Finding(
                        code="DUNE005",
                        rel_path=rel_path,
                        line=idx,
                        message="Hardcoded credential or API key literal detected in source.",
                        remediation="Move the secret to an environment variable or Secret Manager, rotate the key if real, and ensure `.env` is gitignored.",
                    )
                )

    if ext not in CODE_EXTS:
        return findings

    # DUNE001: uncaught floating `void fn()` in TS/JS
    if "DUNE001" not in disabled_rules and ext in TS_JS_EXTS and not is_test:
        for idx, line in enumerate(lines, start=1):
            if VOID_CALL_RE.search(line):
                window = " ".join(lines[idx - 1 : min(idx + 2, len(lines))])
                if ".catch(" not in window:
                    findings.append(
                        Finding(
                            code="DUNE001",
                            rel_path=rel_path,
                            line=idx,
                            message="Unhandled floating promise via `void fn()`.",
                            remediation="Attach `.catch((err) => logger.error({ err }, 'background task failed'))` or `await` the promise so rejections are never silently dropped.",
                        )
                    )

    # DUNE002: silent URL fallback on missing environment variable
    if "DUNE002" not in disabled_rules and not is_test:
        if ext in TS_JS_EXTS:
            for idx, line in enumerate(lines, start=1):
                if JS_ENV_URL_RE.search(line):
                    findings.append(
                        Finding(
                            code="DUNE002",
                            rel_path=rel_path,
                            line=idx,
                            message="Silent hardcoded URL fallback on `process.env` variable.",
                            remediation="Validate required URL environment variables at startup and throw immediately when unset instead of falling back to localhost/staging URLs.",
                        )
                    )
        elif ext == ".py":
            for idx, line in enumerate(lines, start=1):
                if PY_ENV_URL_RE.search(line):
                    findings.append(
                        Finding(
                            code="DUNE002",
                            rel_path=rel_path,
                            line=idx,
                            message="Silent hardcoded URL fallback on `os.getenv` / `os.environ.get`.",
                            remediation="Require explicit URL configuration at startup (`os.environ['VAR']` or validated Settings) instead of defaulting to a fallback URL.",
                        )
                    )

    # DUNE003: NestJS @Injectable optional constructor parameter without @Optional() @Inject()
    if (
        "DUNE003" not in disabled_rules
        and ext == ".ts"
        and not is_test
        and INJECTABLE_RE.search(content)
    ):
        for ctor_line, params_blob in _extract_balanced_constructors(content):
            for raw_param in _split_top_level_commas(params_blob):
                param = raw_param.strip()
                if not param:
                    continue
                if OPTIONAL_CTOR_PARAM_RE.search(param) and (
                    "@Inject(" not in param or "@Optional(" not in param
                ):
                    findings.append(
                        Finding(
                            code="DUNE003",
                            rel_path=rel_path,
                            line=ctor_line,
                            message="NestJS `@Injectable` constructor has TypeScript `?` parameter without `@Optional() @Inject(TOKEN)`.",
                            remediation="Decorate optional NestJS dependencies with `@Optional() @Inject(TOKEN)` (TypeScript `?` does not make Nest DI optional, and interfaces erase to `Object` at runtime).",
                        )
                    )

    # DUNE004: CJK characters in code files (unless explicitly allowlisted)
    if "DUNE004" not in disabled_rules and not _matches_any(rel_path, cjk_allow_globs):
        for idx, line in enumerate(lines, start=1):
            if CJK_RE.search(line):
                findings.append(
                    Finding(
                        code="DUNE004",
                        rel_path=rel_path,
                        line=idx,
                        message="Non-English (CJK) text found in code file.",
                        remediation="Write all code, comments, and identifiers in English. If this file legitimately holds localized user-facing prompts/copy, add its glob to `dune_lint.cjk_allow_globs` in `.agent-verify.json`.",
                    )
                )
                break  # One finding per file keeps output concise

    # DUNE006: excessive comment or docstring bloat
    if "DUNE006" not in disabled_rules and (d6_allowed_rels is None or rel_path in d6_allowed_rels):
        findings.extend(_check_comment_bloat(rel_path, ext, content, lines, cfg))

    return findings


def lint_repo(repo_root: Path, changed_only: bool = False, tracked_only: bool = False) -> list[Finding]:
    repo_root = repo_root.expanduser().resolve()
    cfg = _load_lint_config(repo_root)
    d6_allowed_rels = _changed_rel_paths_for_d6(repo_root, cfg, tracked_only=tracked_only)
    findings: list[Finding] = []
    for fpath in _iter_repo_files(repo_root, changed_only=changed_only, tracked_only=tracked_only):
        findings.extend(lint_file(repo_root, fpath, cfg, d6_allowed_rels=d6_allowed_rels))
    return findings


def check_syntax_repo(
    repo_root: Path,
    *,
    tracked_only: bool = True,
    env: dict[str, str] | None = None,
) -> tuple[bool, dict[str, int], list[str]]:
    """Verify syntax of every tracked Python, shell, JS, and extensionless shebang script."""
    repo_root = repo_root.expanduser().resolve()
    cfg = _load_lint_config(repo_root)
    ignore_globs = cfg.get("ignore_globs") or []
    run_env = _clean_git_env() if env is None else dict(env)
    path_val = run_env.get("PATH", "")
    counts = {"py": 0, "sh": 0, "js": 0}
    errors: list[str] = []

    for fpath in _iter_repo_files(repo_root, tracked_only=tracked_only):
        rel_path = fpath.relative_to(repo_root).as_posix()
        if _matches_any(rel_path, ignore_globs):
            continue
        try:
            content = fpath.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            if fpath.suffix.lower() in {".py", ".sh", ".js"} or (fpath.suffix == "" and os.access(fpath, os.X_OK)):
                errors.append(f"{rel_path}: unreadable UTF-8 code file ({exc})")
            continue
        first_line = content.splitlines()[0] if content else ""
        ext = _detect_effective_ext(fpath, first_line)
        if ext == ".py":
            counts["py"] += 1
            try:
                compile(content, rel_path, "exec")
            except SyntaxError as exc:
                errors.append(f"{rel_path}:{exc.lineno or 1}: python syntax error: {exc.msg}")
        elif ext == ".sh":
            counts["sh"] += 1
            bash_bin = shutil.which("bash", path=path_val)
            if not bash_bin:
                errors.append(f"{rel_path}: bash not found on PATH for shell syntax check")
                continue
            proc = subprocess.run(
                [bash_bin, "-n", str(fpath)],
                capture_output=True,
                text=True,
                env=run_env,
                check=False,
            )
            if proc.returncode != 0:
                errors.append(f"{rel_path}: shell syntax error: {(proc.stderr or proc.stdout).strip()[:240]}")
        elif ext == ".js":
            node_bin = shutil.which("node", path=path_val)
            if not node_bin:
                errors.append(f"{rel_path}: node not found on PATH for JS syntax check")
                continue
            counts["js"] += 1
            proc = subprocess.run(
                [node_bin, "--check", str(fpath)],
                capture_output=True,
                text=True,
                env=run_env,
                check=False,
            )
            if proc.returncode != 0:
                errors.append(f"{rel_path}: js syntax error: {(proc.stderr or proc.stdout).strip()[:240]}")

    if sum(counts.values()) == 0 and not errors:
        errors.append("syntax check matched 0 code files (misconfigured repo or glob)")
    return len(errors) == 0, counts, errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo",
        type=Path,
        default=Path.cwd(),
        help="repository root directory to lint (default: cwd)",
    )
    parser.add_argument(
        "--changed-only",
        action="store_true",
        help="only lint files modified or untracked relative to HEAD",
    )
    parser.add_argument(
        "--check-syntax",
        action="store_true",
        help="verify Python/shell/JS syntax across all tracked code and shebang scripts",
    )
    parser.add_argument("--json", action="store_true", help="emit JSON output")
    args = parser.parse_args(argv)

    if args.check_syntax:
        ok, counts, errors = check_syntax_repo(args.repo, tracked_only=True)
        if not ok:
            for err in errors:
                print(f"  [syntax] {err}")
            print(f"\ndune_lint --check-syntax: {len(errors)} error(s) found.")
            return 1
        print(f"syntax OK: {counts['py']} py, {counts['sh']} sh, {counts['js']} js")
        return 0

    findings = lint_repo(args.repo, changed_only=args.changed_only)
    if args.json:
        print(
            json.dumps(
                [
                    {
                        "code": f.code,
                        "file": f.rel_path,
                        "line": f.line,
                        "message": f.message,
                        "remediation": f.remediation,
                    }
                    for f in findings
                ],
                indent=2,
            )
        )
    elif findings:
        for f in findings:
            print(f.format())
        print(f"\ndune_lint: {len(findings)} violation(s) found.")
    else:
        print("dune_lint: 0 violations.")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())

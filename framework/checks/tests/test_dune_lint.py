#!/usr/bin/env python3
"""Unit tests for framework/checks/dune_lint.py deterministic codebase checks."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
import tempfile

CHECKS_DIR = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("dune_lint", CHECKS_DIR / "dune_lint.py")
assert spec is not None and spec.loader is not None
dl = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = dl
spec.loader.exec_module(dl)


def run_case(files: dict[str, str], verify_cfg: dict | None = None) -> list[dl.Finding]:
    root = pathlib.Path(tempfile.mkdtemp())
    if verify_cfg is not None:
        (root / ".agent-verify.json").write_text(json.dumps(verify_cfg), encoding="utf-8")
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return dl.lint_repo(root)


def main() -> int:
    failures = 0

    # 1. DUNE001: floating void promise vs caught void promise
    findings = run_case(
        {
            "src/bad.ts": "export function f() {\n  void sendWebhook(payload);\n}\n",
            "src/good.ts": "export function g() {\n  void sendWebhook(payload).catch((err) => console.error(err));\n}\n",
        }
    )
    codes = [(f.code, f.rel_path) for f in findings]
    if codes != [("DUNE001", "src/bad.ts")]:
        print(f"FAIL DUNE001: got {codes}")
        failures += 1
    else:
        print("PASS DUNE001 floating void promise")

    # 2. DUNE002: silent URL fallback on env var (default arg + `or` fallback; allowed in tests)
    findings = run_case(
        {
            "src/config.ts": 'const url = process.env.API_URL || "http://localhost:3000";\n',
            "src/client.py": 'endpoint = os.getenv("SVC_URL", "https://staging.example.com")\n',
            "src/client_or.py": 'endpoint = os.getenv("SVC_URL") or "https://staging.example.com"\n',
            "tests/config.test.ts": 'const url = process.env.API_URL || "http://localhost:3000";\n',
        }
    )
    codes = sorted((f.code, f.rel_path) for f in findings)
    if codes != [
        ("DUNE002", "src/client.py"),
        ("DUNE002", "src/client_or.py"),
        ("DUNE002", "src/config.ts"),
    ]:
        print(f"FAIL DUNE002: got {codes}")
        failures += 1
    else:
        print("PASS DUNE002 env URL fallback (arg + `or` expression)")

    # 3. DUNE003: NestJS @Injectable optional constructor param including balanced decorator parens
    findings = run_case(
        {
            "src/bare_opt.service.ts": (
                "import { Injectable } from '@nestjs/common';\n"
                "@Injectable()\n"
                "export class BareOptService {\n"
                "  constructor(private readonly mailer?: MailerInterface) {}\n"
                "}\n"
            ),
            "src/only_optional.service.ts": (
                "import { Injectable, Optional } from '@nestjs/common';\n"
                "@Injectable()\n"
                "export class OnlyOptionalService {\n"
                "  constructor(@Optional() private readonly mailer?: MailerInterface) {}\n"
                "}\n"
            ),
            "src/only_inject.service.ts": (
                "import { Inject, Injectable } from '@nestjs/common';\n"
                "@Injectable()\n"
                "export class OnlyInjectService {\n"
                "  constructor(@Inject('MAILER') private readonly mailer?: MailerInterface) {}\n"
                "}\n"
            ),
            "src/second_param_bad.service.ts": (
                "import { Inject, Injectable, Optional } from '@nestjs/common';\n"
                "@Injectable()\n"
                "export class SecondParamBadService {\n"
                "  constructor(\n"
                "    @Optional() @Inject('AUDIT') private readonly audit?: AuditPort,\n"
                "    private readonly mailer?: MailerInterface,\n"
                "  ) {}\n"
                "}\n"
            ),
            "src/safe.service.ts": (
                "import { Inject, Injectable, Optional } from '@nestjs/common';\n"
                "@Injectable()\n"
                "export class SafeService {\n"
                "  constructor(@Optional() @Inject('MAILER') private readonly mailer?: MailerInterface) {}\n"
                "}\n"
            ),
        }
    )
    codes = sorted((f.code, f.rel_path) for f in findings)
    expected_d3 = [
        ("DUNE003", "src/bare_opt.service.ts"),
        ("DUNE003", "src/only_inject.service.ts"),
        ("DUNE003", "src/only_optional.service.ts"),
        ("DUNE003", "src/second_param_bad.service.ts"),
    ]
    if codes != expected_d3:
        print(f"FAIL DUNE003: got {codes}, expected {expected_d3}")
        failures += 1
    else:
        print("PASS DUNE003 NestJS optional DI parameter (balanced decorator parens)")

    # 4. DUNE004: CJK in code file AND extensionless shebang script vs allowed locale glob
    cjk_sample = "x = '\u6e2c\u8a66'\n"
    findings = run_case(
        {
            "src/logic.py": cjk_sample,
            "bin/my-cli": "#!/usr/bin/env python3\n# \u5584\u5f8c\nprint('hi')\n",
            "locales/zh.py": cjk_sample,
            "docs/readme.md": cjk_sample,
        },
        verify_cfg={"dune_lint": {"cjk_allow_globs": ["locales/**"]}},
    )
    codes = sorted((f.code, f.rel_path) for f in findings)
    if codes != [("DUNE004", "bin/my-cli"), ("DUNE004", "src/logic.py")]:
        print(f"FAIL DUNE004: got {codes}")
        failures += 1
    else:
        print("PASS DUNE004 CJK code guard (including extensionless shebang scripts)")

    # 5. DUNE005: hardcoded API secret detection (code + markdown deployment docs)
    fake_gemini_key = "AIzaSy" + ("A" * 33)
    findings = run_case(
        {
            "src/llm.ts": f'const KEY = "{fake_gemini_key}";\n',
            "docs/deployment.md": f" Key: `{fake_gemini_key}`\n",
        }
    )
    codes = sorted((f.code, f.rel_path) for f in findings)
    if codes != [("DUNE005", "docs/deployment.md"), ("DUNE005", "src/llm.ts")]:
        print(f"FAIL DUNE005: got {codes}")
        failures += 1
    else:
        print("PASS DUNE005 secret literal detection (code + markdown)")

    # 6. Actionable remediation text must accompany every finding
    if not all("Remediation:" in f.format() for f in findings):
        print("FAIL remediation guidance missing")
        failures += 1
    else:
        print("PASS actionable remediation message format")

    # 7. tracked_only skips untracked scratch files while still checking tracked ones
    import subprocess

    root = pathlib.Path(tempfile.mkdtemp())
    cjk = "x = 1  # \u6e2c\u8a66\n"
    (root / "tracked_ok.py").write_text("x = 1\n", encoding="utf-8")
    (root / "tracked_bad.py").write_text(cjk, encoding="utf-8")
    (root / "scratch.py").write_text(cjk, encoding="utf-8")
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
           "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false"]
    subprocess.run(git + ["init", "-q"], check=True)
    subprocess.run(git + ["add", "tracked_ok.py", "tracked_bad.py"], check=True)
    subprocess.run(git + ["commit", "-q", "-m", "init"], check=True)
    tracked = sorted(f.rel_path for f in dl.lint_repo(root, tracked_only=True))
    everything = sorted(f.rel_path for f in dl.lint_repo(root))
    if tracked != ["tracked_bad.py"] or everything != ["scratch.py", "tracked_bad.py"]:
        print(f"FAIL tracked_only: tracked={tracked} everything={everything}")
        failures += 1
    else:
        print("PASS tracked_only skips untracked files and still reads tracked ones")

    # 8. DUNE006: comment blocks, docstrings, comment ratio, string-hash safety, and config overrides
    ok_hash = "#!/usr/bin/env python3\n" + "".join(f"# ok {i}\n" for i in range(6)) + "x = 1\n"
    bad_hash = "#!/usr/bin/env python3\n" + "".join(f"# bad {i}\n" for i in range(7)) + "x = 1\n"
    string_hash = 'TEXT = """\n' + "".join(f"# md heading {i}\n" for i in range(10)) + '"""\n'
    ok_mod_doc = '"""\n' + "".join(f"line {i}\n" for i in range(8)) + '"""\nx = 1\n'
    bad_mod_doc = '"""\n' + "".join(f"line {i}\n" for i in range(9)) + '"""\nx = 1\n'
    ok_fn_doc = 'def f():\n    """\n    a\n    b\n    c\n    """\n    return 1\n'
    bad_fn_doc = 'def f():\n    """\n    a\n    b\n    c\n    d\n    """\n    return 1\n'
    ok_slash = "".join(f"// ok {i}\n" for i in range(6)) + "export const a = 1;\n"
    bad_slash = "".join(f"// bad {i}\n" for i in range(7)) + "export const a = 1;\n"
    bad_block_js = "/*\n" + "".join(f" * line {i}\n" for i in range(5)) + " */\nexport const b = 1;\n"
    ok_ratio = "".join(f"x_{i} = {i}\n" for i in range(32)) + "".join(
        f"# c{i}\n" for i in range(4)
    ) + "z = 1\n" + "".join(f"# d{i}\n" for i in range(3))
    bad_ratio = "".join(f"x_{i} = {i}\n" for i in range(28)) + "".join(
        f"# c{i}\nx_p{i} = {i}\n" for i in range(11)
    )
    findings = run_case(
        {
            "src/ok_hash.py": ok_hash,
            "src/bad_hash.py": bad_hash,
            "src/string_hash.py": string_hash,
            "src/ok_mod_doc.py": ok_mod_doc,
            "src/bad_mod_doc.py": bad_mod_doc,
            "src/ok_fn_doc.py": ok_fn_doc,
            "src/bad_fn_doc.py": bad_fn_doc,
            "src/ok_slash.ts": ok_slash,
            "src/bad_slash.ts": bad_slash,
            "src/bad_block.ts": bad_block_js,
            "src/ok_ratio.py": ok_ratio,
            "src/bad_ratio.py": bad_ratio,
        }
    )
    d6_codes = sorted((f.code, f.rel_path) for f in findings)
    expected_d6 = [
        ("DUNE006", "src/bad_block.ts"),
        ("DUNE006", "src/bad_fn_doc.py"),
        ("DUNE006", "src/bad_hash.py"),
        ("DUNE006", "src/bad_mod_doc.py"),
        ("DUNE006", "src/bad_ratio.py"),
        ("DUNE006", "src/bad_slash.ts"),
    ]
    if d6_codes != expected_d6:
        print(f"FAIL DUNE006: got {d6_codes}, expected {expected_d6}")
        failures += 1
    else:
        print("PASS DUNE006 comment/docstring bloat detection and boundaries")

    disabled = run_case(
        {"src/bad_hash.py": bad_hash},
        verify_cfg={"dune_lint": {"disable_rules": ["DUNE006"]}},
    )
    relaxed = run_case(
        {"src/bad_hash.py": bad_hash},
        verify_cfg={"dune_lint": {"comment_limits": {"max_comment_block_lines": 7}}},
    )
    if disabled or relaxed:
        print(f"FAIL DUNE006 overrides: disabled={disabled} relaxed={relaxed}")
        failures += 1
    else:
        print("PASS DUNE006 disable_rules and comment_limits overrides")

    # 9. DUNE006 comment_bloat_scope: default "changed" checks only branch-touched files vs origin/main,
    #    while explicit "all" checks untouched legacy files too.
    scope_root = pathlib.Path(tempfile.mkdtemp())
    scope_git = [
        "git", "-C", str(scope_root), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
        "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
    ]
    subprocess.run(scope_git + ["init", "-q", "-b", "main"], check=True)
    (scope_root / "legacy.py").write_text(bad_hash, encoding="utf-8")
    subprocess.run(scope_git + ["add", "legacy.py"], check=True)
    subprocess.run(scope_git + ["commit", "-q", "-m", "base"], check=True)
    subprocess.run(scope_git + ["update-ref", "refs/remotes/origin/main", "HEAD"], check=True)
    subprocess.run(scope_git + ["checkout", "-q", "-b", "feat/x"], check=True)
    (scope_root / "touched.py").write_text(bad_hash, encoding="utf-8")
    subprocess.run(scope_git + ["add", "touched.py"], check=True)
    subprocess.run(scope_git + ["commit", "-q", "-m", "add touched"], check=True)
    changed_hits = sorted(f.rel_path for f in dl.lint_repo(scope_root, tracked_only=True))
    (scope_root / ".agent-verify.json").write_text(
        json.dumps({"dune_lint": {"comment_bloat_scope": "all"}}), encoding="utf-8"
    )
    all_hits = sorted(f.rel_path for f in dl.lint_repo(scope_root, tracked_only=True))
    if changed_hits != ["touched.py"] or all_hits != ["legacy.py", "touched.py"]:
        print(f"FAIL DUNE006 scope: changed={changed_hits} all={all_hits}")
        failures += 1
    else:
        print("PASS DUNE006 changed vs all comment_bloat_scope")

    # 10. DUNE006 fail-closed on Python SyntaxError (ast + tokenizer) and missing base ref under changed scope
    syn_findings = run_case(
        {
            "src/broken.py": "def broken(:\n    pass\n",
            "src/unterminated.py": 'x = "unterminated\n',
        }
    )
    no_base_root = pathlib.Path(tempfile.mkdtemp())
    no_base_git = [
        "git", "-C", str(no_base_root), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
        "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
    ]
    subprocess.run(no_base_git + ["init", "-q", "-b", "main"], check=True)
    (no_base_root / "legacy.py").write_text(bad_hash, encoding="utf-8")
    subprocess.run(no_base_git + ["add", "legacy.py"], check=True)
    subprocess.run(no_base_git + ["commit", "-q", "-m", "init"], check=True)
    no_base_hits = sorted(f.rel_path for f in dl.lint_repo(no_base_root, tracked_only=True))
    syn_codes = sorted((f.code, f.rel_path) for f in syn_findings)
    if syn_codes != [("DUNE006", "src/broken.py"), ("DUNE006", "src/unterminated.py")] or no_base_hits != ["legacy.py"]:
        print(f"FAIL DUNE006 fail-closed: syn={syn_codes} no_base={no_base_hits}")
        failures += 1
    else:
        print("PASS DUNE006 fail-closed on SyntaxError (ast + tokenizer) and missing base ref")

    # 11. check_syntax_repo: verifies py/sh/js + extensionless shebang scripts, fails loudly on broken
    #     scripts, missing node runtime, or 0 matched code files
    syn_root = pathlib.Path(tempfile.mkdtemp())
    (syn_root / "app.py").write_text("x = 1\n", encoding="utf-8")
    (syn_root / "bin").mkdir()
    (syn_root / "bin" / "cli").write_text("#!/usr/bin/env python3\nprint('ok')\n", encoding="utf-8")
    (syn_root / "bin" / "hook").write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
    (syn_root / "run.sh").write_text("#!/bin/bash\necho hi\n", encoding="utf-8")
    (syn_root / "mod.js").write_text("const a = 1;\n", encoding="utf-8")
    ok_s, counts_s, errs_s = dl.check_syntax_repo(syn_root, tracked_only=False)
    if not ok_s or counts_s != {"py": 2, "sh": 2, "js": 1} or errs_s:
        print(f"FAIL check_syntax_repo valid: ok={ok_s} counts={counts_s} errs={errs_s}")
        failures += 1
    else:
        # Missing node on PATH must fail loudly rather than claiming js passed (isolated PATH with bash only).
        import shutil
        bash_only_bin = pathlib.Path(tempfile.mkdtemp())
        real_bash = shutil.which("bash")
        if real_bash:
            (bash_only_bin / "bash").symlink_to(real_bash)
        ok_no_node, counts_no_node, errs_no_node = dl.check_syntax_repo(
            syn_root, tracked_only=False, env={"PATH": str(bash_only_bin)}
        )
        # Missing bash on PATH must fail loudly too.
        ok_no_bash, _, errs_no_bash = dl.check_syntax_repo(
            syn_root, tracked_only=False, env={"PATH": str(pathlib.Path(tempfile.mkdtemp()))}
        )
        # Broken extensionless bash script must fail.
        (syn_root / "bin" / "hook").write_text("#!/usr/bin/env bash\nif true; then\n", encoding="utf-8")
        ok_bad_sh, _, errs_bad_sh = dl.check_syntax_repo(syn_root, tracked_only=False)
        (syn_root / "bin" / "hook").write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
        # Broken Python and non-UTF-8 Python/executable-extensionless files must fail loudly.
        (syn_root / "app.py").write_text("def broken(:\n    pass\n", encoding="utf-8")
        (syn_root / "bad_utf8.py").write_bytes(b"\xff\xfe\x00\x00")
        bad_exec = syn_root / "bin" / "bad_exec"
        bad_exec.write_bytes(b"\xff\xfe\x00\x00")
        bad_exec.chmod(0o755)
        ok_bad_py, _, errs_bad_py = dl.check_syntax_repo(syn_root, tracked_only=False)
        # Docs-only repo (0 code files) must fail loudly.
        empty_root = pathlib.Path(tempfile.mkdtemp())
        (empty_root / "README.md").write_text("# doc\n", encoding="utf-8")
        ok_empty, _, errs_empty = dl.check_syntax_repo(empty_root, tracked_only=False)
        node_check_ok = not ok_no_node and counts_no_node["js"] == 0 and any("node not found" in e for e in errs_no_node)
        bash_check_ok = not ok_no_bash and any("bash not found" in e for e in errs_no_bash)
        py_check_ok = (
            not ok_bad_py
            and any("app.py" in e and "python syntax error" in e for e in errs_bad_py)
            and any("bad_utf8.py" in e and "unreadable UTF-8" in e for e in errs_bad_py)
            and any("bin/bad_exec" in e and "unreadable UTF-8" in e for e in errs_bad_py)
        )
        if not node_check_ok or not bash_check_ok or not py_check_ok or ok_bad_sh or not any("bin/hook" in e for e in errs_bad_sh) or ok_empty or not any("0 code files" in e for e in errs_empty):
            print(f"FAIL check_syntax_repo guards: no_node={(ok_no_node, counts_no_node, errs_no_node)} no_bash={(ok_no_bash, errs_no_bash)} bad_py={(ok_bad_py, errs_bad_py)} bad_sh={(ok_bad_sh, errs_bad_sh)} empty={(ok_empty, errs_empty)}")
            failures += 1
        else:
            print("PASS check_syntax_repo (py/sh/js + extensionless shebang + missing node/bash + broken/non-UTF-8 py + 0-file guard)")

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

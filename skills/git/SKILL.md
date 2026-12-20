---
name: git
description: Safe git branch, commit, rebase, and push operations respecting protected branches and repository hooks.
version: 1.0.0
owner: project-agent-factory
trigger: git branching, staging, committing, or pushing changes
inputs:
  - repository working tree and branch state
outputs:
  - clean feature branch commits ready for verification and PR
used_by:
  - code-agent instances
reversibility: semi-reversible
limitations: Remote pushes and merges require passing git hooks and trust-zone rules.
---

# Git Operations Skill

> Git branch, commit, and push operations

## Purpose

Handle Git operations for ticket implementation:
- Create feature branches
- Commit changes
- Push to remote

---

## Branch Naming Convention

**STRICT RULES - No exceptions:**
- New features: `feature/leo/{ticket_id}`
- Bug fixes: `bugfix/leo/{ticket_id}`

Examples:
- `feature/leo/VP-15979`
- `bugfix/leo/LIS-12345`

---

## Safety Rules

**Allowed:**
- ✅ `git checkout -b feature/leo/*`
- ✅ `git commit`
- ✅ `git push` (to own branch only)

**Blocked:**
- ❌ `git push origin main:*`
- ❌ `git push --force`
- ❌ `git reset --hard`

**Merge:**
- User decides, Agent only generates Draft PR

---

## Commit Message Format

```
[{ticket_id}] {brief description}

Example:
[VP-15979] Add EMR integration for Holistic Health Code
```

---

*Last Updated: 2026-04-07*

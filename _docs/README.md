---
docType: index
scope: repo
status: current
authoritative: true
owner: skills
language: en
whenToUse: "When navigating skills repository documentation."
whenToUpdate: "When repository documentation layers, key docs, or governance routing change."
checkPaths:
  - AGENTS.md
  - .docpact/config.yaml
  - .github/workflows/docpact.yml
  - _docs/**
lastReviewedAt: 2026-12-14
lastReviewedCommit: 7f0dc055ec55892dcf990b6c09019fd3c7f03d72
---

# Skills Documentation

This directory contains the repo-local source documents governed by docpact.

## Layers

- Layer 0: `AGENTS.md` for mandatory agent entry guidance and skill-creator
  rules.
- Layer 1: `.docpact/config.yaml` for machine-readable governance.
- CI: `.github/workflows/docpact.yml` for config validation and PR
  documentation lint.
- Layer 2: current contracts, architecture, standards, and runbooks under
  `_docs/**`.

The web acquisition job runs the HTTP and Chromium fixture suites on Node 24. The development runbook gives the local command.
The `thesis-eval-fixtures` job verifies the offline scenario runner and test inputs.
See the [thesis evaluation guide](../evals/tsinghua-graduate-thesis/README.md) for independent student trials.

## Current Documents

- `_docs/contracts/repo-contract.md`: repository ownership, boundaries, and
  skill completion rules.
- `_docs/architecture/repo-architecture.md`: skill repository topology.
- `_docs/architecture/atomic-data-capabilities.md`: thin-Skill
  architecture and CLI/Research ownership boundary for atomic data sources.
- `_docs/runbooks/development.md`: creation, validation, and marketplace update
  workflow.
- `_docs/runbooks/atomic-data-skill-migration.md`: candidate inventory, staged
  migration, cross-repo PR order, and acceptance gates for data Skills.
- `_docs/standards/documentation-standards.md`: repo-local documentation rules.

## User Feedback

- [Contribution guide](../CONTRIBUTING.md)
- [Installed Auto Research reporting workflow](../tiangong-auto-research/references/issue-reporting.md)

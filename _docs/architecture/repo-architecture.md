---
docType: architecture
scope: repo
status: current
authoritative: true
owner: skills
language: en
whenToUse: "When changing skill directories, generated agent configs, repository README files, or marketplace metadata."
whenToUpdate: "When skill layout, install flow, validation workflow, or discovery metadata changes."
checkPaths:
  - AGENTS.md
  - README.md
  - README.zh-CN.md
  - .claude-plugin/**
  - "*/SKILL.md"
lastReviewedAt: 2026-12-29
lastReviewedCommit: 7b2ca26a51010c29cfca9c0a15929f51046c1b3e
---

# Skills Repository Architecture

## Overview

The repository is a collection of reusable agent skills. Each skill is a
directory with a required `SKILL.md` and optional `scripts/`, `references/`,
`assets/`, and generated `agents/` resources.

## Key Paths

- `AGENTS.md`: mandatory repository-level skill creation and validation rules.
- `README.md` and `README.zh-CN.md`: install, update, target agent, and
  environment variable instructions.
- `.claude-plugin/marketplace.json`: curated marketplace grouping metadata; it
  may be a subset of installable skill directories.
- `*/SKILL.md`: individual skill entrypoint and trigger description.
- `*/scripts/**`: executable helpers used by skills.
- `*/references/**`: supporting reference material.
- `*/assets/**`: reusable skill assets or templates.
- `*/agents/**`: generated agent configuration files.

## Runtime Shape

Skills are consumed by external agent runtimes through the `skills` CLI or by
copy/symlink installation. Some skills require environment variables for
external APIs; those requirements belong in the relevant skill docs and the
repository README when broadly useful.

`tiangong-research-data-audit` is a standalone review skill. Its guidance
separates source quality from fitness for a specific study and links
experimental units to the downstream model. The basic screens read one local
table using the Python standard library. A separate, optional CPU environment
uses NumPy, headless OpenCV and PDFium to retrieve and verify candidate
relations across authorized files. It reports direct pairs, source checks,
extraction gaps and technical evidence. Users control the local input list,
output location and private cache. Neither path uploads manuscripts, runs
workbook macros or decides intent. The optional collector uses explicitly
provided public DOIs and constrained publisher endpoints to prepare local inputs.
Workbook forensics preserves cell ranges, skips formula results, audits monotonic
date columns for backward jumps or repeated blocks, detects binary/ADC quantization
steps, schedules multi-workbook vectors via fair two-level round-robin budgeting,
and reports bounded coverage independently of the strict single-table statistical
reader. Read-only corpus staging (`stage_corpus.py`, `forensic/biff8.py`, `forensic/ooxml_safe.py`)
honors any existing `papers.json` authorization manifest, converts macro-free BIFF8
`.xls`, safely unpacks single-layer `.zip` archives with code quarantined to
`code_static_only/`, and extracts native `.docx` media (producing downsampled,
losslessly encoded PNG screening copies above 32M pixels when OpenCV is available,
while retaining hash-linked originals) and row-preserving XML tables without altering
author `disclosure` metadata. `static_code_audit.py` inspects `.ipynb`, `.py`, and
`.R`/`.Rmd` files via JSON/AST/regex without execution, while `text_overlap.py`
screens cross-document 12-word shingles, numeric table-row 4-tuples (requiring PDFium
for PDFs), and dual-track reference parses behind a strict denominator coverage gate.
Vision and spectrum screening neutralize masked microscopy footers and uniform border
label boxes before SIFT extraction (with automatic fallback to corner masking if
descriptor count drops), suppress binary chart/white-gutter false-positive seams,
fold repeated whole-object non-photo page-1 publisher margin logos across three or
more papers out of active link queues, and vectorize `--exhaustive` plotted spectrum
search across `±8%` linear horizontal stretch with off-shift negative controls. Native review uses the host's visual inspection, ad hoc calculations and an
independent challenge when available. A local helper separates source views
from algorithm cards and records coverage and disagreements. It never launches
a model or executes generated code. Adaptive review binds local image,
spectrum and workbook tests to the source packet. The host follows the returned
review stage, retaining prior findings, competing mechanism conflicts
(`retain_disputed_mechanism`), structured printed-versus-recomputed fact locks,
untruncated multi-branch merges, and pre-release deliverable lint checks in separate
snapshots. The local preview offers each review stage and method a turn
within its character budget. Counts in the coverage file distinguish
previewed records from deferred work. The full queues retain stable IDs.
Managed workflows retain their own controls.

`tiangong-kb-ingest` is a thin orchestration Skill over an exact published
Tiangong CLI. Its offline contract rejects stale or inconsistent CLI literals;
its explicit networked install smoke exercises both copy and symlink installs,
then verifies the exact CLI version, KB help surface, and a credential-free
local bulk scan without contacting the backend.

`tiangong-auto-research` documents both the interactive setup Wizard and the
CLI-owned declarative path. Its references explain fixed workspace-local YAML
discovery, complete explicit materialization of every current catalog Skill,
credential, and setting, owner-only env input with empty disabled options, no
interactive fallback after a declaration error, and complete-readiness gating.
The Skill does not duplicate the closed YAML schema or parse configuration; the
CLI-generated template and validator remain authoritative.

The canonical Skill's environment reference distinguishes configured reviewer
recipients, runtime readiness and unverified upstream identity. It preserves
explicit custom-provider authorization and uses the CLI's routing binding rather
than maintaining another authorization ledger. The sandboxed-IDE reference
separates individual approval rejection from asynchronous host task pauses and
routes recovery to the observed control layer without repeated paid retries.

Publication guidance preserves the closed analysis identity while material files
are authored, then uses the CLI-owned result-lineage schema and freeze checks.
It includes actual figures/tables and raw-byte hashes, preserves unaffected
evidence/materials, and routes stale core bindings back to supported base recovery.
The Skill does not relabel old scientific results, patch the control store or
present a mechanical binding as proof of scientific fidelity.

The canonical Skill also owns the native-host research-question gate. It runs
before setup or tool use, pauses conclusion-presupposing or
counterevidence-excluding requests with one testable rewrite, and waits for the
user. The CLI may install and verify host routing instructions, but it does not
implement a model-driven bias classifier.

`tiangong-auto-research/assets/research-policy/defaults/**` is the versioned,
generic source pack for top-journal Policy initialization. It is immutable
source material, not a user Policy or journal endorsement. The CLI copies a
selected stack into the user-selected research workspace, where a human may
customize and explicitly approve the exact resolved content.

`tiangong-auto-research/references/scientific-design.md` defines the Skill-side
native workflow for a closed project-specific design, explicit public
pre-admission registration of raw model/environment objects, frozen-versus-
pending null semantics, exact portable review-blob promotion, three early independent
scientific review gates, post-acquisition decomposition/evidence-atom/content
freeze, evidence-construct canary binding, inference snapshot, reproducible
analysis and Claim-Evidence Graph, role-complete submission packaging,
Policy-owned future freeze obligations for models, environment locks, and
source-derived uncertainty states, authoritative recovery generations, and
portable audit handoff. The Skill supplies instructions and conservative
defaults only. The CLI owns schemas, hashing, stage admission, mechanical
evaluation, lifecycle reservations, other-family reviewer isolation, and
semantic audit verification; the configured native Codex, Claude, WorkBuddy,
or CodeBuddy host remains the scientific producer.

Large evidence sets use the CLI's optional pre-freeze role forecast and bounded
atomic decomposition/atom batches. File-size preflight distinguishes an
artifact ceiling from aggregate output limits. Prepared scientific reviews use
the configured isolated transport through an explicit cost-confirmed execution
command. Recovery selects same-project revision, completed acquisition/content
inheritance or discovery-only inheritance according to changed dependencies and
locked-runtime support. The optional explicit two-project status comparison
separates work identity, exact bytes and project-specific claim applicability;
it is a derived CLI view, not an evidence-admission or approval channel.
Source notes and extraction may be reused while scientific review remains
target-specific. Cost guidance preserves actual-versus-reserved accounting and
does not infer token savings from packet-byte reduction.
These recipes do not duplicate schema evaluators or add per-record verification
loops to the Skill.

`references/execution-assurance.md` routes the canonical orchestrator through
CLI-owned original/current task contracts, exact scope confirmation, native
check intake, pre-analysis same-project evidence revision and task-aware
review/audit. Compatible runtimes may explicitly reopen discovery for new
sources without changing project identity. The Skill reports task coverage
separately from workflow/publication status and keeps all producer work native;
it neither implements a second state machine nor adds fixed paid reviewer rounds.

For compatible locked runtimes, the same reference separates read-only design
amendment planning from exact operator confirmation and submission. It limits
changes to existing planned lifecycle declarations and model/parameter links,
retains actual confirmation-source provenance without claiming authenticated
authorship, and reuses valid evidence and fulfillment while requiring the
CLI-reported new scientific reviews. Substantive and post-analysis design
changes remain successor work; the CLI owns version history and recovery.

`references/fulltext-access-preflight.md` is conditional acquisition guidance
for a small representative check of materially necessary authorized full text.
It uses existing exact route/receipt/artifact and handoff channels, distinguishes
browser access from another transport, and reuses still-applicable content. It
adds no network diagnostics, entitlement classifier, VPN/login mutation or global
setup gate; machine validation and durable access state remain CLI-owned.

`references/bounded-investigation.md` adds a conditional path for multiple native
trials on one computational requirement. It consumes CLI-owned envelope,
status, candidate and promotion schemas; it adds no executor or automatic loop.
One approved envelope covers its permitted trials. Candidate promotion, exact
scientific freezing and fresh certification retain their separate boundaries,
and unresolved observation cannot be silently retried or accepted. Existing
independent review and task completion remain authoritative.

The assurance reference also links saved evidence reads, closest-work decisions,
discriminative pilot interpretation and permitted review repairs to concise
researcher explanations. Conditional publication guidance records project map
conventions and distinguishes text-only access from actual image review. Setup
recipes select a reviewed explicit candidate when the old locked CLI lacks
upgrade support, then use the candidate's returned transition commands. The
Skill adds no provider logic, receipt schema or second lifecycle record.

The same reference guides original-request provenance, same-project fulfillment
of explicitly pending model/environment/parameter slots, actual native calculation
observation and acceptance, and packet-only on-demand artifact reads. The CLI
owns closed schemas and runtime/audit relationships. The Skill keeps reasoning
native, preserves original assumptions and human scope approval, distinguishes
unverified reports from observed processes, and never treats byte/read identity
as scientific or environment attestation. It does not impose a second aggregate
context-length gate or reproduce the on-demand server in Skill code.

`tiangong-auto-research-workbuddy` is a thin sandboxed-IDE adapter. It routes
WorkBuddy/CodeBuddy native producer tasks back to the canonical orchestrator and
its `sandboxed-ide.md` reference. It owns no duplicate research schema or
control-plane behavior. Independent review remains a CLI-owned Codex/Claude
route through either the native platform capsule or the signed sidecar bridge.

`tsinghua-graduate-thesis` defaults to a read-only first pass on an
unambiguous manuscript. Word `inspect --initial`, PDF `--initial --summary`
and the static TeX entrypoint `scripts/inspect-tex.py` return a compact
account of coverage, findings and limits. Word resolves body style inheritance
and reports section numbers separately from chapter labels. TeX follows
literal local includes without running the project. Short reports are for
first-pass feedback only. Existing detailed audit outputs remain the inputs
to repair and review workflows. Word inspection skips submission-specific findings
when the mode is unknown. The PDF `--initial` pass checks metadata, sizes and
fonts without extracting body text or rendering. Specific questions, scoped
checks, copy repairs and full reviews follow their own workflows.
`references/format-requirements.json` distinguishes institutional rules,
template guidance and internal checks. Department exceptions come from the
current task. A single `requirements.mjs --id` query returns the rule and
its conditions without assuming a degree, output mode or file format.
`scripts/docx-tool.py` validates the package, plans explicit section edits
and verifies a staged copy in the same output mode.
`scripts/docx-to-pdf.mjs` checks its private snapshot with the
same helper before trying a converter.

`scripts/render-pdf.mjs` and `scripts/audit-pdf.mjs` share the renderer
probe in `scripts/pdf-renderer.mjs`. A zero exit with a Poppler font or
language-pack error fails the probe. Blank detection requires a visible
control page on the same renderer. An inconclusive control and an existing
output path have distinct failure statuses. For blank-page reviews, the
optional `--check-ink` flag pairs each physical page with its measured
pixel count. Weak or failed probes remain unverified.
Page-size coverage is independent of text
sampling. `scripts/review-report.mjs` records scoped evidence and gaps without
assigning a submission verdict. Real Adobe-GB1 and raster/blank PDF fixtures
exercise these boundaries in the isolated container.

`web-resource-acquire` uses the Node HTTP(S) client for checked connections.
Each redirect receives a fresh address check and custom headers stay on their
initial origin. Its Chromium path uses an isolated context, an OS-temp profile
and download staging directory outside `--out-dir`, a network barrier and
policy-checked GETs. Captured URL metadata omits credentials and queries.
Authenticated downloads use a manual browser handoff. The content-type checks
cover document containers and the file writer coordinates artifact names with
their manifests. The `web-resource-acquire` CI job exercises public-format and
browser behavior against local fixtures.

## Atomic Data Skills

The architecture and staged inventory are documented in
`_docs/architecture/atomic-data-capabilities.md` and
`_docs/runbooks/atomic-data-skill-migration.md`.

An atomic data Skill is a thin semantic entrypoint over a compatible published
Tiangong CLI capability. It keeps source guidance, limitations, agent
instructions, and a machine-checkable contract-major/required-feature requirement. The caller or
workspace runtime lock owns the exact package; connector logic, schemas,
credentials, retries, and core receipts live only in the CLI's
TypeScript 7 runtime. Auto Research reuses its workspace-locked runtime and adds
its own evidence admission and persistence instead of executing a second Skill
script.

Twenty-one EcoCouncil migration Skills plus the post-migration GDELT Web NGrams
extension now use this shape: AirNow, Federal Register,
USGS Water IV, three Open-Meteo sources, NASA FIRMS, OpenAQ, EPA EIS, USBR RISE,
USBR Project Records, three Regulations.gov semantic entrypoints, separate
GDELT DOC, Events, GKG, and Mentions entrypoints, Bluesky Cascades, and separate
YouTube video-search/comment entrypoints, and GDELT Web NGrams. Regulations.gov search and detail
bind different operations of one capability, while attachments uses its own
capability; the two YouTube Skills likewise bind different operations of one
capability; the GDELT Skills bind five independent capabilities with one
operation each. Each directory has only
`SKILL.md`, generated agent metadata, and a package-independent capability
requirement; its
former Python connector and duplicate provider references are absent. These
become production migrations only after a compatible CLI package is published
and the repository-level migration provenance/install smoke qualify that
release. Ordinary compatible CLI releases do not rewrite every Skill. RSS/full-text,
Figshare, academic-paper, Tiangong/KB, and private-email
candidates have completed their boundary audit and retain their specialized
runtimes rather than losing core content, artifact, product, research, or
account-security semantics. The current candidate keeps GDELT DOC and both USBR
capabilities discoverable but suspended alongside Regulations.gov; Auto Research
dynamically excludes them, while AirNow remains available through the regional
endpoint of the same official S3 bucket.

## Integration Points

- The root workspace pins this repository as a submodule.
- Consumers install skills into project or user agent directories.
- Marketplace metadata influences discovery and install ordering for the subset
  it lists.

## User Feedback

`CONTRIBUTING.md` and `.github/ISSUE_TEMPLATE/**` expose the shared workspace
reporting contract. The canonical Auto Research Skill routes feedback before
research setup or scientific-question gating and includes complete offline
Markdown templates in `references/issue-reporting.md`. The WorkBuddy adapter
uses that same route, including when setup is absent. Form labels and agent
headings stay aligned; reporting gathers existing evidence without running
research or implicitly submitting externally.

The default Auto Research entry assigns operational responsibility to the native
assistant and routes fresh-context continuation through existing task/check
state. Compatible packets supply taskAcceptance and exact result artifacts;
older packets can use task status. Explicit independent workflows retain their
existing plan/index. Portable audit export is conditional on an actual handoff
or audit need. Installed routing/restart facts do not attest host activation.

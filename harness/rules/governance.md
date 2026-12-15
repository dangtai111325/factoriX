# Project governance

This policy supports the [local workflow](workflow.md). The canonical checkout and documented decisions, not a chat transcript, establish project state. Read the current baseline and only the context relevant to the task.

## Logical roles and authority

| Role | Accountable for | Boundary |
|---|---|---|
| Project Owner (PO) | Product goals, priority, scope, material trade-offs, environment/data grant and business acceptance | Does not need to approve routine implementation steps |
| Architecture Owner (SA) | Compatible design, contract coherence and technical disposition when delegated | Cannot expand product scope or accept on behalf of the PO |
| Execution Agent | Source investigation, implementation, checks, authorized delivery, recovery and handoff | Cannot grant itself authority or silently add opt-in work |
| Independent Reviewer / QA | Diff, contract, negative cases and evidence review | Cannot weaken acceptance criteria or misrepresent independence |
| Infrastructure / Data Custodian | Authorized environment, data custody, limits and recovery | No implicit export, exposure, destruction or production grant |

One person or agent can hold several roles. These are engineering responsibilities, not application RBAC or installation roles such as EDGE/CENTER. Do not create a Governor tier, spawn extra agents or require role registration for routine work. Obtain independent review when appropriate and available; label review by the implementing agent as `self_review`, never `independent_review`.

## Authority resolution before side effects

| Situation | Action |
|---|---|
| Read-only question or plan request | Inspect and answer; no edits, commit or deployment |
| Implementation request without a delivery choice | Ask once as specified by [AGENTS.md](../../AGENTS.md); discuss only requested deviations |
| Route already stated or confirmed | Execute autonomously inside scope; do not ask again for routine steps |
| Commit only, no deploy, or Harness/docs only | No application build, restart or rollout |
| Alternate worktree, lab, backup, remote Git/CI or retention requested | Apply only the agreed exception; other items retain their defaults |
| Routine test failure or reversible recovery already in scope | Fix, commit and verify again; no repeat approval |
| Breaking contract, undeclared migration, irreversible or out-of-scope live/OT/production action | Stop the affected action and seek the applicable decision or grant |
| Missing tool, access or environment | Record the exact `BLOCKED` step; finish independent safe checks |
| Shared worktree with conflicting edits | Preserve other work; do not stage, overwrite, reset or silently create a worktree |
| Unapproved proposal or historical note | Not binding; do not treat it as current authority |
| Ledger attestation or evidence result | A record, not an ACL, permission, approval or independent proof |

### Resolve disagreement

1. Check whether the decision applies to this product, workstream and environment.
2. Check who had authority for the decision and whether approval actually happened.
3. Apply the latest explicit applicable owner decision within that authority and the [safety boundaries](safety.md).
4. If a material conflict is unresolved, pause only the conflicting action. Report the evidence, impact, safe options and what can continue.

Recency does not override safety, contractual constraints or actual access. `approval_ref`, `authority_ref`, `verified: false` and `authority_verified: false` do not authenticate a signer or expand a grant. Neither a role label nor a passing check permits release.

## Reuse and work packages

Use **reuse → configure → extend**. Inspect existing services, contracts, components and tests before introducing parallel infrastructure or patterns; establish a real gap and preserve neighboring behavior. Scale the [work package](../templates/task.md) to the task. Record authority, baseline, exclusions, expected results, escalation limits and evidence references, without requiring a new issue, form or ledger for every task.

## Decisions, baselines and acceptance

Use the [canonical technical documentation](../../docs/README.md#quy-tắc-vòng-đời-quyết-định-và-baseline-adr-lifecycle) for material architecture decisions, lifecycle and baseline dimensions. Keep source, built artifact, actual deployment and data/config identities separate. Capture transitions that matter, not every minor edit.

| Axis | Meaning | What it does not imply |
|---|---|---|
| Verification | A named check was observed on the stated revision and scope | Release permission or acceptance |
| Technical readiness/acceptance | A candidate is ready for review, accepted within a delegated scope, or needs correction | Business acceptance or deployed status |
| Owner business acceptance | The owner or authorized business decision-maker explicitly accepted the outcome | A result inferred from CI, deployment, silence or permission to implement |

`READY_FOR_REVIEW` and `READY_FOR_OWNER` permit a truthful handoff without waiting for a response. A bounded acceptance must name remaining gaps. Reconcile a changed candidate before relying on old evidence. Use the [handoff template](../templates/handoff.md); keep sensitive data and private evidence outside Git.

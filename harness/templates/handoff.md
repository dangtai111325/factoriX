# Handoff record

Include branch and SHA, diff fingerprint or commit IDs, completed items, exact source/test references, commands and statuses with revision, decisions, scoped omissions, reviewer, next action and how to reproduce. Keep credentials, logs, production data and conversation text out. A receiver should not need this conversation or a local checkout.

Delivery evidence: branch commit, CI URL/status, merged SHA, synchronized VPS SHA, service/image + health and postdeploy feature smoke (or verified Harness/docs-only checkout, Docker N/A), rollback result if used, and scoped cleanup. Keep a failed or blocked stage visible; a merge alone is not a product release.

Optional, nonblocking follow-up: lesson → proposed Harness edit(s) + precise files → demonstration test. Request approval for only those changes after delivering the feature.

# Work package

## Fast path

In a few lines state the objective, scope/non-goals, actual VPS path/branch/base SHA and existing work, source/contracts/tests, observable acceptance, agreed/default delivery and authority, and expected evidence. No task CLI or ledger is required. Use [intake](../runbooks/plan-and-improve.md); do not ask again once the route is known.

## Full package

```yaml
id: <task>
objective: <observable outcome>
role: <assigned responsibilities>
risk: <low, standard or high>
baseline:
  source: <actual SHA and workspace>
  architecture: <decision/contract refs>
  design: <approved ref or N/A>
  environment: <target and limits>
authority: <actual grant and exceptions>
scope: [<bounded change>]
exclusions: [<protected behavior, files and data>]
reuse: [<existing components/contracts>]
impact: [<affected consumers and migration/data impact>]
acceptance:
  - id: AC-01
    expected: <result>
    verification: <check>
    required: true
escalation: [<material triggers>]
recovery: <rollback and cleanup limits>
evidence: <sanitized references>
next_action: <first concrete step>
```

At handoff record the actual revision, results, wiki/knowledge/graph review and open gaps. No secrets or raw logs.

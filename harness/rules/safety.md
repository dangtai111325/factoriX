# Safety and truthfulness

- Use the authorized VPS, Git and application permissions. Do not bypass access checks or expose services for Harness. Do not inspect secrets, private keys, raw operational logs, backups or live DB for discovery. Do not execute untrusted diff scripts. State, credentials and generated evidence stay outside Git.
- Preserve unrelated work and data. No forced reset, blanket `git clean`, Docker prune, volume deletion or silent overwrite. The default 8080 release replaces only the app on the designated test installation; it does not authorize changing credentials, data services, OT endpoints or another deployment. An undeclared migration or irreversible change is not a routine app test.
- For UI acceptance use ordinary app permissions; clean only the objects made by the test and honor the owner's keep list. On an actual operational installation, default to read-only smoke. Do not point destructive/integration test programs at the running appliance or weaken their guards to get a green run.
- Index with the approved offline toolchain; do not evaluate app code or treat static links as runtime proof. Record tests, observed output and exact revision; an unrun or failed required check never passes.

Roles, `approval_ref`, `authority_ref`, `verified: false`, `authority_verified: false` and `PASS` evidence never grant access or execution rights.

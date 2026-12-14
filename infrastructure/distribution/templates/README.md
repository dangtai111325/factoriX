# FactoriX @VERSION@ Offline Installer

Source revision: `@COMMIT@`. Internal demo only. Use non-sensitive demo data.

1. Verify the external ZIP SHA-256 against the checksum sent through a trusted channel. Extract the ZIP into a writable folder. An unsigned executable may be blocked by organization policy; ask your administrator, and do not disable security controls.
2. Start a supported local Docker Engine with Compose, or Docker Desktop in Linux container mode. Containers are Linux amd64 on both platforms. No Internet is needed to install from a verified bundle.
3. Windows x64: run `Setup-Windows.exe`. Linux x86-64: run `bash setup-linux.sh`. Follow the local Setup Wizard. On a headless server forward the displayed Wizard and application loopback ports with `ssh -N -L CLIENT_PORT:127.0.0.1:SERVER_PORT user@server`; follow any canonical URL instructions shown by Setup.
4. Review the plan and confirm. When FactoriX opens `/setup`, enter the one-time setup code, choose EDGE or CENTER, and create the first administrator. Do not put passwords or setup codes into URLs.
5. Use the installed Manager to start, stop, diagnose and repair. Retain the original ZIP for offline repair. Default uninstall removes runtime only; deleting data permanently requires explicit confirmation. Neither operation removes Docker Desktop or unrelated Docker resources. Permanent deletion is not secure erase.

Local-only is the default. For authorized LAN use HTTPS, independently verify the certificate fingerprint against the host, then follow organization trust procedures. Never bypass certificate validation. Advanced HTTP LAN sends passwords, sessions and traffic unencrypted and is for isolated demo networks with disposable identities only. Do not expose this deployment to the Internet. No OTA or managed encryption at rest.

Docker Desktop use depends on your organization's license. This package does not include Docker Desktop. See `licenses/THIRD-PARTY-NOTICES.txt` for distribution restrictions.

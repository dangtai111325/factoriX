# FactoriX @VERSION@ Setup (online dependencies)

Source revision: `@COMMIT@`. Internal demo only. Use non-sensitive demo data.

This package contains the FactoriX application image only. It does not bundle PostgreSQL, RabbitMQ or TDengine. Verify the external ZIP SHA-256 against the checksum sent through a trusted channel, extract the ZIP into a writable folder, and review `licenses/THIRD-PARTY-NOTICES.txt`. An unsigned executable may be blocked by organization policy; ask your administrator and do not disable security controls.

1. Start a supported local Docker Engine with Compose, or Docker Desktop in Linux container mode. Containers are Linux amd64 on both platforms.
2. This package needs a network connection when Setup starts, so Docker can fetch the exact pinned PostgreSQL 17.11, RabbitMQ 4.4.0 and TDengine 3.4.3.9 images from their official Docker Hub repositories after you confirm the installation plan. No dependency image is bundled or redistributed by this package.
3. Setup requests the exact pinned `tdengine/tsdb:3.4.3.9` identity directly from official Docker Hub. Use must be permitted under the vendor's applicable terms; this notice is not a license clearance (see `licenses/THIRD-PARTY-NOTICES.txt`). If Docker cannot fetch or validate the image, or an existing alias conflicts, Setup stops before data containers are provisioned; fix access and retry with the same ZIP. A later failure is reported at its step and can be resumed with the same ZIP.
4. Windows x64: run `Setup-Windows.exe`. Linux x86-64: run `bash setup-linux.sh`. Follow the local Setup Wizard. On a headless server, forward the displayed Wizard and application loopback ports with `ssh -N -L CLIENT_PORT:127.0.0.1:SERVER_PORT user@server`; follow any canonical URL instructions shown by Setup.
5. Review the plan and confirm. When FactoriX opens `/setup`, enter the one-time setup code, choose EDGE or CENTER, and create the first administrator. Do not put passwords or setup codes into URLs.
6. Use the installed Manager to start, stop, diagnose and repair. Retain the original ZIP and network access for repair or retry. A failed download stops before provisioning; later failures may already have created containers or volumes belonging to that instance and should be resumed with the same ZIP rather than treated as absent. Default uninstall removes runtime only; deleting data permanently requires explicit confirmation. Neither operation removes Docker Desktop or unrelated Docker resources. Permanent deletion is not secure erase.

Local-only is the default. For authorized LAN use HTTPS, independently verify the certificate fingerprint against the host, then follow organization trust procedures. Never bypass certificate validation. Advanced HTTP LAN sends passwords, sessions and traffic unencrypted and is for isolated demo networks with disposable identities only. Do not expose this deployment to the Internet. This package does not automatically apply OTA updates and provides no managed encryption at rest or secure erase.

Docker Desktop use depends on your organization's license. This package does not include Docker Desktop. See `licenses/THIRD-PARTY-NOTICES.txt` for dependency terms and distribution restrictions.


### Software Updates

On a managed installation with a trusted update channel, sign in as an administrator, open **Administration → Software Updates**, then choose **Check for Updates**. Confirm the version and expected downtime before selecting **Update**. No installer ZIP is required for this operation. Only the FactoriX app is replaced; collection can pause while it restarts. Do not uninstall or delete volumes in response to a failed update. Check the Manager and retry the check when the connection returns. An unmanaged instance needs its operator, not a new database.

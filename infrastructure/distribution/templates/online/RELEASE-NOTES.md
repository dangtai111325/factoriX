# FactoriX @VERSION@

Internal-demo online-dependency setup candidate; revision `@COMMIT@`. Check the separate acceptance report for exact tested platforms, modes and results. This ZIP includes only the FactoriX application image; PostgreSQL and RabbitMQ are fetched by Docker from their official pinned digests during installation, and TDengine is not included or downloaded by Setup. No automatic OTA apply, managed database encryption or secure erase. Do not use real customer data.

The referenced TDengine image `tdengine/tsdb:3.4.3.9` (local index tag `sha256:7adea6c93115e98b5097f919fab542c9f924eb76527fdc7dc89524c6a54c8f30`, linux/amd64 config `sha256:1a17e7be96d5d7e13d4618d298e56e6ecee322b00ce526304af36703e829fbc2`) contains an entrypoint marked `LicenseRef-TAOSData-Commercial` alongside AGPLv3 core components. It is not bundled or redistributed by this package. Use only under applicable terms and obtain any required license clearance; this notice does not establish permission.

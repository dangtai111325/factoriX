# React single-page console: shell, screens, live stream client

The React single-page console: authentication screens, hierarchy and connection management, signals, models, storage, historian, dashboards and the live runtime that keeps widget values current.

## What it owns

- The API client, including how the CSRF header is attached.
- The live stream transport with its reconnect and resubscribe behaviour.
- Dashboard editing and the published view, plus the runtime provider widgets read from.

## Entry points

- [apps/web/src/main.tsx](../../../apps/web/src/main.tsx)
- [apps/web/src/App.tsx](../../../apps/web/src/App.tsx)
- [apps/web/src/api/client.ts](../../../apps/web/src/api/client.ts)
- [apps/web/src/lib/liveStream.ts](../../../apps/web/src/lib/liveStream.ts)
- [apps/web/src/lib/connectivity.ts](../../../apps/web/src/lib/connectivity.ts)
- [apps/web/src/store/AppContext.tsx](../../../apps/web/src/store/AppContext.tsx)
- [apps/web/src/features/auth/context/AuthProvider.tsx](../../../apps/web/src/features/auth/context/AuthProvider.tsx)

## Where the data lives

- No business state is persisted in the browser; it is a view over the API.
- The live socket is opened lazily and re-established with capped exponential backoff.

## How to verify

- [apps/web/tests/dashboardExtra.test.ts](../../../apps/web/tests/dashboardExtra.test.ts)

## Related flows

- `historian-query` — A Historian chart: request, source resolution, series read, gaps
- `dashboard-realtime` — Dashboard realtime: published document, resolved sources, pushed values
- `session-csrf` — Signing in and every write that follows: session cookie plus CSRF header

## Invariants that hold here

- `server-side-verdict` — Freshness verdicts are server-authoritative

## Gotchas

- The client does not decide freshness. It displays the verdict the server sent.
- The editor and the viewer read different endpoints: draft for editing, published for viewing.
- There is very little front-end test coverage. Treat UI changes as unverified until exercised in a browser.

## Catalog layout

Use the shared CatalogLayoutToggle and useCatalogLayout hook for Data Models, Connections, Edge Instances and the local Dashboards tab. Only the display mode is saved per origin and catalog. With storage blocked the controls remain usable in memory. Keep selection, search, pagination and permission checks independent of display mode. Check keyboard access, mirrored read-only actions and empty results in both layouts.

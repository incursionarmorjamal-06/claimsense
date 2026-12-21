# TDD 04B — Handler browser and proxy

**Approved by Jamal · R4 · Seat E · [Issue #8](https://github.com/incursionarmorjamal-06/claimsense/issues/8) · Named owner pending.** [Ownership and contracts](README.md)

Build the React, TypeScript and Vite client against the 04 examples. Keep transport in frontend/src/api.ts and view state in App.tsx or local components. Use typed fetch requests with the simulated reviewer, idempotency key and replay cursor. Parse SSE frames across arbitrary byte boundaries, ignore comments and apply complete events in sequence. Disable Nginx buffering for streams and set its read timeout above the heartbeat interval.

Show queue, screened detail, progress, expandable cited wording, payout breakdown, rationale, flags and usage. Present the exact proposal version under review. Disable duplicate submissions while pending. An edit shows a new review card. On conflict reload the current snapshot. Show delivery pending separately from a recorded decision. Display unknown usage as unavailable.

AbortController closes the subscription on navigation. Explicit Stop sends the cancellation request and waits for server state. Reconnect through the read route with the last applied cursor. Replace local state on snapshot, ignore duplicates and refresh on gaps. Discard delayed frames from a previously selected claim.

Build with `npm run build` after dependency installation in frontend. Test split frames, reconnect, stale review, note validation, double-click, keyboard navigation, accessible status announcements, failure and retry with a fake server. Repeat through Nginx against the integrated API.

# Verification
Frontend on Node 22. Lint (TypeScript), build, 8 chat tests and 5 Sentry tests passed. Vite reported existing Browserslist age and Zod annotation warnings. Local Chromium smoke passed with an in-memory bundle, fake Neon SDK, intercepted HTTP and simulated polling tick. Run from frontend with Playwright available via NODE_PATH and optional CHROMIUM_PATH using `node tests/chat.browser.cjs`. No live services.

| Test | Behavior | Regression | Change that breaks it |
| --- | --- | --- | --- |
| restore and update | keep the owner's job and files | lost metadata | replace instead of merge |
| discard foreign | purge ownerless, malformed or foreign state | private preview visible | remove owner comparison |
| switch accounts | new draft survives old completion | stale write | allow retired session writes |
| logout | no resurrection after same-account return | old job restores draft | check only account ID |
| storage denied | chat remains usable | crash | let storage errors escape |
| late restored history | B stays visible | A replaces B | drop success guard |
| obsolete error | only the current failure ends loading | stale failure clears B | drop catch or finally guard |
| unmount | pending fetch aborted and ignored | stale callbacks | skip cancellation |
| chat.browser.cjs | delayed approval, restoration, A→B, live account change, delayed logout | approval starvation or draft recreation | abort on poll or accept account checks after sign-out starts |

Deliberately removing the owner comparison and request guards in temporary copies failed tests 2, 6, 7 and 8. Prior to the review fixes an overlapping poll superseded the initial check and a late response recreated the second draft during logout. Chromium passed after both fixes.

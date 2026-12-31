# Chat session isolation
Step 5 only. Use the existing verified /v1/auth/me ID and one tab record. Discard legacy drafts because ownership cannot be inferred. Keep same-account recovery. Share one cancellable history reader between restoration and selection. No backend changes.

Proposed impact / likelihood per docs/testing-strategy.md, pending owner review. Both require behavioral tests including errors.
- A4 (audit A4, step 5), high / medium. On a shared browser a second user can read a draft, attachments and job preview, including via an ownerless entry or a late write after logout. Check restoration, replacement, logout and corrupt storage.
- B6 (audit B6, step 5), high / medium. A delayed history response can misdirect a teacher's next message. Check late success/error, loading, repeated selection, restoration and cancellation.
- Review REV-001, high / medium. Slow account validation must survive the 15 s polling tick.
- Review REV-002, high / medium. During delayed sign-out, a late account check must not recreate a saved draft.

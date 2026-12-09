# Approved UX changes — implementation record

Plan: (1) explicit Connection → two-column Projects → Review setup; (2) accurate staging and shared action labels; (3) baseline-aware selected primary action; (4) inline diagnostics and shared project selector; (5) bounded read-only native schedule status, unknown on ambiguity; (6) focused Qt/model tests and full suite.

Constraints: retain config compatibility, private WebDAV preparation/CAS/rollback, save-only with zero projects, explicit folder creation and confirmed first transfer. No engine transfer behavior changes. No commits, publication, or release in this implementation task.

Verification uses isolated CODEX_SYNC_HOME, PYTHONUTF8=1 and QT_QPA_PLATFORM=offscreen. Native query parsing is tested with synthetic Windows XML/Linux properties; it never infers status from the success of an install/remove command. Missing/unavailable task status stays unknown.

Final verification: `python -m unittest discover -s tests` → Ran 330 tests in 40.673s, OK (skipped=25). Focused regressions covered stage navigation without network/storage writes, 960×720 footer bounds, exact first-transfer paths, initialized save-only review, adaptive primary actions/busy state, shared diagnostic selection, inline launch failure, and reliable/unknown native scheduler states.

Review fix: schedule status is queried independently before project scanning, so an unreadable project cannot leave a previous known scheduler state displayed. Regression reproduced the fault before the fix and passed afterward.

# v0.6.1 (2026-10-29)

Корректирующий релиз после независимого аудита v0.6.

- Fixed: malformed JSON root handling (GUI + CLI).
- Fixed: initialized marker is validated instead of existing-file heuristic.
- Fixed: cross-GUI lost updates with OS file lock + compare-and-swap.
- Added: read-only local `plan` and explicit warning on existing WebDAV-writing dry-run.
- Fixed: systemd and Windows scheduler retain custom CODEX_SYNC_HOME.
- Added: background Qt filesystem scanning and one-pass conflict inventory.
- Added: per-run cooperative cancellation for external commands and elapsed timer.
- Preserved: existing projects, CLI commands, config version 3, security filters, WebDAV locking, jobs=1..3, backups, migration actions.

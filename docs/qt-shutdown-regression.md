# Qt shutdown regression

The Ubuntu installer test job sometimes aborted with `bool_dealloc` after all
122 assertions passed. Exit status was 134, not a successful test run.

The dependency range allowed CI to install PySide6/Shiboken 6.12.0 while local
testing used 6.8.3. An isolated Linux CPython 3.11.18 process reproduced the
problem without DevMesh: a plain `Signal(object)` connected to `Slot(object)`
lost one reference to `True` per emission. Direct and queued connections both
failed. Sixty iterations of six payloads reduced the True reference count from
526 to 166, followed by the same interpreter-finalization abort. A control loop
using QObject.blockSignals kept the counts stable.

The identical object-signal regression passes with PySide6/Shiboken 6.8.3. GUI
dependencies are therefore pinned to that tested pair on Windows and Ubuntu.
The native subprocess regression runs in every test matrix and native installer
job; it checks reference stability on pre-3.12 CPython and actual clean subprocess exit on every version, including
normal interpreter cleanup. It does not disable GC, force-exit the interpreter,
ignore return codes or hide failed test jobs. Future dependency updates must
pass this test on Python 3.11 as well as newer supported Python versions.

The first pinned-version Windows/Python 3.13 smoke run also exposed a scanner
cleanup race. A local Python 3.13.9 smoke loop reproduced the abort while
`_scan_complete` released the worker wrapper (and another loop failed on its
third launch). The `finished` notification can arrive before native thread-local
cleanup ends. `_scan_complete` now joins the thread before dropping either
wrapper or allowing the window to close, as required by the
[QThread completion contract](https://doc.qt.io/qt-6/qthread.html#finished).
The regression also launches the actual first-run window in ten fresh processes,
requiring the event loop and interpreter to exit normally each time.
An instrumented stress loop then reproduced a second race: the GUI blocked in
`_scan_received` while the worker's native thread was cleaning up. Deleting the
worker directly from its result signal allowed cleanup to overlap the GUI's
result handler. Worker deletion now follows `QThread.finished`, matching Qt's
documented worker-object pattern: the queued GUI result is handled before the
queued quit request, then the worker is deleted during thread shutdown. Timeout
failures retain child output and the smoke test dumps thread stacks after 20s.

No transfer, configuration, credentials or user-data behavior changes.

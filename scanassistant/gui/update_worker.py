"""Update check/apply off the main thread.

`updater.check_for_update()`/`apply_update()` shell out to `git`/`pip`
(network I/O, several seconds on a slow link): calling them from the Qt
thread would violate the "never blocked > 100 ms" budget, same reasoning
as `PreviewWorker`.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal

from scanassistant.gui.kept_thread import KeptThread
from scanassistant.updater import (
    UpdateApplyResult,
    UpdateCheckResult,
    apply_update,
    check_for_update,
    install_camera_dependencies,
)


class _CommandThread(KeptThread):
    """Runs `git` or `pip`: never cut, each command has its own time limit."""

    never_cut = True


class UpdateCheckWorker(_CommandThread):
    finished_check = Signal(object)  # UpdateCheckResult

    def __init__(self, app_dir: Path) -> None:
        super().__init__()
        self._app_dir = app_dir

    def run(self) -> None:
        result: UpdateCheckResult = check_for_update(self._app_dir)
        self.finished_check.emit(result)


class UpdateApplyWorker(_CommandThread):
    finished_apply = Signal(object)  # UpdateApplyResult

    def __init__(
        self, app_dir: Path, python_executable: str, *, discard_local_changes: bool = False
    ) -> None:
        super().__init__()
        self._app_dir = app_dir
        self._python_executable = python_executable
        self._discard_local_changes = discard_local_changes

    def run(self) -> None:
        result: UpdateApplyResult = apply_update(
            self._app_dir,
            self._python_executable,
            discard_local_changes=self._discard_local_changes,
        )
        self.finished_apply.emit(result)


class CameraDependencyInstallWorker(_CommandThread):
    finished_install = Signal(object)  # UpdateApplyResult

    def __init__(self, app_dir: Path, python_executable: str) -> None:
        super().__init__()
        self._app_dir = app_dir
        self._python_executable = python_executable

    def run(self) -> None:
        result: UpdateApplyResult = install_camera_dependencies(
            self._app_dir, self._python_executable
        )
        self.finished_install.emit(result)

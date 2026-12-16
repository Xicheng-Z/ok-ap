"""The home terminal's normal one-click seed inventory action."""

from datetime import datetime
from threading import Event

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from src.gui.farm_result_focus import return_to_farm_results
from src.tasks.farm.hut_navigation import NavigationError, navigate_to_warehouse
from src.tasks.farm.seed_categories import QUANTITY_LABELS
from src.tasks.farm.seed_coverage import IncompleteBackpack
from src.tasks.farm.warehouse_scan.preview_runtime import preview_provider


class WarehouseInventoryAction(QWidget):
    """Reuse the executor's private scan worker without exposing write or grant APIs."""

    def __init__(self, get_executor, parent=None):
        super().__init__(parent)
        self._executor = get_executor
        self._worker = self._pending = None
        self.start_button = QPushButton("扫描种子库存", self)
        self.stop_button = QPushButton("停止扫描", self)
        self.stop_button.hide()
        self.status = QLabel("", self)
        self.status.setWordWrap(True)
        self.result = QPlainTextEdit(self)
        self.result.setReadOnly(True)
        self.result.setMaximumHeight(150)
        self.result.hide()
        row = QHBoxLayout()
        row.addWidget(self.start_button)
        row.addWidget(self.stop_button)
        row.addWidget(self.status, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(row)
        layout.addWidget(self.result)
        self._watcher = QTimer(self)
        self._watcher.setInterval(80)
        self._watcher.timeout.connect(self._finish)
        self.start_button.clicked.connect(self._start)
        self.stop_button.clicked.connect(self.stop)

    @staticmethod
    def _new_task(executor):
        from ok import og

        from src.tasks.onetime.farm_warehouse_preview_task import FarmWarehousePreviewTask

        # Same injection and lifecycle as TaskManager.init_tasks. Keeping the
        # worker private preserves every user task's CLI index and schedule.
        task = FarmWarehousePreviewTask(executor=executor, app=og.app)
        task.after_init(executor=executor, scene=executor.scene)
        task.post_init()
        return task

    @staticmethod
    def _target(executor):
        import pywintypes
        import win32gui
        import win32process
        from ok.device.capture_methods.windows_graphics import WindowsGraphicsCaptureMethod

        from src.core.game_window import find_game_hwnd
        from src.interaction.child_session import is_child_session_window

        device = executor.device_manager
        window = getattr(device, "hwnd_window", None)
        method = getattr(device, "capture_method", None)
        hwnd = getattr(window, "hwnd", None)
        try:
            if (
                not hwnd
                or is_child_session_window(window)
                or not isinstance(method, WindowsGraphicsCaptureMethod)
                or method.hwnd_window is not window
                or not method.connected()
                or win32gui.IsIconic(hwnd)
                or find_game_hwnd(
                    {"exe": ["AzurPromilia.exe"], "hwnd_class": "UnityWndClass"}, timeout=0, preferred_hwnd=hwnd
                )
                != hwnd
            ):
                raise ValueError("请先连接本机国服游戏窗口（WGC），用于进入种子仓库。")
            return hwnd, id(method), win32process.GetWindowThreadProcessId(hwnd)[1]
        except pywintypes.error as exc:
            raise ValueError("Windows 无法确认游戏窗口，扫描未启动。") from exc

    def _start(self):
        executor = self._executor()
        if self._pending is not None:
            return
        if executor is None or executor.current_task or executor.current_job or executor.exclusive_owner:
            self.status.setText("请先连接本机游戏，或等待当前任务完成。")
            return
        try:
            target = self._target(executor)
            if self._worker is None or self._worker.executor is not executor:
                self._worker = self._new_task(executor)
        except (ValueError, OSError, RuntimeError) as exc:
            self.status.setText(str(exc) or "本机游戏窗口无法确认。")
            return
        except Exception:
            self.status.setText("扫描入口初始化失败。请确认游戏已连接后重试。")
            return
        task = self._worker
        task.scan_error = "扫描未开始。"
        token = Event()
        preview_provider.invalidate()
        self.result.hide()

        def current():
            job = executor.current_job
            if (
                token.is_set() or self._executor() is not executor or not executor.is_executor_thread()
                or job is None or job.owner is not token or job.cancel_requested
                or executor.current_task is not None or executor.exclusive_owner
                or executor.exit_event.is_set() or executor.blocked_by_pause() or self._target(executor) != target
            ):
                raise IncompleteBackpack("扫描期间窗口或任务发生变化，未记录库存。")

        def scan():
            current()
            navigate_to_warehouse(executor, token, target)
            current()
            task.requested_window = target
            task.run()
            current()
            return preview_provider.display_rows()

        try:
            job = executor.submit(scan, owner=token, name="自动扫描种子库存")
        except (ValueError, RuntimeError, OSError):
            self.status.setText("扫描无法排入任务队列。")
            return
        self._pending = executor, job, token, task
        self.status.setText("正在打开种子仓库并翻页扫描…")
        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.stop_button.show()
        self._watcher.start()
        self._finish()

    def stop(self):
        if self._pending is not None:
            executor, job, token, _ = self._pending
            token.set()
            if not job.future.done():
                executor.cancel_job(job)
            self.stop_button.setEnabled(False)

    def _finish(self):
        if self._pending is None:
            return
        executor, job, token, task = self._pending
        if not job.future.done() or executor.current_job is job:
            return
        self._pending = None
        self._watcher.stop()
        self.stop_button.hide()
        self.start_button.setEnabled(True)
        if token.is_set() or self._executor() is not executor:
            preview_provider.invalidate()
            self.status.setText("扫描已取消。")
            return
        try:
            rows = job.future.result()
        except (NavigationError, IncompleteBackpack, ValueError) as exc:
            preview_provider.invalidate()
            self.status.setText(str(exc))
        except Exception:
            preview_provider.invalidate()
            self.status.setText(task.scan_error or "扫描未完成。")
        else:
            self.status.setText(f"本次扫描 {datetime.now():%H:%M:%S}：{len(rows)} 个卡位")
            lines = []
            for kind, stars, count in rows:
                label = QUANTITY_LABELS.get(kind, "未知品类")
                rating = f"{stars} 星" if stars else "无星"
                lines.append(f"{label} · {rating} × {count}")
            self.result.setPlainText("\n".join(lines))
            self.result.show()
        return_to_farm_results(executor)

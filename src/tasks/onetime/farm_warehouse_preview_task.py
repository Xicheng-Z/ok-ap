"""One-time warehouse capture, initiated only by the seed presets tab."""

from types import SimpleNamespace

from src.core.base_game_task import BaseGameTask
from src.tasks.farm.seed_coverage import IncompleteBackpack
from src.tasks.farm.warehouse_scan.focus import confirm_task_foreground, make_focus_recovery
from src.tasks.farm.warehouse_scan.native_collect import collect_native
from src.tasks.farm.warehouse_scan.preview_runtime import preview_provider


class FarmWarehousePreviewTask(BaseGameTask):
    # The app's task dispatcher must not return to the game's main page.
    ensure_main_on_start = False
    manual_scroll = False
    needs_frame = False  # The task uses its own strictly timed framework capture.

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "扫描种子仓库（只读）"
        self.description = "自动扫描时可先进入种子仓库。手动翻仓请先打开仓库。不会取放种子。"

        self.visible = False
        self.support_schedule_task = False
        self.enable_after_start = False
        self.requested_window = self._scan_window = None
        self.inspect_grid_only = False
        self.scan_error = ""
        self.approval_grid = None

    def load_config(self):
        # A panel-only worker is not scheduled and has no persistent settings.
        self.config = {}

    def should_ensure_main_on_start(self):
        return False

    def run(self):

        from ok import TaskDisabledException

        from src.interaction.mouse import require_current_foreground

        # A saved task setting or a CLI task index is not a panel request.
        hwnd, self.requested_window = self.requested_window, None
        if not hwnd:
            raise TaskDisabledException()
        self._scan_window = hwnd
        try:
            with require_current_foreground():
                self._run_preview()
        finally:
            self._scan_window = None

    def _run_preview(self):
        import pywintypes
        from ok import TaskDisabledException

        from src.core.game_window import ManualCaptureError
        from src.interaction.mouse import InputFocusError

        self.scan_error = "只读扫描中断，请重新扫描"
        if self.exit_after_task or self.config.get("Exit After Task"):
            self.scan_error = "请先关闭任务结束后退出游戏选项"
            self.info_set("扫描停止", self.scan_error)
            raise TaskDisabledException()
        try:
            self._scan()
        except (IncompleteBackpack, InputFocusError, ManualCaptureError, OSError, pywintypes.error) as exc:
            preview_provider.invalidate()
            if isinstance(exc, (IncompleteBackpack, ManualCaptureError)):
                self.scan_error = str(exc)
            elif isinstance(exc, InputFocusError):
                self.scan_error = "前台或鼠标目标变化，已停止"
            elif isinstance(exc, PermissionError) or getattr(exc, "winerror", None) == 5:
                self.scan_error = (
                    "Windows 拒绝读取窗口或画面，手动翻仓已停止"
                    if self.manual_scroll
                    else "Windows 拒绝访问，自动翻仓已停止。可改选手动翻仓"
                )
            else:
                self.scan_error = "Windows 窗口或采集操作失败，已停止"
            self.info_set(
                "待播核对停止" if getattr(self, "inspect_grid_only", False) is True else "扫描停止", self.scan_error
            )
            raise TaskDisabledException() from exc
        if self.exit_after_task or self.config.get("Exit After Task"):
            preview_provider.invalidate()
            raise TaskDisabledException()
        self.scan_error = ""

    def _scan(self):
        port = FarmWarehousePreviewTask._bind(self)
        if getattr(self, "inspect_grid_only", False) is True:
            from src.tasks.farm.preset_operation import inspect_for_approval

            self.info_set("只读核对", "操作前检查待播格，不是整仓扫描")
            self.approval_grid = inspect_for_approval(self, port)
            return
        from ok import Logger

        log = Logger.get_logger(__name__)
        result = collect_native(
            self,
            preview_provider,
            recognize_digits=port.recognize,
            client=port.client,
            recover_edges=not port.manual,
            scan_permitted=port.current if not port.manual else None,
            capture_timed=port.capture,
            input_layer=port.mouse,
            binding_current=port.current,
            presentation_current=port.presentation_current,
            manual=port.manual,
            wait=port.wait,
            report_observation=lambda page: log.info(f"warehouse_page_quality {page}"),
            report_motion=log.info,
        )
        self.info_set("已读取卡位", result.confirmed_slots)

    def _bind(self, expected=None):
        manual = expected is None and self.manual_scroll
        if expected is None:
            preview_provider.invalidate()
        import psutil
        import win32gui
        import win32process
        from ok.device.capture_methods.windows_graphics import WindowsGraphicsCaptureMethod

        from src.core.game_window import ManualCaptureError, capture_manual_timed_frame
        from src.interaction import mouse
        from src.interaction.child_session import is_child_session_window
        from src.interaction.game_interaction import GameInteraction
        from src.patches.capture_timestamp_patch import install_capture_timestamp_patch

        def scan_wait(seconds):
            # Executor.sleep waits indefinitely when should_capture() is false.
            # Keep focus and frame polling cancellable even while the UI is in front.
            if self.executor.exit_event.wait(seconds) or self.paused or self.executor.blocked_by_pause():
                raise IncompleteBackpack("只读扫描已中止")
            self.executor.check_enabled(check_pause=False)

        wait = scan_wait
        device = self.executor.device_manager
        window = getattr(device, "hwnd_window", None)
        method = getattr(device, "capture_method", None)
        hwnd = getattr(window, "hwnd", 0)
        top = getattr(window, "top_hwnd", 0) or hwnd
        if (
            not hwnd
            or is_child_session_window(window)
            or not isinstance(method, WindowsGraphicsCaptureMethod)
            or not method.connected()
            or method.hwnd_window is not window
        ):
            raise IncompleteBackpack("只支持本机已连接的游戏窗口和 WGC 截图")

        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if expected is None and (hwnd, id(method), pid) != self._scan_window:
                raise IncompleteBackpack("已选择的游戏窗口发生变化")
            if not win32gui.IsWindowVisible(hwnd) or psutil.Process(pid).name().casefold() != "azurpromilia.exe":
                raise IncompleteBackpack("当前窗口不是已确认的游戏")
        except (psutil.AccessDenied, PermissionError) as exc:
            raise IncompleteBackpack("Windows 拒绝读取游戏进程，无法确认窗口，未扫描") from exc
        except (psutil.Error, OSError) as exc:
            raise IncompleteBackpack("无法读取本机游戏窗口") from exc

        from src.tasks.farm.warehouse_native_apply import same_integrity

        if expected is not None:
            if expected != (hwnd, id(method)) or not same_integrity(pid):
                raise IncompleteBackpack("原窗口或进程权限无法确认")
        elif not manual and not same_integrity(pid):
            raise IncompleteBackpack("自动翻仓无法确认与游戏权限相同，未移动鼠标。请改选手动翻仓")

        from src.tasks.farm.warehouse_scan.bound_capture import WarehouseViewport

        viewport = WarehouseViewport.bind(tuple(win32gui.GetClientRect(hwnd)[2:]))

        executor = self.executor
        job = executor.current_job
        bound_interaction = getattr(device, "interaction", None)

        def same_device_binding():
            return (
                self.executor is executor
                and executor.device_manager is device
                and not executor.exit_event.is_set()
                and method.connected()
                and (
                    manual
                    or (
                        isinstance(bound_interaction, GameInteraction)
                        and getattr(device, "interaction", None) is bound_interaction
                        and executor.interaction is bound_interaction
                        and executor.method is method
                        and bound_interaction.hwnd_window is window
                        and bound_interaction.hwnd == hwnd
                    )
                )
                and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
                and device.hwnd_window is window
                and device.capture_method is method
                and window.hwnd == hwnd
                and (window.top_hwnd or hwnd) == top
                and method.hwnd_window is window
                and bool(window.pos_valid)
                and bool(win32gui.IsWindow(hwnd))
                and bool(win32gui.IsWindowVisible(top))
                and not win32gui.IsIconic(top)
                and tuple(win32gui.GetClientRect(hwnd)[2:]) == viewport.size
            )

        def same_binding():
            return (
                job is not None
                and executor.current_job is job
                and not job.cancel_requested
                and executor.current_task is None
                and same_device_binding()
            )

        def presentation_current():
            return same_device_binding() and method.capture_hwnd == hwnd

        def request_focus(confirmed):
            # Standard permitted part of the framework's activation path.
            # Never send Alt, toggle topmost, change privileges, or restore other windows.
            try:
                win32gui.SetForegroundWindow(confirmed)
            except Exception:
                return False
            return True

        confirm_task_foreground(
            hwnd=hwnd,
            top=top,
            binding_current=same_binding,
            foreground=win32gui.GetForegroundWindow,
            request_focus=request_focus,
            wait=wait,
            manual=manual,
        )
        install_capture_timestamp_patch()
        engine = self.executor.ocr_lib()
        front = win32gui.GetForegroundWindow()
        if not same_binding() or front not in (hwnd, top):
            raise IncompleteBackpack("初始化期间游戏窗口已变化")

        def recognize(image):
            return engine.ocr(image, det=False, cls=False)[0] or ()

        # A single port is passed to the owner and every per-stack session.
        # Never activate from same_binding(), a frame read or an input callback.
        recover_focus = None
        if not manual and (expected is not None or not getattr(self, "inspect_grid_only", False)):
            executor = self.executor
            interaction = bound_interaction

            def can_activate():
                import win32api

                if (
                    self.executor is not executor
                    or not executor.is_executor_thread()
                    or executor.exit_event.is_set()
                    or executor.blocked_by_pause()
                    or self.paused
                    or executor.device_manager is not device
                    or executor.method is not method
                    or interaction is None
                    or executor.interaction is not interaction
                    or interaction.hwnd_window is not window
                    or interaction.hwnd != hwnd
                    or is_child_session_window(window)
                    or not same_integrity(pid)
                    or win32process.GetWindowThreadProcessId(top)[1] != pid
                    or not win32gui.IsWindowVisible(hwnd)
                ):
                    return False
                if (
                    job is None
                    or executor.current_job is not job
                    or job.cancel_requested
                    or executor.current_task is not None
                ):
                    return False
                if (
                    interaction._held_buttons
                    or interaction._pressed_keys
                    or interaction._pending_key_releases
                    or interaction._held_outputs
                ):
                    return False
                # Only an instantaneous all-released predicate. No hooks or key history.
                return not any(win32api.GetAsyncKeyState(vk) & 0x8000 for vk in range(1, 255))

            recover_focus = make_focus_recovery(
                hwnd=hwnd,
                top=top,
                front=front,
                binding_current=same_binding,
                foreground=win32gui.GetForegroundWindow,
                request_focus=request_focus,
                wait=wait,
                can_activate=can_activate,
            )

        client = SimpleNamespace(
            viewport=viewport,
            is_window=win32gui.IsWindow,
            is_minimized=win32gui.IsIconic,
            client_size=lambda handle: tuple(win32gui.GetClientRect(handle)[2:]),
            foreground_handle=win32gui.GetForegroundWindow,
            recover_focus=recover_focus,
        )

        def capture_bound(reader_device):
            frame, stamp = capture_manual_timed_frame(reader_device)
            if not same_binding() or method.capture_hwnd != hwnd:
                raise ManualCaptureError("截图时游戏窗口或采集对象已变化。")
            return frame, stamp

        return SimpleNamespace(
            recognize=recognize,
            client=client,
            capture=viewport.capture(capture_bound),
            mouse=None if manual else mouse,
            manual=manual,
            current=same_binding,
            presentation_current=presentation_current,
            engine=engine,
            wait=wait,
            front=front,
            binding=(hwnd, id(method)),
            recover_focus=recover_focus,
        )

"""Native scope, time and subtraction-only input for standalone clearance."""

from time import perf_counter

from .pending_batch_readonly import observe_batch_grid
from .seed_coverage import IncompleteBackpack
from .warehouse_pending import confirm_pending_grid, read_pending_pair
from .warehouse_pending_reader import WarehousePendingReader
from .warehouse_role import read_role
from .warehouse_scan.bound_capture import FrameBoundary, WarehouseViewport
from .warehouse_scan.window_preview import WindowScope


class WithdrawalBeforeFence(IncompleteBackpack):
    """An already-dispatched subtraction received an earlier capture."""


class WithdrawalSession:
    def __init__(self, task, port, request, authorized, *, clock=perf_counter):
        self.task, self.port, self.request = task, port, request
        self.viewport = getattr(port.client, "viewport", WarehouseViewport())
        self.clock, self.authorized = clock, authorized
        self.scope = WindowScope(request.intent.scope, "种子仓库")
        self.reader = WarehousePendingReader("assets/templates", task.ocr, port.recognize, confirm_role=self.verify_role)
        self.reader.pending_feature = getattr(task, "find_feature", None)
        self.reader.resampled_badges = self.viewport.size != (1920, 1080)
        self.boundary = FrameBoundary.for_warehouse(
            task.executor.device_manager, lambda: self.scope if self.ready() else None, port.capture, self.reader
        )
        self.latest = None

    def ready(self):
        return (
            self.port.binding == self.scope.binding
            and self.port.current()
            and self.port.client.foreground_handle() == self.port.front
            and self.authorized() is True
        )

    def restore_for_read(self):
        """Explicit boundary only. Never used inside a click, drag or focus predicate."""
        if self.ready():
            return False
        recover = getattr(self.port, "recover_focus", None)
        if (
            getattr(self.request.intent, "operation_mode", None) not in ("default", "clear")
            or not callable(recover)
            or self.port.binding != self.scope.binding
            or not self.authorized()
            or not self.port.current()
            or self.port.client.foreground_handle() == self.port.front
        ):
            raise IncompleteBackpack("原窗口或授权变化，不能恢复前台")
        start = self.clock()
        fence = recover(self.authorized)
        if type(fence) not in (int, float) or not start <= fence <= self.clock() or not self.ready():
            raise IncompleteBackpack("未恢复原游戏窗口")
        # Never reuse a stale frame or a previously measured minus target.
        self.latest = None
        wait = getattr(self.port, "wait", self.task.sleep)
        for _ in range(2):
            wait(0.08)
            frame = self.take()
            if (
                frame.scope.binding is not self.scope.binding
                or frame.stamp <= fence
                or not 0 <= self.clock() - frame.stamp <= 0.8
                or not self.reader.is_warehouse(frame.snapshot)
                or not self.verify_role(frame.snapshot)
                or not self.ready()
            ):
                raise IncompleteBackpack("切回后未确认原仓库及角色")
            fence = frame.stamp
        from ok import Logger

        Logger.get_logger(__name__).info("warehouse_focus_restored role=verified fresh_pair=True")
        return True

    def verify_role(self, frame):
        return read_role(frame, self.port.recognize) == self.request.role

    def take(self):
        self.latest = self.boundary.capture()
        return self.latest

    def grid(self, newer_than, *, allow_head=False, frames_out=None, grids_out=None, withdrawal_read=False):
        """Passive post-minus readback; preserve the original incomplete-row evidence."""
        if not (withdrawal_read and allow_head and frames_out is not None and grids_out is not None):
            raise IncompleteBackpack("撤回读回缺少双帧记录")
        if not self.ready():
            self.restore_for_read()
            if self.latest is None:
                raise IncompleteBackpack("恢复后未取得新画面")
            newer_than = max(newer_than, round(self.latest.stamp * 10_000_000))

        def capture():
            snap = self.take()
            frames_out.append(snap)
            if (
                len(frames_out) == 1
                and self.ready()
                and snap.scope.binding is self.scope.binding
                and type(snap.stamp) in (int, float)
                and 0 <= self.clock() - snap.stamp <= 0.8
                and round(snap.stamp * 10_000_000) <= newer_than
            ):
                raise WithdrawalBeforeFence("撤回后取到派发前旧帧")
            return snap

        def observe_role(snap):
            if not self.verify_role(snap.snapshot):
                raise IncompleteBackpack("等待期间角色发生变化")

        first, last = read_pending_pair(
            capture, reader=self.reader, recognize=self.port.recognize,
            same_scope=lambda: self.scope.binding if self.ready() else None,
            clock=self.clock, wait=getattr(self.port, "wait", self.task.sleep),
            observe_role=observe_role, allow_head=True,
        )
        if round(first[1] * 10_000_000) <= newer_than or not self.ready():
            raise IncompleteBackpack("待播格没有更新")
        pending = confirm_pending_grid(last[2], last[2])
        grids_out.extend((confirm_pending_grid(first[2], first[2]), pending))
        return pending

    def observe_batch_pending(self, after_tick, *, frames_out=None):
        """Reuse this session's WGC frames; no game input or stock scan."""
        return observe_batch_grid(
            self.boundary,
            reader=self.reader,
            recognize=self.port.recognize,
            read_role=lambda frame: read_role(frame, self.port.recognize),
            expected_role=self.request.role,
            same_scope=lambda: self.scope.binding if self.ready() else None,
            after_tick=after_tick,
            clock=self.clock,
            wait=self.task.sleep,
            frames_out=frames_out,
        )

    def fresh(self):
        return (
            self.latest is not None
            and self.ready()
            and self.task.executor.device_manager.capture_method.frame_timestamp == self.latest.stamp
            and 0 <= self.clock() - self.latest.stamp <= 0.8
        )

    def click(self, x, y, *, before_dispatch=None, **kwargs):
        import win32api
        import win32gui

        if kwargs.get("name") != "seed_batch_unload_once" or not self.fresh():
            return False
        hwnd = self.scope.binding[0]
        point = self.viewport.point(x, y)
        method = self.task.executor.device_manager.capture_method
        screen = win32gui.ClientToScreen(hwnd, point)
        if (
            method.get_abs_cords(*point) != screen
            or win32gui.WindowFromPoint(screen) != hwnd
            or win32api.GetAsyncKeyState(1) & 0x8000
            or not self.fresh()
        ):
            return False
        # Executor.sleep can wait indefinitely for the foreground. Keep
        # the original delay after mouse-up, but let the next read recover.
        wait = getattr(self.port, "wait", None)
        delay = kwargs.get("after_sleep", 0)
        if before_dispatch is not None:
            before_dispatch()
        if (
            not callable(wait)
            or delay <= 0
            or getattr(self.request.intent, "operation_mode", None) not in ("default", "clear")
        ):
            return self.task.click(*self.viewport.point(x, y), **kwargs)
        kwargs["after_sleep"] = 0
        sent = self.task.click(*self.viewport.point(x, y), **kwargs)
        if sent is True:
            wait(delay)
        return sent

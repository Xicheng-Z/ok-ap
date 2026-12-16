"""Navigate the native client to the warehouse; never scan or change seeds."""

from dataclasses import dataclass
from math import isfinite
from time import perf_counter

from ok import Logger

from src.core.base_game_task import BaseGameTask
from src.data.feature_list import FeatureList
from src.data.page import (
    page_claim_popup, page_home, page_home_farm_hut, page_home_seed_storage, page_login,
    page_main, page_menu, page_small_month_card,
)
from src.tasks.farm.warehouse_gate import is_warehouse
from src.tasks.farm.warehouse_scan.bound_capture import WarehouseViewport

logger = Logger.get_logger(__name__)

CHAIN = (page_main, page_menu, page_home)
NAMES = ("主界面", "菜单", "家园中枢", "耕作小屋", "种子仓库")
WAREHOUSE = len(NAMES) - 1
HUT_TITLE = (83, 170, 269, 228)
HUT_LABEL = (1530, 1001, 1632, 1043)
FRAME_AGE = 0.8
PAIR_GAP = 1.0


class NavigationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Observation:
    page: int
    point: tuple[int, int] | None = None


@dataclass(frozen=True)
class Result:
    actions: int
    final: str = "已确认种子仓库。只导航，未扫仓或取放。"


def _require(guard):
    if not guard():
        raise NavigationError("本次导航已取消，或游戏窗口、前台绑定已变化。")


def _same(a, b, tolerance):
    if a.page != b.page:
        return False
    if a.point is None or b.point is None:
        return a.point == b.point
    return max(abs(x - y) for x, y in zip(a.point, b.point, strict=True)) <= tolerance


def confirm_once(recognize, capture, guard, wait, send, *, clock=perf_counter, tolerance=5, timeout=32):
    """Only two genuinely new, matching observations may authorize the next navigation edge."""
    limit = clock() + timeout
    last_stamp = -1.0
    fence = -1.0
    expected = None
    previous = None
    actions = 0
    while clock() < limit:
        _require(guard)
        frame, stamp = capture()
        now = clock()
        usable = (
            frame is not None
            and isinstance(stamp, (int, float))
            and isfinite(stamp)
            and max(last_stamp, fence) < stamp
            and 0 <= now - stamp <= FRAME_AGE
        )
        if usable:
            last_stamp = stamp
            state = recognize(frame)
            _require(guard)
            now = clock()
            if state is None or (expected is not None and state.page != expected) or now - stamp > FRAME_AGE:
                previous = None
            elif previous is not None and stamp - previous[1] <= PAIR_GAP and _same(previous[0], state, tolerance):
                if state.page == WAREHOUSE:
                    return Result(actions)
                if not 0 <= state.page < WAREHOUSE or actions >= WAREHOUSE or now >= limit:
                    break
                _require(guard)
                dispatch = clock()
                if not 0 <= dispatch - stamp <= FRAME_AGE or dispatch >= limit:
                    previous = None
                    continue
                # Anchor the next phase after dispatch. Never repeat the edge when its effect is unclear.
                if send(state) is not True:
                    raise NavigationError("导航动作未确认，停止且不重试。")
                actions += 1
                fence = clock()
                expected = state.page + 1
                previous = None
            else:
                previous = (state, stamp)
        if wait(0.08):
            break
    target = NAMES[expected] if expected is not None else "当前页面"
    raise NavigationError("未能确认" + target + "。停止且不重试；可手动进入种子管理。")


class HutNavigationTask(BaseGameTask):
    # Private, explicitly dispatched worker, not registered as a normal task.
    ensure_main_on_start = False

    def load_config(self):
        self.config = {}

    def recognize(self, frame, view):
        if self.is_loading_screen(frame):
            return None
        if any(self._ui_page_appear_in_frame(p, frame) for p in (page_login, page_small_month_card, page_claim_popup)):
            raise NavigationError("检测到登录、领取或其他弹窗，不会继续。")
        canonical, _ = view.capture(lambda _device: (frame, 0))(None)
        in_storage = self._ui_page_appear_in_frame(page_home_seed_storage, frame)
        if in_storage:
            return Observation(WAREHOUSE) if is_warehouse(self.ocr, canonical) else None

        # The three canonical home features are already maintained by HomeDailyTask.
        # Match them in this exact captured frame; never call the routine that adds all seeds.
        pages = (*CHAIN, page_home_farm_hut)
        recognized = [i for i, page in enumerate(pages) if self._ui_page_appear_in_frame(page, frame)]
        if len(recognized) != 1:
            return None
        page = recognized[0]
        if page < 2:
            return Observation(page)
        feature = FeatureList.home_farm_hut if page == 2 else FeatureList.home_seed_manage
        boxes = self.find_feature(feature, frame=frame, limit=2) or ()
        if len(boxes) != 1:
            return None
        return Observation(page, tuple(int(value) for value in boxes[0].center()))

    def dispatch(self, state):
        if state.page in (0, 1) and state.point is None:
            return CHAIN[state.page].links[CHAIN[state.page + 1]](self)
        if state.page in (2, 3) and state.point is not None:
            name = ("seed_open_farming_hut", "seed_open_management")[state.page - 2]
            return self.click(*state.point, interval=0, name=name)
        return False


def navigate_to_warehouse(executor, owner, expected):
    """Do not start the game, use keys outside registered edges, scan inventory or repeat a dispatch."""
    import win32api
    import win32gui
    import win32process
    from ok import og
    from ok.device.capture_methods.windows_graphics import WindowsGraphicsCaptureMethod

    from src.core.game_window import ManualCaptureError, capture_manual_timed_frame, find_game_hwnd
    from src.interaction.child_session import is_child_session_window
    from src.interaction.game_interaction import GameInteraction
    from src.interaction.mouse import require_current_foreground
    from src.patches.capture_timestamp_patch import install_capture_timestamp_patch
    from src.tasks.farm.warehouse_process_integrity import same_integrity

    device = executor.device_manager
    job = executor.current_job
    win = getattr(device, "hwnd_window", None)
    method = getattr(device, "capture_method", None)
    native = getattr(device, "interaction", None)
    hwnd, method_id, pid = expected
    top = getattr(win, "top_hwnd", 0) or hwnd
    if (
        win is None
        or is_child_session_window(win)
        or not isinstance(method, WindowsGraphicsCaptureMethod)
        or not isinstance(native, GameInteraction)
        or id(method) != method_id
        or not same_integrity(pid)
        or find_game_hwnd({"exe": ["AzurPromilia.exe"], "hwnd_class": "UnityWndClass"}, timeout=0, preferred_hwnd=hwnd)
        != hwnd
    ):
        raise NavigationError("未确认本机国服 WGC 窗口或权限不一致。")
    view = WarehouseViewport.bind(tuple(win32gui.GetClientRect(hwnd)[2:]))

    def guard(front=True):
        return (
            job is not None
            and executor.is_executor_thread()
            and executor.current_job is job
            and job.owner is owner
            and not job.cancel_requested
            and not owner.is_set()
            and not executor.exit_event.is_set()
            and executor.current_task is None
            and not executor.exclusive_owner
            and device is executor.device_manager
            and device.hwnd_window is win
            and win.hwnd == hwnd
            and bool(getattr(win, "pos_valid", False))
            and (win.top_hwnd or hwnd) == top
            and device.capture_method is method
            and executor.method is method
            and method.hwnd_window is win
            and method.connected()
            and device.interaction is native
            and executor.interaction is native
            and native.hwnd_window is win
            and native.hwnd == hwnd
            and native.capture is method
            and win32gui.IsWindowVisible(top)
            and not win32gui.IsIconic(top)
            and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
            and win32process.GetWindowThreadProcessId(top)[1] == pid
            and tuple(win32gui.GetClientRect(hwnd)[2:]) == view.size
            and (not front or win32gui.GetForegroundWindow() == top)
        )

    _require(lambda: guard(False))
    if win32gui.GetForegroundWindow() != top:
        # One ordinary foreground request, for the original confirmed HWND only.
        # No forced activation, cursor motion, key tricks, retries or privilege changes.
        from contextlib import suppress

        import pywintypes

        with suppress(OSError, pywintypes.error):
            _require(lambda: guard(False))
            win32gui.SetForegroundWindow(top)
    until = perf_counter() + 8
    while guard(False) and win32gui.GetForegroundWindow() != top and perf_counter() < until:
        if owner.wait(0.05):
            break
    _require(guard)
    install_capture_timestamp_patch()

    def capture():
        _require(guard)
        try:
            frame, stamp = capture_manual_timed_frame(device)
        except ManualCaptureError:
            _require(guard)
            return None, -1.0
        _require(guard)
        if (
            method.capture_hwnd != hwnd
            or frame.shape != (view.size[1], view.size[0], 3)
            or (method.width, method.height) != view.size
        ):
            raise NavigationError("采集对象、窗口尺寸或画面尺寸变化，已停止。")
        return frame, stamp

    task = HutNavigationTask(executor=executor, app=og.app)
    task.after_init(executor=executor, scene=executor.scene)
    task.post_init()

    def send(state):
        _require(guard)
        if any(win32api.GetAsyncKeyState(vk) & 0x8000 for vk in range(1, 255)):
            raise NavigationError("检测到按下的按键或鼠标，未继续点击。")
        _require(guard)
        logger.info(f"hut_navigation edge={state.page}->{state.page + 1} point={state.point}")
        return task.dispatch(state)

    with require_current_foreground():
        result = confirm_once(
            lambda frame: task.recognize(frame, view),
            capture,
            guard,
            owner.wait,
            send,
            tolerance=5 * view.size[0] / 1920,
        )
    logger.info(f"hut_navigation status=warehouse_verified actions={result.actions}")
    return result

"""Read-only frame handoff for the old scanner; no input or production registration."""

from dataclasses import dataclass
from math import isfinite

import numpy as np

from src.tasks.farm.seed_coverage import IncompleteBackpack
from src.tasks.farm.seed_coverage_diagnostics import note

from .reader_bridge import PageRead
from .scanner_preview import collect_preview
from .seed_swipe_scan import Observation
from .window_preview import WindowScope


@dataclass(frozen=True)
class WarehouseViewport:
    """The sole WGC → calibrated frame and logical → client input boundary."""

    size: tuple = (1920, 1080)

    @classmethod
    def bind(cls, size):
        from src.config import config

        spec = config["supported_resolution"]
        w, h = size
        x, y = map(int, spec["ratio"].split(":"))
        minimum = spec["min_size"]
        # Match TaskExecutor.check_frame_and_resolution; never resize the game.
        if (
            type(w) is not int
            or type(h) is not int
            or w < minimum[0]
            or h < minimum[1]
            or x * 9 != y * 16
            or abs(w / h - x / y) > 0.01 * (x / y)
        ):
            raise IncompleteBackpack("请将符合 OK-AP 分辨率的游戏种子仓库置于前台（16:9，至少 1080p）")
        return cls((w, h))

    def capture(self, timed):
        import cv2

        w, h = self.size

        def read(device):
            frame, stamp = timed(device)
            if not isinstance(frame, np.ndarray) or frame.dtype != np.uint8 or frame.shape != (h, w, 3):
                raise IncompleteBackpack("原生画面与游戏客户区大小不一致")
            # WGC already removes the non-client title and frame. Never guess
            # another inset for a letterboxed / pillarboxed viewport.
            margin = max(2, round(w / 1920 * 6))
            if (not frame[margin].any() and not frame[-1 - margin].any()) or (
                not frame[:, margin].any() and not frame[:, -1 - margin].any()
            ):
                raise IncompleteBackpack("画面存在黑边或未显示游戏，未执行操作")
            if self.size != (1920, 1080):
                # Like warehouse_art.warehouse_box: controls scale by width
                # and are centred vertically, including slight ratio rounding.
                if h * 16 == w * 9:
                    # Preserve counters in 10px badges at fractional scales.
                    frame = cv2.resize(frame, (1920, 1080), interpolation=cv2.INTER_CUBIC)
                else:
                    # One inverse of point(); rounding the scaled height first
                    # would shift tiny +/- templates by half a pixel at 1936x1080.
                    factor = 1920 / w
                    matrix = np.array([[factor, 0, 0], [0, factor, 540 - h * factor / 2]], dtype=np.float32)
                    frame = cv2.warpAffine(frame, matrix, (1920, 1080), flags=cv2.INTER_CUBIC)
            return frame, stamp

        return read

    def point(self, x, y):
        w, h = self.size
        if not (0 <= x < 1920 and 0 <= y < 1080):
            raise IncompleteBackpack("目标不在仓库画面内")
        client = round(x * w / 1920), round((y - 540) * w / 1920 + h / 2)
        if not (0 <= client[0] < w and 0 <= client[1] < h):
            raise IncompleteBackpack("目标不在游戏客户区内")
        return client

    def layout_for_focus(self, layout):
        from dataclasses import replace

        if self.size == (1920, 1080) or layout.quantity_box is None:
            return layout
        left_px, t, r, b = layout.quantity_box
        return replace(layout, quantity_box=(*self.point(left_px, t), *self.point(r, b)))

    def swipe(self, move, mouse):
        if self.size == (1920, 1080):
            return move, mouse
        from types import SimpleNamespace

        return (lambda x, y: move(*self.point(x, y))), SimpleNamespace(
            click_down=lambda hwnd, x, y, **kw: mouse.click_down(hwnd, *self.point(x, y), **kw),
            click_up=mouse.click_up,
            smooth_drag=lambda hwnd, a, b, **kw: mouse.smooth_drag(hwnd, self.point(*a), self.point(*b), **kw),
        )


@dataclass(frozen=True, eq=False)
class _Capture:
    snapshot: np.ndarray
    stamp: float
    scope: WindowScope


class FrameBoundary:
    """Only the trusted capture hook can issue frames; decoders see a frozen copy."""

    def __init__(self, device, current_scope, capture_timed, page_is_warehouse, decode, *, publication_check=None):
        self._device = device
        self._scope_reader = current_scope
        self._scope = current_scope()
        if not isinstance(self._scope, WindowScope) or self._scope.binding is None or not self._scope.hut:
            raise IncompleteBackpack("没有确认仓库窗口")
        self._capture = capture_timed  # production intent: capture_manual_timed_frame, never a file input
        self._warehouse = page_is_warehouse
        self._decode = decode
        self._publication_check = publication_check
        self._session = object()
        self._last_stamp = None
        self._issued = self._staged = None

    @classmethod
    def for_warehouse(cls, device, current_scope, capture_timed, reader):
        return cls(device, current_scope, capture_timed, reader.is_warehouse, reader.decode_confirmed)

    def _check_scope(self):
        s = self._scope_reader()
        if not isinstance(s, WindowScope) or s.binding is not self._scope.binding or s.hut != self._scope.hut:
            self._issued = self._staged = None
            raise IncompleteBackpack("采集窗口或仓库已改变")

    def capture(self):
        self._check_scope()
        img, stamp = self._capture(self._device)
        if (
            not isinstance(img, np.ndarray)
            or img.dtype != np.uint8
            or img.shape != (1080, 1920, 3)
            or type(stamp) not in (int, float)
            or not isfinite(stamp)
            or stamp < 0
            or (self._last_stamp is not None and stamp <= self._last_stamp)
        ):
            self._issued = self._staged = None
            raise IncompleteBackpack("不是新的原生帧")
        pixels = np.frombuffer(img.tobytes(), dtype=np.uint8).reshape(img.shape)
        self._check_scope()
        self._last_stamp = stamp
        self._staged = None
        self._issued = _Capture(pixels, stamp, self._scope)
        return self._issued

    def observation(self, old, final_frame):
        self._check_scope()
        if final_frame is not self._issued or self._issued is None or self._staged is not None:
            raise IncompleteBackpack("不是该步骤最后一张原生帧")
        img = final_frame.snapshot
        if self._warehouse(img) is not True:
            raise IncompleteBackpack("同一帧未确认仓库")
        rows = tuple(self._decode(img))
        self._check_scope()
        if final_frame is not self._issued:
            raise IncompleteBackpack("读取期间原生帧已更换")
        self._staged = PageRead(final_frame.scope, self._session, final_frame.stamp, rows)
        cards = self._staged.cards()
        shift = getattr(old, "terminal_shift", None)
        if shift is not None and old.after != cards:
            raise IncompleteBackpack("右端复核卡位或身份与同帧读数不符")
        return Observation(old.status, old.dx, old.before, cards, old.edge, final_frame.stamp, final_frame, shift)

    def read(self, event, ticket):
        self._check_scope()
        if self._staged is None or event.frame_ref is not self._issued or self._issued is None:
            raise IncompleteBackpack("同一时刻不能代替同一帧")
        result = self._staged.bind(event, session=self._session, bridge_ticket=ticket)
        if self._publication_check is not None:
            self._publication_check(self._issued.snapshot)
            self._check_scope()
        self._issued = self._staged = None  # No reuse during later request.
        return result


def collect_frame_bound(
    lab,
    boundary,
    timed_attempt,
    *,
    clock,
    budget=22,
    retry_short=None,
    recover_edges=False,
    timeout_seconds=85,
    on_retry=None,
    coverage_trace=None,
):
    """Use the old scan and bridge. timed_attempt yields old motion status and exact final frame."""

    def attempt(index, direction):
        motion, frame = timed_attempt(index, direction, boundary.capture)
        if coverage_trace is not None:
            note(coverage_trace.motion, index, direction=direction, observation=motion)
        if direction == "right" and motion.edge != "start":
            # Homing cannot contribute inventory. Its verified motion does not
            # need badge recognition, nor can it supply a first/terminal page.
            return motion
        return boundary.observation(motion, frame)

    return collect_preview(
        lab,
        attempt,
        boundary.read,
        clock=clock,
        budget=budget,
        retry_short=retry_short,
        recover_edges=recover_edges,
        timeout_seconds=timeout_seconds,
        on_retry=on_retry,
        coverage_trace=coverage_trace,
    )

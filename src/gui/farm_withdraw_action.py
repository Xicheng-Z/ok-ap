"""Existing preset tab's one-click pending clearance, with no modal."""

from threading import Event
from time import perf_counter
from uuid import uuid4
from weakref import ref

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget
from shiboken6 import isValid

from src.tasks.farm.seed_coverage import IncompleteBackpack


def _result_focus_origin(executor, target):
    """Keep the originally validated game connection for returning focus only."""
    try:
        device = getattr(executor, "device_manager", None)
        window = getattr(device, "hwnd_window", None)
        capture = getattr(device, "capture_method", None)
        hwnd = getattr(window, "hwnd", None)
        if capture is not None and (hwnd, id(capture)) == target[:2]:
            return device, window, capture, hwnd, getattr(window, "top_hwnd", None)
    except Exception:
        pass
    return None


def _return_focus(executor, owner, origin):
    from src.gui.farm_result_focus import return_to_farm_results

    if origin is None:
        return
    device, window, capture, hwnd, root = origin

    def still_idle():
        action = owner()
        current = getattr(executor, "device_manager", None)
        return (
            action is not None and isValid(action) and action._executor() is executor and action._token is None
            and current is device and getattr(current, "hwnd_window", None) is window
            and getattr(current, "capture_method", None) is capture and getattr(window, "hwnd", None) == hwnd
            and getattr(window, "top_hwnd", None) == root and action._free(executor)
        )

    # A queued result is still displayed when another job runs; the one Qt
    # activation callback checks again in case a new owner starts meanwhile.
    try:
        if still_idle():
            return_to_farm_results(executor, still_idle=still_idle)
    except Exception:
        pass


class FarmWithdrawAction(QWidget):
    def __init__(self, get_executor, parent=None, *, apply_action=None):
        super().__init__(parent)
        self._executor = get_executor
        self._apply = apply_action
        self._applying = False
        self._job = self._token = self._worker = None
        self._focus_origin = None
        self.clear_button = QPushButton("全部撤回", self)
        self.clear_button.setAutoDefault(False)
        self.stop_button = QPushButton("停止撤回", self)
        self.stop_button.hide()
        self.notice = QLabel(
            "点击后先核对当前角色，再清空待播格。不动正在生长的作物，不扫仓或回填；"
            "已清空的格子不会因停止而恢复。", self,
        )
        self.status = QLabel("", self)
        labels = QVBoxLayout()
        labels.setContentsMargins(0, 0, 0, 0)
        for label in (self.notice, self.status):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            labels.addWidget(label)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.clear_button)
        self.apply_button = None
        if apply_action is not None:
            self.apply_button = QPushButton("按预设开始", self)
            self.apply_button.setAutoDefault(False)
            self.apply_button.setToolTip("按所选已保存预设撤回全部待播、扫仓、再回填。不动正在生长的作物。")
            self.apply_button.clicked.connect(self._begin_apply)
            layout.addWidget(self.apply_button)
            self.notice.setText(
                "全部撤回：只清空待播格，不扫仓或回填。按预设开始：撤回待播、扫仓、再回填。"
                "两者都不动已种作物，停止不会撤销已完成的操作。"
            )
        layout.addWidget(self.stop_button)
        layout.addLayout(labels, 1)
        self._timer = QTimer(self)
        self._timer.setInterval(80)
        self._timer.timeout.connect(self._settle)
        self.clear_button.clicked.connect(self._begin)
        self.stop_button.clicked.connect(self.stop)
        action = ref(self)

        def on_close(*_):
            instance = action()
            if instance is not None:
                instance._cancel()

        self.destroyed.connect(on_close)
        if parent is not None:
            parent.destroyed.connect(on_close)

    def closeEvent(self, event):
        self._cancel()
        super().closeEvent(event)

    @staticmethod
    def _target(executor):
        from src.gui.warehouse_inventory_action import WarehouseInventoryAction

        return WarehouseInventoryAction._target(executor)

    @staticmethod
    def _new_task(executor):
        from src.gui.warehouse_inventory_action import WarehouseInventoryAction

        return WarehouseInventoryAction._new_task(executor)

    @staticmethod
    def _free(executor):
        return (
            executor is not None and executor.current_task is None and executor.current_job is None
            and not executor.exclusive_owner and not executor.exit_event.is_set()
            and not executor.blocked_by_pause()
        )

    def _active(self, executor, task, token, owner):
        job = executor.current_job
        return (
            self._token is token and not token.is_set() and self._executor() is executor
            and task.executor is executor and executor.is_executor_thread()
            and executor.current_task is None and job is not None and job.owner is owner
            and not job.cancel_requested and not executor.exclusive_owner
            and not executor.exit_event.is_set() and not executor.blocked_by_pause()
            and not task.exit_after_task and not task.config.get("Exit After Task")
        )

    def _submit(self, executor, owner, name, work, finished):
        job = executor.submit(work, owner=owner, name=name)
        self._job = executor, job, finished
        self._timer.start()
        self._settle()

    def _settle(self):
        if self._job is None:
            return
        executor, job, finished = self._job
        if not job.future.done() or executor.current_job is job:
            return
        self._job = None
        self._timer.stop()
        finished(job.future)

    def _finish(self, message, *, refocus=None):
        origin, self._focus_origin = self._focus_origin, None
        if self._token is not None:
            self._token.set()
        self._job = self._token = None
        self._timer.stop()
        self.clear_button.setEnabled(True)
        if self.apply_button is not None:
            self.apply_button.setEnabled(True)
        if self._applying:
            self._applying = False
            self._apply.panel.setEnabled(True)
        self.stop_button.hide()
        self.status.setText(message)
        if refocus is not None:
            _return_focus(refocus, ref(self), origin)

    def _cancel(self):
        if self._token is not None:
            self._token.set()
        if self._job is not None:
            executor, job, _ = self._job
            if not job.future.done():
                executor.cancel_job(job)

    def stop(self):
        self.stop_button.setEnabled(False)
        self._cancel()

    def cancel_apply_on_selection_change(self, *_):
        if self._applying:
            self._cancel()

    def _begin_apply(self):
        from src.gui.farm_preset_apply_selection import PresetSelectionRejected

        if self._apply is None or self._token is not None or not self._apply.panel.isEnabled():
            return
        try:
            selection = self._apply.selected()
        except PresetSelectionRejected as exc:
            self.status.setText(str(exc))
            return
        except (ValueError, RuntimeError, OSError, KeyError, TypeError):
            self.status.setText("预设归属无法确认，未开始。")
            return
        self._begin(selection=selection)

    def _begin(self, *, selection=None):
        if self._token is not None:
            return
        executor = self._executor()
        if not self._free(executor):
            self.status.setText("请先连接本机游戏，或等当前任务完成。")
            return
        try:
            target = self._target(executor)
            if self._worker is None or self._worker.executor is not executor:
                self._worker = self._new_task(executor)
        except Exception:
            self.status.setText("未确认当前游戏窗口，未撤回。")
            return
        task = self._worker
        self._focus_origin = _result_focus_origin(executor, target)
        token = self._token = Event()
        self.clear_button.setEnabled(False)
        if self.apply_button is not None:
            self.apply_button.setEnabled(False)
        self._applying = selection is not None
        if self._applying:
            self._apply.panel.setEnabled(False)
        self.stop_button.setText("停止本轮" if self._applying else "停止撤回")
        self.stop_button.setEnabled(True)
        self.stop_button.show()
        self.status.setText(
            "正在核对当前角色、待播格及已保存预设。" if self._applying
            else "正在只读核对待播格；核对通过后自动撤回。"
        )

        def read_offer():
            from src.interaction.mouse import require_current_foreground
            from src.tasks.farm.hut_navigation import navigate_to_warehouse
            from src.tasks.farm.pending_withdraw_approval import inspect_for_approval

            active = lambda: self._active(executor, task, token, token)
            if not active() or self._target(executor) != target:
                raise IncompleteBackpack("窗口或任务已变化，未撤回。")
            with require_current_foreground():
                navigate_to_warehouse(executor, token, target)
                if not active() or self._target(executor) != target:
                    raise IncompleteBackpack("核对期间窗口已变化，未撤回。")
                return inspect_for_approval(task, task._bind(expected=target[:2]))

        try:
            def continue_action(future):
                if selection is None:
                    self._continue_clear(future, executor, task, target, token)
                else:
                    self._continue_apply(future, executor, task, target, token, selection)

            self._submit(executor, token, "核对待播种子", read_offer, continue_action)
        except Exception:
            self._finish("待播格核对未入队，未撤回。")

    def _continue_clear(self, future, executor, task, target, token):
        from src.tasks.farm.hut_navigation import NavigationError
        from src.tasks.farm.pending_batch_native import BatchWithdrawGrant
        from src.tasks.farm.pending_replacement import _batch_grid_key

        if token.is_set() or self._token is not token:
            self._finish("已取消，未撤回。", refocus=executor)
            return
        try:
            initial = future.result()
            _batch_grid_key(initial)
            if self._executor() is not executor or self._target(executor) != target or initial.scope != target[:2]:
                raise IncompleteBackpack("待播核对窗口已变化，未撤回。")
        except (NavigationError, IncompleteBackpack) as exc:
            self._finish(str(exc), refocus=executor)
            return
        except Exception:
            self._finish("未确认待播格，未撤回。", refocus=executor)
            return
        if not any(initial.pending):
            self._finish("已核对 12 格均为空，无需撤回。", refocus=executor)
            return
        # Same explicit click: the read job has released its lease. Do not
        # refocus the panel, show a modal, or resume on a later window.
        try:
            if (
                self._token is not token or token.is_set() or self._executor() is not executor
                or not self._free(executor) or self._target(executor) != target
                or not 0 <= perf_counter() - initial.frame_number / 10_000_000 < 120
            ):
                self._finish("待播核对已过期或窗口变化，未撤回。", refocus=executor)
                return
        except Exception:
            self._finish("原窗口无法确认，未撤回。", refocus=executor)
            return
        grant = BatchWithdrawGrant(uuid4(), initial, perf_counter() + 300)

        def run():
            from src.core.user_data import USER_DATA
            from src.interaction.mouse import require_current_foreground
            from src.tasks.farm.pending_batch_native import execute_batch_withdrawal

            active = lambda: self._active(executor, task, token, grant)
            if not active() or self._target(executor) != target:
                raise IncompleteBackpack("窗口或授权已变化，未撤回。")
            journal = USER_DATA / "farm_attempts"
            journal.mkdir(parents=True, exist_ok=True)
            with require_current_foreground():
                return execute_batch_withdrawal(task, grant, active=active, journal_dir=journal)

        self.status.setText("正在逐格撤回待播种子。停止后保留已确认清空的格子。")
        try:
            self._submit(executor, grant, "撤回全部待播", run,
                         lambda result: self._show_result(result, executor, token))
        except Exception:
            self._finish("撤回未入队，未撤回。", refocus=executor)

    def _continue_apply(self, future, executor, task, target, token, selection):
        from src.tasks.farm.pending_replacement import _batch_grid_key
        from src.tasks.farm.warehouse_role import valid_role_tag

        action = self._apply

        def offer_fresh():
            return 0 <= perf_counter() - initial.frame_number / 10_000_000 < 120

        def is_current():
            return (
                self._token is token and not token.is_set() and self._executor() is executor
                and self._free(executor) and self._target(executor) == target
                and offer_fresh()
            )

        if token.is_set() or self._token is not token:
            self._finish("已取消，未开始取放。", refocus=executor)
            return
        try:
            initial = future.result()
            _batch_grid_key(initial)
            if initial.scope != target[:2] or not valid_role_tag(initial.role) or not is_current():
                raise ValueError("当前待播范围无效")
            visible = action.selected()
            if visible.store is not selection.store or visible != selection:
                self._finish("所选预设或优先级已变化，未开始取放。", refocus=executor)
                return
            grant = action.prepare(task, initial, selection)
            if getattr(grant, "initial", None) is not initial or not is_current() or not action.still_current(selection):
                self._finish("未确认本次预设授权，未开始取放。", refocus=executor)
                return
        except Exception:
            self._finish("窗口、角色、预设或授权未确认，未开始取放。", refocus=executor)
            return

        def run():
            from src.interaction.mouse import require_current_foreground

            active = lambda: self._active(executor, task, token, grant)
            if not active() or self._target(executor) != target:
                return "窗口或授权已变化，未开始取放。"
            if not action.still_current(selection) or not active():
                return "已保存的预设或优先级已变化，未开始取放。"
            with require_current_foreground():
                if not active() or self._target(executor) != target or not offer_fresh():
                    return "窗口或授权已变化，未开始取放。"
                return action.run(task, grant, active=active)

        def finished(result):
            if result.cancelled():
                self._finish("本轮已取消，未开始取放。", refocus=executor)
                return
            try:
                outcome = result.result()
                message = outcome if isinstance(outcome, str) else action.describe(outcome)
            except Exception:
                message = "操作结果未确认。请核对游戏库存，不要重复提交。"
            self._finish(message, refocus=executor)

        self.status.setText("正在为当前角色撤回、扫仓、回填。已完成的操作不会因停止而撤销。")
        try:
            self._submit(executor, grant, "按预设开始：本次授权", run, finished)
        except Exception:
            self._finish("本次授权未入队，未开始取放。", refocus=executor)

    def _show_result(self, future, executor, token):
        if future.cancelled():
            self._finish("已取消，撤回未启动。", refocus=executor)
            return
        try:
            result = future.result()
        except IncompleteBackpack as exc:
            self._finish(str(exc), refocus=executor)
            return
        except Exception:
            self._finish("本次未完成核对。请检查游戏，不要直接重复撤回。", refocus=executor)
            return
        count = len(result.returned)
        if result.status == "clear_verified" and not token.is_set() and self._executor() is executor:
            text = f"待播 12 格已核对为空，本次确认清空 {count} 格。未扫仓或回填。"
        else:
            why = {
                "remove_outcome_unknown": "上一格回执不明，请先核对游戏，勿重复撤回",
                "remove_not_dispatched": "下一格未点击",
                "already_attempted": "本次授权已用，未重复点击",
                "clear_unverified": "最终空格未得到两张新画面确认",
                "scope_changed": "已停止或窗口已变",
            }.get(result.status, "未确认全部清空")
            text = f"已确认清空 {count} 格。{why}。"
        self._finish(text, refocus=executor)

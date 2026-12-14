"""Saved seed presets and explicit one-time warehouse operations."""

from threading import Event
from time import perf_counter
from uuid import uuid4

from ok.ui.qt.widget.CustomTab import CustomTab
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QLabel, QMessageBox, QPushButton

from src.gui.farm_seed_panel import FarmSeedPanel, _stack_label
from src.tasks.account.account_scope_store import load_overrides, update_overrides
from src.tasks.farm.category_plan import CategoryStore
from src.tasks.farm.hut_navigation import NavigationError, navigate_to_warehouse


def _selection_current(store, selection):
    if selection is None:
        return True
    account, index, preset, priority = selection
    prefs, latest = store.load_for_preview(account)
    return prefs.presets[index] == preset and latest == priority


class FarmSeedTab(CustomTab):
    def __init__(self):
        super().__init__()
        from src.tasks.farm.warehouse_scan.preview_runtime import preview_provider

        self._operation = None
        self._task = None
        self._pending = None
        self._read_token = None
        self._approval_target = None
        self.destroyed.connect(lambda *_: self._cancel_operation())
        self._poll = QTimer(self)
        self._poll.setInterval(80)
        self._poll.timeout.connect(self._finish_job)

        store = CategoryStore(load_overrides, update_overrides)
        self._account_error = ""
        try:
            use_local = not store.accounts()
        except (ValueError, RuntimeError, OSError) as exc:
            # The shared loader already preserves corrupt files. Missing-after-backup
            # is not the same as a successfully read empty account registry.
            self._account_error = str(exc) or "无法读取账号配置。未启用本地预设。"
            use_local = False
        if use_local:
            from src.core.user_data import USER_DATA
            from src.tasks.farm.local_seed_presets import local_category_store

            store = local_category_store(USER_DATA / "farm_seed_presets.json")

        self.panel = FarmSeedPanel(
            store,
            translate=self.tr,
            start_scan=self._start_scan,
            start_navigation=self._start_navigation,
            account_error=self._account_error,
            local_preview=preview_provider,
            start_operation=self._begin_operation,
            invalidate_capture=preview_provider.invalidate,
        )
        self.panel.slot.currentIndexChanged.connect(self._cancel_operation)
        self.panel.account.currentIndexChanged.connect(self._cancel_operation)
        self.vBoxLayout.setContentsMargins(12, 10, 12, 10)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWidgetResizable(False)
        self.vBoxLayout.setAlignment(Qt.AlignmentFlag(0))
        if self._account_error:
            warning = QLabel("种子预设已暂停。请修复账号配置后重启 OK-AP。\n" + self._account_error, self)
            warning.setWordWrap(True)
            self.add_widget(warning)
            self.panel.setEnabled(False)
        self.add_widget(self.panel, 1)
        self.stop_button = QPushButton(self.tr("停止本轮"))
        self.stop_button.setMinimumHeight(32)
        self.stop_button.setToolTip(self.tr("不再执行下一次操作。已完成的取放不回滚。"))
        self.stop_button.clicked.connect(self._stop_now)
        self.stop_button.hide()
        self.add_widget(self.stop_button)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "view") and not self.widgetResizable():
            self.view.resize(self.viewport().size())

    def _stop_now(self):
        self.stop_button.setEnabled(False)
        self._cancel_operation()

    def _cancel_operation(self):
        if self._operation is not None:
            self._operation.set()
        if self._read_token is not None:
            self._read_token.set()
        if self._pending is not None:
            executor, job, _ = self._pending
            if not job.future.done():
                executor.cancel_job(job)

    def closeEvent(self, event):
        self._cancel_operation()
        super().closeEvent(event)

    @property
    def name(self):
        return "种子预设"

    def showEvent(self, event):
        super().showEvent(event)
        if not self._account_error:
            self.panel.reload_accounts()

    @staticmethod
    def _exiting(executor):
        return executor.exit_event.is_set()

    def _finish_job(self):
        # TaskExecutor resolves the Future just before clearing current_job.
        # Hand off to the next stage only after the worker has released it.
        if self._pending is None:
            return
        executor, job, done = self._pending
        if not job.future.done() or executor.current_job is job:
            return
        self._pending = None
        self._poll.stop()
        self.stop_button.hide()
        done(job.future)

    def _watch(self, executor, job, done):
        self._pending = (executor, job, done)
        self.stop_button.setEnabled(True)
        self.stop_button.show()
        self._poll.start()
        self._finish_job()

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
        import win32gui
        import win32process
        from ok.device.capture_methods.windows_graphics import WindowsGraphicsCaptureMethod

        from src.core.game_window import find_game_hwnd
        from src.interaction.child_session import is_child_session_window

        device = executor.device_manager
        window = getattr(device, "hwnd_window", None)
        method = getattr(device, "capture_method", None)
        hwnd = getattr(window, "hwnd", None)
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

    def _start_navigation(self):
        if (
            self._account_error
            or self._operation
            or self._pending
            or self._read_token
            or self.panel._scanning is not None
        ):
            return
        self.panel.setEnabled(False)
        self.panel.result.setPlainText("正在进入种子管理。不能自动切回时，请切回同一游戏窗口。")

        def finish(error):
            self.panel.setEnabled(True)
            self.panel.result.setPlainText(error or "已确认种子仓库。只导航，没有扫描或取放。")

        try:
            self._start_scan(finish, return_focus=False, navigate_only=True)
        except (ValueError, RuntimeError, OSError) as exc:
            finish(str(exc))

    def _start_scan(
        self, completed, *, grid_only=False, return_focus=True, navigate_only=False, operation=None, selection=None
    ):
        if self._account_error:
            raise ValueError(self._account_error)
        executor = self.executor
        if executor is None:
            raise ValueError("请先连接本机国服游戏窗口（WGC），用于进入种子仓库。")
        if (
            self._pending
            or self._read_token
            or executor.current_task
            or executor.current_job
            or executor.exclusive_owner
        ):
            raise ValueError("请等待其他任务结束。")
        try:
            target = self._target(executor)
            if self._task is None or self._task.executor is not executor:
                self._task = self._new_task(executor)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("没有可用的本机 WGC 窗口，未开始。") from exc
        task = self._task
        store = self.panel.store
        self._approval_target = None
        self.panel.local_preview.invalidate()
        task.scan_error = "只读扫描已取消或未启动"
        task.manual_scroll = self.panel.scan_mode.currentData() is True
        task.inspect_grid_only = grid_only
        task.approval_grid = None
        token = self._read_token = Event()

        def checked_owner():
            current = executor.current_job
            if (
                self.executor is not executor
                or not executor.is_executor_thread()
                or current is None
                or current.owner is not token
                or current.cancel_requested
                or token.is_set()
                or executor.current_task is not None
                or executor.exclusive_owner
                or self._exiting(executor)
                or executor.blocked_by_pause()
                or (operation is not None and (operation.is_set() or self._operation is not operation))
                or self._target(executor) != target
            ):
                raise ValueError("连接、窗口或任务已变更。")

        def scan():
            checked_owner()
            if not _selection_current(store, selection):
                raise ValueError("已保存的预设发生变化，未操作。")
            if navigate_only or not task.manual_scroll:
                try:
                    navigate_to_warehouse(executor, token, target)
                except NavigationError as exc:
                    task.scan_error = str(exc)
                    return None
                checked_owner()
                if navigate_only:
                    task.scan_error = ""
                    return None
                if not _selection_current(store, selection):
                    raise ValueError("导航时预设发生变化，没有取放。")
            task.requested_window = target
            task.run()
            if grid_only and not task.scan_error and task.approval_grid is not None:
                checked_owner()
                # Return the pre-navigation identity through this exact read Future.
                return target
            return None

        def finish(future):
            if self._read_token is not token:
                return
            self._read_token = None
            task.requested_window = None
            task.inspect_grid_only = task.manual_scroll = False
            error = task.scan_error
            try:
                approved = future.result()
                if token.is_set() or self.executor is not executor:
                    error = "本次操作已取消。"
                elif not error and grid_only:
                    self._approval_target = approved
            except ValueError as exc:
                error = str(exc)
            except Exception:
                error = error or "只读核对未完成。"
            if error:
                self.panel.local_preview.invalidate()
            if error or return_focus:
                from src.gui.farm_result_focus import return_to_farm_results

                return_to_farm_results(executor)
            completed(error)

        try:
            title = "种子预设 · 只导航" if navigate_only else "种子预设 · 只读核对"
            job = executor.submit(scan, owner=token, name=title)
        except Exception as exc:
            self._read_token = None
            raise ValueError("只读任务无法启动。") from exc
        self._watch(executor, job, finish)

    def _begin_operation(self, replace):

        if self._account_error or (replace is not False and replace not in ("default", "automatic")):
            return
        if self._operation or self.panel._scanning is not None or self.panel.scan_mode.currentData():
            return
        try:
            selection = self.panel._saved_selection() if replace == "automatic" else None
            if selection:
                from src.tasks.farm.category_plan import QUANTITY_LABELS
                from src.tasks.farm.seed_categories import DEFAULT_PRIORITY

                preset = selection[2]
                if len(preset.amounts) != len(preset.kinds):
                    raise ValueError("此预设有 MAX，请先设置确切数量并保存。未撤回。")
                if not set(preset.kinds) <= {QUANTITY_LABELS[k] for k in DEFAULT_PRIORITY}:
                    raise ValueError("请先将旧版泛类改为已确认的品类。未撤回。")
            token = self._operation = Event()
            self.panel.setEnabled(False)
            self.panel.result.setPlainText(
                "正在进入种子管理。核对窗口、角色和预设后，再撤回、扫仓和回填。"
                if replace == "automatic"
                else "正在只读核对待播格及角色，确认前不会修改库存。"
            )

            def after_read(error):
                if self._operation is token:
                    self._approve_operation(error, selection, mode=replace, click=token)

            self._start_scan(
                after_read, grid_only=True, return_focus=replace != "automatic", operation=token, selection=selection
            )
        except (ValueError, RuntimeError, OSError) as exc:
            self._operation_finished(str(exc))

    def _approve_operation(self, error, selection, *, mode=False, click=None):

        from src.core.user_data import USER_DATA
        from src.tasks.farm.category_plan import QUANTITY_LABELS, CategoryPreset
        from src.tasks.farm.pending_batch_native import MAX_REFILL_EXTRAS, BatchWithdrawGrant
        from src.tasks.farm.pending_replacement import _batch_grid_key
        from src.tasks.farm.preset_operation import run_approved
        from src.tasks.farm.quantity_input import default_input_binding
        from src.tasks.farm.seed_categories import DEFAULT_PRIORITY, PRIORITY_NAMES

        executor = self.executor
        task = self._task
        if executor is None or task is None or task.executor is not executor:
            self._operation_finished("游戏连接已更改，未操作。")
            return
        initial = getattr(task, "approval_grid", None)
        approved_target, self._approval_target = self._approval_target, None
        task.approval_grid = None
        token = self._operation
        if error or initial is None or not token or token.is_set():
            self._operation_finished(error or "未取得待播格凭据，未操作。")
            return
        try:
            _batch_grid_key(initial)
            target = self._target(executor)
            if approved_target != target or target[:2] != initial.scope:
                raise ValueError("窗口与待播格读回不属于同一绑定。")
            preset, priority = (selection[2], selection[3]) if selection else (None, ())
            use_default = mode in ("default", "automatic")
            if mode == "default":
                priority = tuple(QUANTITY_LABELS[k] for k in DEFAULT_PRIORITY)
                preset = CategoryPreset("默认顺序", priority, tuple((k, 100) for k in priority))
            if use_default and (preset is None or default_input_binding(executor, initial) is None):
                self._operation_finished("未能确认游戏的数字输入方式，未撤回。")
                return
            contents = [
                f"第 {i} 格  {_stack_label(item.seed, item.count)}"
                for i, item in enumerate(initial.pending, 1)
                if item is not None
            ]
            if not contents and preset is None:
                self._operation_finished("已核对 12 格，待播已空，无需撤回。")
                return
            if mode == "automatic":
                if not selection or click is not token:
                    raise ValueError()
            else:
                prompt = "本次仅对刚刚核对的游戏窗口和当前角色生效。\n" + (
                    "将撤回全部待播种子\n" + "\n".join(contents) if contents else "当前待播已空。"
                )
                if mode == "default" and preset is not None:
                    from src.tasks.farm.preset_fill import MAX_AUTO_STORES

                    prompt = "仅限当前窗口和角色。" + (
                        f"先撤回全部 {len(contents)} 格待播，随后扫仓。\n"
                        + "\n".join("、".join(contents[i : i + 3]) for i in range(0, len(contents), 3))
                        if contents
                        else "待播已空，将重新扫仓。"
                    )
                    prompt += (
                        "\n缺量先补同类，再按顺序补其他品类，单类可能超过设定量。"
                        f"\n未提交项可跳过；确认全空后，扫仓与回填期间的自动新增占位每个待播格最多清理 {MAX_REFILL_EXTRAS} 次。每次只点一次，确认格空或队列前移即继续，不重扫仓。同格同星须确认清空后再出现。"
                    )
                    ordered = preset.ordered_priority(priority)
                    if ordered:
                        prompt += "\n还有空格则按优先级尽量补满12格，每格不超该行设定量。"
                        if set(ordered) - set(preset.kinds):
                            prompt += "旧“补位”行仅在额外补格时每格最多100颗。"
                    prompt += f"\n每类最多3种星级，全程最多存入{MAX_AUTO_STORES}笔，限12分钟。"
                if mode == "default":
                    prompt += (
                        "\n默认方案：12 类种子每类先取 100 颗。忽略所选预设，包括设为 0 的品类。\n"
                        + " → ".join(PRIORITY_NAMES[k] for k in DEFAULT_PRIORITY)
                        + "。格满即停。"
                    )
                prompt += "\n不会动生长中的作物。操作分笔生效，中途停止不回滚。确认仅授权本次操作？"
                if (
                    QMessageBox.question(
                        self,
                        "确认修改游戏库存",
                        prompt,
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No,
                    )
                    != QMessageBox.StandardButton.Yes
                ):
                    self._operation_finished("已取消，未修改库存。")
                    return

            if (
                token.is_set()
                or self._operation is not token
                or not 0 <= perf_counter() - initial.frame_number / 10_000_000 < 120
                or (selection and self.panel._saved_selection() != selection)
                or executor.current_job
                or executor.current_task
                or executor.exclusive_owner
                or task.enabled
                or task.running
                or self._pending
                or self.executor is not executor
                or task.executor is not executor
            ):
                raise ValueError()
            # A full scan can use 165 s before the first guided move.
            # Keep the one-shot expiry fixed after consent (no sliding renewal).
            deadline = perf_counter() + (12 * 60 if use_default else 300)
            request = BatchWithdrawGrant(
                uuid4(),
                initial,
                preset,
                priority,
                deadline,
                "default" if use_default else "clear",
                allow_refill_extra=use_default,
                fill_vacancies=use_default,
                extra_limit=MAX_REFILL_EXTRAS if use_default else 1,
                allow_scan_end_extra=use_default,
                refill_per_slot=use_default,
            )
            store = self.panel.store

            def active():
                job = executor.current_job
                return (
                    executor.is_executor_thread()
                    and executor.current_task is None
                    and job is not None
                    and job.owner is request
                    and not job.cancel_requested
                    and not token.is_set()
                    and self.executor is executor
                    and not self._exiting(executor)
                    and not executor.blocked_by_pause()
                    and not task.exit_after_task
                    and not task.config.get("Exit After Task")
                )

            def run():
                if not active() or self._target(executor) != target:
                    return "连接、窗口或任务已变化，未执行。"
                if not _selection_current(store, selection):
                    return "预设已改变，未操作。"
                folder = USER_DATA / "farm_attempts"
                folder.mkdir(parents=True, exist_ok=True)

                from src.interaction.mouse import require_current_foreground

                with require_current_foreground():
                    return run_approved(task, request, active=active, journal_dir=folder)

            message = "正在逐格核对并执行本次授权。请保持游戏前台。"
            self.panel.result.setPlainText(message)
            job = executor.submit(run, owner=request, name="种子预设 · 本次授权")
            account = self.panel.account.currentData()
            self._watch(executor, job, lambda future: self._operation_finished((future, account)))
        except Exception:
            self._operation_finished("未能确认授权、窗口或任务状态，已停止。")

    def _operation_finished(self, outcome):
        from src.gui.farm_result_focus import return_to_farm_results
        from src.tasks.farm.preset_operation import describe_result

        if self._operation:
            self._operation.set()
        self._operation = None
        self.panel.setEnabled(True)
        if isinstance(outcome, str):
            self.panel.result.setPlainText(outcome)
            return_to_farm_results(self.executor)
            return
        try:
            future, account = outcome
            result = future.result()
            message = result if isinstance(result, str) else describe_result(result)
        except Exception:
            result = None
            message = "操作结果未确认。请核对游戏库存，不要重复提交。"
        self.panel.result.setPlainText(message)
        if result is not None and not isinstance(result, str):
            if result.inventory and account and account == self.panel.account.currentData():
                self.panel._update_inventory(result.inventory)
                try:
                    result.inventory.save(self.panel.store, account)
                except (ValueError, RuntimeError, OSError):
                    self.panel.result.appendPlainText("扫描统计未能保存。")
            self.panel.show_outcome(result)
        return_to_farm_results(self.executor)

"""Reusable Qt panel; does not import or interact with the game."""

from dataclasses import replace

from PySide6.QtCore import QModelIndex, QSignalBlocker, QSize, Qt
from PySide6.QtWidgets import (
    QBoxLayout,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from src.tasks.farm.category_plan import MAX_CUSTOM_QUANTITY, QUANTITY_LABELS, CategoryPreferences, CategoryPreset
from src.tasks.farm.seed_categories import DEFAULT_PRIORITY, PRIORITY_NAMES
from src.tasks.farm.seed_inventory_display import InventoryDisplay
from src.tasks.farm.seed_priority_draft import PriorityDraft
from src.tasks.farm.seed_quantity_report import render_quantity_report


def _stack_label(seed, quantity):
    tier = f"{seed.stars} 星" if seed.stars else "无星"
    return f"{seed.name} · {tier} × {quantity}"


class _RowGrip(QLabel):
    """Move the existing model row, keeping the spin box and its editor alive."""

    def __init__(self, rows, title):
        super().__init__("⠿  " + title)
        self.rows = rows
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip("拖动排序 · Alt + ↑ / ↓")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            point = self.mapTo(self.rows.viewport(), event.position().toPoint())
            self.rows.setCurrentItem(self.rows.itemAt(point))
            self.rows.setFocus()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            viewport = self.rows.viewport()
            point = self.mapTo(viewport, event.position().toPoint())
            current = self.rows.currentRow()
            y = point.y()
            if not 0 <= y < viewport.height():
                target = current + (1 if y > 0 else -1)
            else:
                target = self.rows.indexAt(point).row()
            if 0 <= target < self.rows.count() and target != current:
                self.rows.move_selected(target - current)
                self.rows.scrollToItem(self.rows.currentItem())
            event.accept()

    def mouseReleaseEvent(self, event):
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        event.accept()


class _SeedAmount(QSpinBox):
    def wheelEvent(self, event):
        event.ignore()  # Wheel scrolling must not silently edit a quota.


class _PriorityList(QListWidget):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.resizeMode() == QListWidget.ResizeMode.Adjust:
            self.doItemsLayout()
            self.updateEditorGeometries()

    def move_selected(self, step):
        row = self.currentRow()
        if 0 <= row + step < self.count() and row >= 0:
            self.model().moveRow(QModelIndex(), row, QModelIndex(), row + step + int(step > 0))
            self.setCurrentRow(row + step)
            self.setFocus()

    def keyPressEvent(self, event):
        if event.modifiers() == Qt.KeyboardModifier.AltModifier and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self.move_selected(-1 if event.key() == Qt.Key.Key_Up else 1)
            event.accept()
            return
        super().keyPressEvent(event)


class FarmSeedPanel(QWidget):
    def __init__(
        self,
        store,
        *,
        local_preview,
        invalidate_capture,
        start_scan,
        start_operation,
        translate=None,
        start_navigation=None,
        account_error="",
    ):
        super().__init__()
        self.local_preview = local_preview
        self._start_scan = start_scan
        self._start_navigation = start_navigation
        self._account_error = account_error
        self._translate = translate
        self.store = store
        self.invalidate_capture = invalidate_capture
        self.prefs: CategoryPreferences | None = None
        self._scanning = None
        self._name = ""
        self._kinds = []
        self._amounts = {}
        self.account = QComboBox()
        self.slot = QComboBox()
        self.result = QPlainTextEdit(self)
        self.result.setReadOnly(True)
        self.result.hide()  # Full text is available via the details dialog.
        self.scan_mode = QComboBox(self)
        self.scan_mode.hide()
        self.scan_mode.addItem(self.tr("自动翻仓"), False)
        self.scan_mode.addItem(self.tr("手动翻仓"), True)
        self.open_button = QPushButton(self.tr("自动进入种子管理"), self)
        if start_navigation is None:
            self.open_button.setEnabled(False)
            self.open_button.hide()
        else:
            self.open_button.setToolTip("从游戏主界面、菜单、家园中枢或耕作小屋进入种子管理。不扫描、不撤回、不存入。")
            self.open_button.clicked.connect(lambda: start_navigation())
        self.scan_button = QPushButton(self.tr("扫描库存"))
        self.scan_button.clicked.connect(self.scan_and_preview)
        self.clear_button = QPushButton(self.tr("撤回全部待播"))
        self.clear_button.clicked.connect(lambda: start_operation(False))
        self.save_button = QPushButton(self.tr("保存"))
        self.save_button.clicked.connect(self.save_preset)

        self.instructions = help_text = QLabel(self)
        help_text.hide()

        def show_instructions():
            if self.scan_mode.currentData():
                help_text.setText(
                    self.tr(
                        "手动只读，不代拖。先把背包拖到最左端。启动后保持游戏在前台，等 4 秒，"
                        "向右轻拖一次看回弹。随后每次用约 1 秒向左拖 2～3 张卡，松开后停 3 秒。"
                        "最右端再向左轻拖一次看回弹，等待读完。全程限 85 秒。"
                    )
                )
            else:
                entry = (
                    "可从游戏主界面直达种子管理，无需提前打开仓库。导航只切换页面。"
                    if start_navigation is not None
                    else "请先打开游戏种子仓库。"
                )
                help_text.setText(
                    self.tr(entry)
                    + self.tr(
                        "扫描库存不取放种子。自动翻仓要求进程权限相同且 Windows 允许移动鼠标。"
                        "权限受限可手动只读翻仓。\n"
                        "点击「按预设开始」直接撤回全部待播、扫描库存并按已保存的预设填充，不再弹窗确认。"
                        "单独撤回或按默认方案填充仍需确认。"
                    )
                )

        self.scan_mode.currentIndexChanged.connect(show_instructions)

        show_instructions()
        self._build_automatic(start_operation)
        if invalidate_capture is not None:
            self.account.currentIndexChanged.connect(lambda _index: invalidate_capture())
        self.account.currentIndexChanged.connect(self.load)
        self.slot.currentIndexChanged.connect(self.fill)
        self.reload_accounts()

    def _build_automatic(self, start_operation):
        self._row_order = ()
        self._rebuilding = False
        self._editing_rows = False
        self.setAutoFillBackground(True)
        page = QVBoxLayout(self)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(5 if self._start_navigation is not None else 8)
        if self._start_navigation is not None:
            navigation = QHBoxLayout()
            navigation.addWidget(self.open_button)
            hint = QLabel("可从游戏主界面直达。导航和扫描不取放种子。")
            hint.setWordWrap(True)
            hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            navigation.addWidget(hint, 1)
            page.addLayout(navigation)
        self.header = QHBoxLayout()
        self.footer = QHBoxLayout()
        page.addLayout(self.header)
        for combo in (self.slot, self.account):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(2)
            combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            combo.setMinimumWidth(92)
        self.account.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.account.setFixedWidth(112)
        self.account.setStyleSheet("font-size: 12px;")
        self.account.setAccessibleName("配置账号")
        self.slot.setAccessibleName("选择预设")
        self.rename = QPushButton("重命名")
        self.rename.clicked.connect(self._ask_name)
        self.advanced = QPushButton("高级")
        menu = QMenu(self.advanced)
        self.advanced.setMenu(menu)
        preview = menu.addAction("预览方案…", self._preview_details)
        priority = menu.addAction("补位顺序…", self.edit_priority)
        menu.addSeparator()
        self.manual = menu.addAction("手动翻仓（只读）")
        self.manual.setCheckable(True)
        self.manual.toggled.connect(lambda checked: self.scan_mode.setCurrentIndex(int(checked)))
        menu.addAction("翻仓说明…", lambda: QMessageBox.information(self, "翻仓说明", self.instructions.text()))
        menu.addSeparator()

        self.default_action = menu.addAction("按默认方案填充…", lambda: start_operation("default"))
        remove = menu.addAction("删除当前预设…", self.delete_preset)

        def refresh_menu():
            index = self.slot.currentIndex()
            saved = (
                self.prefs is not None
                and 0 <= index < len(self.prefs.presets)
                and self.prefs.presets[index] is not None
            )
            preview.setEnabled(saved)
            priority.setEnabled(self.prefs is not None)
            remove.setEnabled(saved)

        menu.aboutToShow.connect(refresh_menu)
        columns = QHBoxLayout()
        columns.setContentsMargins(8, 0, 8 + self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent), 0)
        columns.setSpacing(6)
        self.banner = QLabel()
        self.banner.setWordWrap(True)
        self.banner.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._labels = (QLabel("种子排序"), self.banner, QLabel("目标数量"))
        self._labels[0].setFixedWidth(62)
        self._labels[2].setFixedWidth(98)
        for label in self._labels:
            label.setStyleSheet("font-size: 12px;")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            columns.addWidget(label, int(label is self.banner))
        page.addLayout(columns)
        self.rows = _PriorityList()
        self.rows.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.rows.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.rows.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.rows.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.rows.setAlternatingRowColors(True)
        self.rows.setMinimumHeight(65)
        self.rows.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.rows.setAccessibleName("拖动排序，或按 Alt 加上下键移动")
        self.rows.model().rowsMoved.connect(self._rows_changed)
        page.addWidget(self.rows, 1)
        status = QHBoxLayout()
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setMinimumHeight(self.fontMetrics().lineSpacing() * 2 + 4)
        self.summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.details = QPushButton("查看详情")
        self.details.clicked.connect(self._show_details)
        status.addWidget(self.summary, 1)
        status.addWidget(self.details)
        page.addLayout(status)
        self.result.textChanged.connect(self._summarize)
        if self._start_navigation is not None:
            steps = QLabel("按预设开始：直接撤回全部待播、扫仓、按预设填充")
            steps.setWordWrap(True)
            steps.setStyleSheet("font-size: 12px;")
            steps.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            page.addWidget(steps)
        page.addLayout(self.footer)
        self.start_button = QPushButton("按预设开始")
        from src.tasks.farm.pending_batch_native import MAX_REFILL_EXTRAS
        from src.tasks.farm.preset_fill import MAX_AUTO_STORES

        self.start_button.setToolTip(
            "点击后直接撤回全部待播、扫描库存、按已保存的预设填充，不再弹窗确认。不动已种作物。\n"
            "数量 0 不种；补位时单类可能超过设定量。"
            f"自动新增占位每个待播格最多清理 {MAX_REFILL_EXTRAS} 次，最多存入{MAX_AUTO_STORES}笔。"
        )
        self.start_button.setStyleSheet(
            "QPushButton:enabled {background:#1464b3;color:white;border-radius:5px;font-weight:600;padding:7px 12px;}"
        )
        self.start_button.clicked.connect(lambda: start_operation("automatic"))
        self.clear_button.setText("撤回全部待播")
        self.clear_button.setToolTip("确认后仅清空待播并扫描，不会回填。换种请直接按预设开始。")
        self.default_action.setToolTip("确认后按默认方案填充，忽略当前预设，包括设为 0 的品类。")
        self.scan_button.setToolTip("只扫描库存，不撤回、不存入种子。")
        self.scan_mode.currentIndexChanged.connect(self._mode_changed)
        selection = QHBoxLayout()
        selection.addWidget(self.slot, 1)
        selection.addWidget(self.rename)
        selection.addWidget(self.save_button)
        extra = QHBoxLayout()
        extra.addWidget(self.account)
        extra.addStretch()
        extra.addWidget(self.advanced)
        self.header.addLayout(selection, 1)
        self.header.addLayout(extra)
        secondary = QHBoxLayout()
        secondary.addWidget(self.scan_button)
        secondary.addWidget(self.clear_button)
        self.footer.addWidget(self.start_button, 1)
        self.footer.addLayout(secondary)
        self._narrow = None
        self._reflow()
        self._mode_changed()

    def _mode_changed(self):
        manual = bool(self.scan_mode.currentData())
        self.start_button.setEnabled(not manual)

        self.clear_button.setEnabled(not manual)
        self.default_action.setEnabled(not manual)
        self.scan_button.setText("手动扫描" if manual else "扫描库存")
        self.manual.setChecked(manual)
        self.result.setPlainText("手动翻仓只读，回到高级可关闭。" if manual else "")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_narrow"):
            self._reflow()

    def _reflow(self):
        narrow = self.width() < 536
        if self._narrow == narrow:
            return
        self._narrow = narrow
        for group in (self.header, self.footer):
            group.setDirection(QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight)
            group.setStretch(0, 0 if narrow else 1)

    def _ask_name(self):
        name, ok = QInputDialog.getText(self, "重命名", "预设名称", text=self._name)
        if ok and name.strip() and self.prefs is not None and 0 <= self.slot.currentIndex() < len(self.prefs.presets):
            self._name = name.strip()
            if self.prefs.presets[self.slot.currentIndex()] and not self._editing_rows:
                self.rename_preset()
            else:
                self.slot.setItemText(self.slot.currentIndex(), f"{self.slot.currentIndex() + 1} · {name.strip()}")
                self._preset_edited()

    def _show_details(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("操作详情")
        dlg.resize(min(620, max(300, self.width())), 390)
        box = QPlainTextEdit()
        box.setReadOnly(True)
        box.setPlainText(self.result.toPlainText())
        QVBoxLayout(dlg).addWidget(box)
        dlg.exec()
        dlg.deleteLater()

    def _summarize(self):
        text = self.result.toPlainText()
        self.details.setEnabled(bool(text))
        hint = text.split("\n", 1)[0] or "拖动调整优先级，0 不种也不补位。"
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setText(hint[:42] + ("…" if len(hint) > 42 else ""))

    def show_outcome(self, result):
        count = len(result.receipts)
        current = count + 1
        skipped = len(getattr(result, "skipped", ()))
        reason = self.result.toPlainText().split("\n", 1)[0]
        if result.status == "store_outcome_unknown":
            headline = f"已存入 {count} 笔 · 第 {current} 笔结果未确认"
            if skipped:
                headline += f"（计划第 {current + skipped} 项）"
            reason = "勿重复提交。" + (result.detail or "未取得完整回执")
        elif result.draft and result.status == "extra_not_attempted":
            headline = f"已存入 {count} 笔 · 新占位未点击"
            reason = result.detail or reason
        elif result.draft and result.status in ("extra_withdraw_unverified", "remove_not_dispatched"):
            note = "额外撤回未确认" if result.status == "extra_withdraw_unverified" else "额外撤回未点击"
            headline = f"已存入 {count} 笔 · {note}"
        elif result.draft and skipped and result.status not in ("verified", "verified_partial"):
            headline = f"已存入 {count} 笔 · 计划第 {current + skipped} 项停止"
        elif result.draft and result.status not in ("verified", "verified_partial"):
            headline = f"已存入 {count} 笔 · 第 {current} 笔停止"
        else:
            final = getattr(result, "occupied", None)
            headline = (
                f"待播 {final}/12 格 · 已存入 {count} 笔"
                if final is not None
                else f"已撤回 {len(result.clear.returned)} 格 · 已存入 {count} 格"
            )
        self.summary.setText(headline + "\n" + reason[:42])

    def _load_rows(self, preset):
        self._rebuilding = True
        self._editing_rows = False
        self._row_order = preset.row_order if preset else ()
        self._fallback_only = preset.fallback_only if preset else ()
        self.rows.clear()
        self.amount_fields = {}
        self.stock_labels = {}
        keys = {QUANTITY_LABELS[k]: k for k in DEFAULT_PRIORITY}
        selected = self._selected_kinds()
        try:
            priority = self.store.load_priority(self.account.currentData()) if self.prefs else ()
            display = InventoryDisplay.load(self.store, self.account.currentData()) if self.prefs else None
        except (ValueError, OSError, RuntimeError):
            priority, display = (), None
        order = self._row_order or tuple(
            dict.fromkeys(
                [keys[k] for k in selected if k in keys]
                + [k for k in priority if k in DEFAULT_PRIORITY]
                + list(DEFAULT_PRIORITY)
            )
        )
        legacy = any(name not in keys for name in selected)
        self.rows.setEnabled(self.prefs is not None and not legacy)
        self.rename.setEnabled(self.prefs is not None)
        if not preset and self.prefs:
            self._name = f"预设 {self.slot.currentIndex() + 1}"
        for key in order:
            kind = QUANTITY_LABELS[key]
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(8, 3, 8, 3)
            line.setSpacing(6)
            handle = _RowGrip(self.rows, PRIORITY_NAMES[key])
            handle.setMinimumWidth(62)
            line.addWidget(handle)
            stock = self.stock_labels[key] = QLabel()
            stock.setAlignment(Qt.AlignmentFlag.AlignCenter)
            stock.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            line.addWidget(stock, 1)
            amount = self.amount_fields[key] = _SeedAmount()
            amount.setFixedWidth(98)
            amount.setStyleSheet("QSpinBox {min-height: 26px; padding:0 20px 0 6px;}")
            backup = bool(preset and kind not in selected and (not self._row_order or kind in self._fallback_only))
            use_max = kind in selected and kind not in self._amounts
            amount.setRange(-1 if use_max or backup else 0, MAX_CUSTOM_QUANTITY)
            amount.setSpecialValueText("补位" if backup else "MAX" if use_max else "")
            amount.setValue(self._amounts.get(kind, -1 if use_max or backup else 0) if preset else 100)
            amount.setAccessibleName(PRIORITY_NAMES[key] + "目标数量")
            amount.setToolTip("0 表示完全不种；旧“补位”行先补缺量，仅额外补格时每格限100颗")
            amount.setKeyboardTracking(False)
            amount.valueChanged.connect(self._rows_changed)
            line.addWidget(amount)
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDropEnabled)
            item.setSizeHint(QSize(0, max(38, row.sizeHint().height() + 2)))
            self.rows.addItem(item)
            self.rows.setItemWidget(item, row)
        self._update_inventory(display)
        if legacy:
            self.banner.setText("含旧版未识别品类，保留原设置。请改用空预设。")
        self._rebuilding = False

    def _update_inventory(self, display):
        at = display.at.replace("T", " ")[5:] if display else "未扫描"
        self.banner.setText(f"上次库存 {at}" if display else "库存 · 未扫描")
        for key, label in self.stock_labels.items():
            label.setText(display.label(key) if display else "未扫描")
            if display:
                label.setToolTip(display.label(key, details=True))

    def _rows_changed(self, *_):
        if self._rebuilding or not self.prefs:
            return
        self._editing_rows = True
        order = tuple(self.rows.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.rows.count()))
        if len(order) != 12:
            return
        # A disabled row retains its position so it can be re-enabled.
        # Keep the visual order even when the only edit was in a number box.
        self._row_order = order

        self._kinds.clear()
        self._amounts = {}
        self._fallback_only = tuple(
            QUANTITY_LABELS[k]
            for k in order
            if self.amount_fields[k].value() == -1 and self.amount_fields[k].specialValueText() == "补位"
        )
        for key in order:
            n = self.amount_fields[key].value()
            if n and QUANTITY_LABELS[key] not in self._fallback_only:
                kind = QUANTITY_LABELS[key]
                self._kinds.append(kind)
                if n > 0:
                    self._amounts[kind] = n
        self._preset_edited()

    def reload_accounts(self):
        before = self.account.currentData()
        self.account.blockSignals(True)
        error = ""
        try:
            self.account.clear()
            self.account.addItem(self.tr("请选择账号"), "")
            if self._account_error:
                raise ValueError(self._account_error)
            for key, label in self.store.accounts().items():
                self.account.addItem(label, key)
            self.account.setCurrentIndex(max(0, self.account.findData(before)))
        except (ValueError, RuntimeError, OSError) as exc:
            error = str(exc)
        finally:
            self.account.blockSignals(False)
        if before is None and self._start_scan is not None and self.account.count() == 2:
            self.account.blockSignals(True)
            self.account.setCurrentIndex(1)
            self.account.blockSignals(False)
        current = self.account.currentData()
        if before and before != current and self.invalidate_capture is not None:
            self.invalidate_capture()
        if before and before == current and not error and self._has_unsaved_preset():
            # Keep the original saved preset as the comparison baseline for save_slot.
            self._preset_edited()
            return
        self.load()
        if error:
            self.result.setPlainText(error)

    def _has_unsaved_preset(self):
        index = self.slot.currentIndex()
        if self.prefs is None or not 0 <= index < len(self.prefs.presets):
            return False
        saved = self.prefs.presets[index]
        if hasattr(self, "rows"):
            if not saved:
                return self._editing_rows or self._name != f"预设 {index + 1}"
            if saved.row_order != self._row_order or saved.fallback_only != self._fallback_only:
                return True
        baseline = (saved.name, saved.kinds, dict(saved.amounts)) if saved else ("", (), {})
        return (self._name, self._selected_kinds(), self._amounts) != baseline

    def load(self):
        self.prefs = None
        message = self.tr("请先在账号配置中登记账号，再选择预设归属。")
        if self.account.currentData():
            try:
                self.prefs = self.store.load(self.account.currentData())
                message = self.tr("修改后先保存；预览使用已保存的配置。")
            except (ValueError, RuntimeError, OSError) as exc:
                message = str(exc)

        self.save_button.setEnabled(self.prefs is not None)
        self.update_slots()
        if hasattr(self, "rows") and self.prefs:
            message = (
                "拖动调整优先级，0 不种也不补位。"
                if self.prefs.presets[self.slot.currentIndex()]
                else "每种默认 100 颗。保存后可按预设开始。"
            )
        self.result.setPlainText(message)

    def update_slots(self):
        index = max(0, self.slot.currentIndex())
        self.slot.blockSignals(True)
        self.slot.clear()
        for i, preset in enumerate(self.prefs.presets if self.prefs else (None,) * 5, 1):
            name = preset.name if preset else self.tr("空")
            if not preset and hasattr(self, "rows"):
                name = "新预设"
            self.slot.addItem(f"{i} · {name}")
        self.slot.setCurrentIndex(index)
        self.slot.blockSignals(False)
        self.fill()

    def fill(self):
        index = self.slot.currentIndex()
        preset = self.prefs.presets[index] if self.prefs and index >= 0 else None

        self._name = preset.name if preset else ""
        self._amounts = dict(preset.amounts) if preset else {}
        self._kinds = list(preset.kinds) if preset else []
        self._load_rows(preset)
        self.result.clear()
        if hasattr(self, "rows") and not preset and self.prefs:
            self.result.setPlainText("每种默认 100 颗。保存后可按预设开始。")

    def tr(self, message: str, /, disambiguation: str | None = None, n: int = -1) -> str:
        if self._translate is not None and disambiguation is None and n == -1:
            return self._translate(message)
        return super().tr(message, disambiguation, n)

    def _selected_kinds(self):
        return tuple(self._kinds)

    def _preset_edited(self, *_):
        if self.prefs is not None:
            self.result.setPlainText("顺序或数量已更改，请先保存。")

    def _edit(self, preset):
        try:
            account = self.account.currentData()
            slot = self.slot.currentIndex() + 1
            if self.prefs is None or not 1 <= slot <= 5:
                raise ValueError(self.tr("请先选择预设位置。"))
            self.store.save_slot(account, slot, preset, expected=self.prefs.presets[slot - 1])
            self.load()
            self.result.setPlainText(self.tr("已保存到所选账号。"))
        except (ValueError, RuntimeError, OSError) as exc:
            self.result.setPlainText(self.tr(str(exc)))

    def rename_preset(self):
        index = self.slot.currentIndex()
        saved = self.prefs.presets[index] if self.prefs and index >= 0 else None
        if saved is None:
            return
        if (
            self._selected_kinds() != saved.kinds
            or self._amounts != dict(saved.amounts)
            or (
                hasattr(self, "rows")
                and (self._fallback_only != saved.fallback_only or self._row_order != saved.row_order)
            )
        ):
            self.result.setPlainText(self.tr("品类或数量有未保存的修改，请先保存或重新选择预设。"))
            return
        try:
            self._edit(replace(saved, name=self._name.strip()))
        except ValueError as exc:
            self.result.setPlainText(self.tr(str(exc)))

    def save_preset(self):
        if (
            hasattr(self, "rows")
            and self.prefs
            and not self.prefs.presets[self.slot.currentIndex()]
            and not self._editing_rows
        ):
            self._rows_changed()
        kinds = self._selected_kinds()
        if any(kind not in QUANTITY_LABELS.values() for kind in kinds):
            self.result.setPlainText(self.tr("旧预设包含未知品类，未覆盖原设置。请先明确移除未知项或取消修改。"))
            return
        try:
            amounts = tuple((name, self._amounts[name]) for name in kinds if name in self._amounts)
            preset = CategoryPreset(
                self._name.strip(), kinds, amounts, getattr(self, "_row_order", ()), getattr(self, "_fallback_only", ())
            )
        except ValueError as exc:
            self.result.setPlainText(self.tr(str(exc)))
            return
        self._edit(preset)

    def delete_preset(self):
        if (
            QMessageBox.question(self, self.tr("删除预设"), self.tr("仅清空当前账号的这个预设，不改游戏库存。继续吗？"))
            == QMessageBox.StandardButton.Yes
        ):
            self._edit(None)

    def _saved_selection(self):
        account, index = self.account.currentData(), self.slot.currentIndex()
        prefs, priority = self.store.load_for_preview(account)
        if not 0 <= index < 5 or prefs.presets[index] is None or self._has_unsaved_preset():
            raise ValueError(self.tr("请先保存所选预设"))
        if not self.prefs or prefs.presets[index] != self.prefs.presets[index]:
            raise ValueError(self.tr("预设已改变，请刷新后重试"))
        return account, index, prefs.presets[index], priority

    def scan_and_preview(self):
        if self._scanning is not None:
            return
        try:
            selection = self._saved_selection()
        except (ValueError, RuntimeError, OSError):
            selection = None  # Inventory alone never needs a preset.
        self._scanning = self.account.currentData(), selection
        self.scan_mode.setEnabled(False)
        if hasattr(self, "advanced"):
            self.advanced.setEnabled(False)
        self.open_button.setEnabled(False)
        self.scan_button.setEnabled(False)
        self.result.setPlainText(self.tr("正在扫描全仓，请保持游戏窗口在前台。"))
        try:
            self._start_scan(self._scan_finished)
        except (ValueError, RuntimeError, OSError) as exc:
            self._scan_finished(str(exc))

    def _scan_finished(self, error):
        if self._scanning is None:
            return
        (account, selection), self._scanning = self._scanning, None
        self.scan_mode.setEnabled(True)
        if hasattr(self, "advanced"):
            self.advanced.setEnabled(True)
        self.open_button.setEnabled(self._start_navigation is not None)
        self.scan_button.setEnabled(True)
        try:
            if error:
                raise ValueError(error)
            if account != self.account.currentData():
                raise ValueError(self.tr("配置账号已切换，请重新扫描"))
            display = InventoryDisplay.from_scan(self.local_preview)
        except (ValueError, RuntimeError, OSError) as exc:
            self.result.setPlainText(self.tr("未完成扫描：{error}").format(error=str(exc)))
            return

        if hasattr(self, "rows"):
            self._update_inventory(display)
        report = display.report()
        if account:
            try:
                display.save(self.store, account)
            except (ValueError, RuntimeError, OSError):
                report += "\n" + self.tr("本次统计未能保存。")
        if selection is not None:
            try:
                if self._saved_selection() != selection:
                    raise ValueError(self.tr("预设已改变，请重新预览"))
                self.run_preview()
                self.result.appendPlainText("\n" + report)
                self.result.verticalScrollBar().setValue(0)
                return
            except (ValueError, RuntimeError, OSError):
                pass
        self.result.setPlainText(report + "\n" + self.tr("选择已保存的预设后可预览配置。"))
        self.result.verticalScrollBar().setValue(0)

    def _preview_details(self):
        # Use the already collected inventory only. Opening a menu or
        # preview must never enqueue a scan, withdrawal or deposit.
        if self._scanning is not None:
            return
        self.run_preview()
        self._show_details()

    def _append_replacement(self, draft):
        for slot, stack in draft.return_to_stock:
            self.result.appendPlainText(f"预计撤回 {slot}: " + _stack_label(stack.seed, stack.count))
        for label, rows in (("预计放入", draft.install), ("排不下", draft.omitted)):
            for item in rows:
                self.result.appendPlainText(label + ": " + _stack_label(item.seed, item.count))
        if draft.deficit:
            self.result.appendPlainText(f"仍缺 {draft.deficit} 颗。")
        self.result.appendPlainText("实际执行会先清空待播，再重新扫描库存，不按估算数直接放入。")

    def run_preview(self):
        try:
            account = self.account.currentData()
            slot = self.slot.currentIndex() + 1
            if not 1 <= slot <= 5:
                raise ValueError("请先选择预设位置。")
            prefs, priority = self.store.load_for_preview(account)
            if prefs.presets[slot - 1] is None:
                raise ValueError(self.tr("此位置未保存预设"))
            preset = prefs.presets[slot - 1]
            if hasattr(self, "rows") and self._has_unsaved_preset():
                raise ValueError("请先保存预设再预览。")

            plan = self.local_preview.preview(preset, priority=priority)
            basis = self.tr("预览依据：已保存的预设「{name}」").format(name=prefs.presets[slot - 1].name)
            if self.local_preview is not None:
                basis += "\n" + self.tr("仅预览当前窗口，未核对游戏账号。")
            if self.local_preview is not None and len(preset.amounts) < len(preset.kinds):
                basis += "\n" + self.tr("MAX 容量未知，禁止据此提交。下列数量仅按单卡库存模拟，须另行核对弹窗。")
            if hasattr(self, "rows"):
                basis += "\n仅预览原选和缺量补位，实际按剩余空格再补其他星级。"
            self.result.setPlainText(basis + "\n" + render_quantity_report(plan, self.tr))
            if hasattr(self, "rows"):
                # One read-only report. Never use an unconfirmed queue to
                # estimate returns, or prepare a simulation in the live tab.
                try:
                    draft = self.local_preview.replacement(preset, priority=priority)
                except (ValueError, RuntimeError, OSError):
                    self.result.appendPlainText("未取得可用的待播预览，仅显示本次库存方案。")
                else:
                    if draft.return_to_stock or draft.omitted:
                        self.result.appendPlainText("\n清空待播后的估算（只读）")
                        self._append_replacement(draft)
                    else:
                        self.result.appendPlainText("待播为空，无需撤回。")
                return
        except (ValueError, RuntimeError, OSError) as exc:
            self.result.setPlainText(self.tr("未生成预览：{error}").format(error=self.tr(str(exc))))

    def edit_priority(self):
        account = self.account.currentData()
        try:
            draft = PriorityDraft(account, self.store.load_priority(account))
            history = InventoryDisplay.load(self.store, account)
        except (ValueError, RuntimeError, OSError) as exc:
            self.result.setPlainText(self.tr("无法读取补位顺序，未修改配置：{error}").format(error=exc))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(self.tr("补位顺序"))
        available = self.screen().availableGeometry()
        dialog.resize(min(540, available.width() - 32), min(600, available.height() - 60))
        layout = QVBoxLayout(dialog)
        instruction = QLabel(
            "取消勾选可禁用该品类的补位。已保存单独排序的预设按其主页面顺序补位。"
            if hasattr(self, "rows")
            else self.tr("先满足全部原选。拖动铭牌排序，越靠上越先补位。取消勾选可停用该品类。")
        )
        instruction.setWordWrap(True)
        layout.addWidget(instruction)
        header = QHBoxLayout()
        summary = self.tr("尚无完整扫描") if history is None else self.tr("上次全仓  ") + history.at.replace("T", " ")
        header.addWidget(QLabel(summary + self.tr("  ·  仅供查看")), 1)
        details = QPushButton(self.tr("展开星级"))
        details.setCheckable(True)
        details.setEnabled(history is not None)
        header.addWidget(details)
        layout.addLayout(header)

        order = _PriorityList(dialog)
        order.setObjectName("priorityRows")
        order.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        order.setDefaultDropAction(Qt.DropAction.MoveAction)
        order.setDragDropOverwriteMode(False)
        order.setSpacing(2)
        order.setStyleSheet(
            "QListWidget::item {padding: 6px; border: 1px solid palette(midlight); border-radius: 5px;}"
        )
        layout.addWidget(order)
        controls = QHBoxLayout()
        reset = QPushButton(self.tr("恢复默认"))
        up = QPushButton(self.tr("上移"))
        down = QPushButton(self.tr("下移"))
        up.setToolTip("Alt + ↑")
        down.setToolTip("Alt + ↓")
        save = QPushButton(self.tr("保存补位顺序"))
        cancel = QPushButton(self.tr("取消"))
        for button in (reset, up, down, save, cancel):
            controls.addWidget(button)
            button.setAutoDefault(False)
        details.setAutoDefault(False)
        layout.addLayout(controls)
        layout.addWidget(QLabel(self.tr("Alt + ↑ / ↓ 移动所选铭牌。应用前必须重新扫描并核对角色。")))

        def sync_buttons(*_):
            row = order.currentRow()
            up.setEnabled(row > 0)
            down.setEnabled(0 <= row < order.count() - 1)
            save.setEnabled(draft.order != draft.saved)

        def sync_rows(*_):
            selected = []
            with QSignalBlocker(order):
                for i in range(order.count()):
                    item = order.item(i)
                    key = item.data(Qt.ItemDataRole.UserRole)
                    if item.checkState() == Qt.CheckState.Checked:
                        selected.append(key)
                    name = self.tr(PRIORITY_NAMES.get(key, QUANTITY_LABELS[key]))
                    total = history.label(key, details=details.isChecked()) if history else "—"
                    item.setText(f"  ⠿    {i + 1:02}     {name.ljust(5, '　')}  {total}")
                    item.setToolTip(self.tr(QUANTITY_LABELS[key]))
            draft.order = tuple(selected)
            sync_buttons()

        def render(ids):
            with QSignalBlocker(order):
                order.clear()
                # Keep saved legacy categories distinct. Never silently enable
                # missing entries for users who saved a subset or opted out.
                for key in dict.fromkeys((*ids, *DEFAULT_PRIORITY)):
                    item = QListWidgetItem()
                    item.setData(Qt.ItemDataRole.UserRole, key)
                    item.setFlags(
                        (item.flags() | Qt.ItemFlag.ItemIsDragEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                        & ~Qt.ItemFlag.ItemIsDropEnabled
                    )
                    item.setCheckState(Qt.CheckState.Checked if key in ids else Qt.CheckState.Unchecked)
                    order.addItem(item)
                order.setCurrentRow(0)
            sync_rows()

        def save_priority():
            try:
                draft.commit(self.store, self.account.currentData())
            except (ValueError, RuntimeError, OSError) as exc:
                QMessageBox.warning(dialog, self.tr("未保存"), self.tr(str(exc)))
                return
            dialog.accept()

        order.currentRowChanged.connect(sync_buttons)
        order.itemChanged.connect(sync_rows)
        order.model().rowsMoved.connect(sync_rows)
        reset.clicked.connect(lambda: render(DEFAULT_PRIORITY))
        up.clicked.connect(lambda: order.move_selected(-1))
        down.clicked.connect(lambda: order.move_selected(1))
        details.toggled.connect(lambda checked: details.setText(self.tr("收起星级" if checked else "展开星级")))
        details.toggled.connect(sync_rows)
        save.clicked.connect(save_priority)
        cancel.clicked.connect(dialog.reject)
        render(draft.saved)
        if dialog.exec():
            self.result.setPlainText(self.tr("已保存补位顺序，请重新预览。"))
        dialog.deleteLater()

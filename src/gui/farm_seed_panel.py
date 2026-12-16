"""Reusable Qt panel; does not import or interact with the game."""

from dataclasses import replace

from PySide6.QtCore import QModelIndex, QSignalBlocker, QSize, Qt
from PySide6.QtWidgets import (
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from src.tasks.farm.category_plan import MAX_CUSTOM_QUANTITY, QUANTITY_LABELS, CategoryPreferences, CategoryPreset
from src.tasks.farm.seed_categories import DEFAULT_PRIORITY, PRIORITY_NAMES
from src.tasks.farm.seed_priority_draft import PriorityDraft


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
    def __init__(self):
        super().__init__()
        self.unfinished = None
        self.lineEdit().textEdited.connect(self._remember_number_edit)

    def _remember_number_edit(self, text):
        # Qt may restore the old number before any panel signal on blur,
        # Return or tab hide. Preserve user input independent of Qt's flag.
        self.unfinished = None if self.hasAcceptableInput() else text

    def restore_unfinished(self):
        if self.unfinished is not None:
            edit = self.lineEdit()
            if edit.text() != self.unfinished:
                edit.setText(self.unfinished)
            edit.setModified(True)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.restore_unfinished()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if self.unfinished is None:
            self.lineEdit().setModified(False)
        else:
            self.restore_unfinished()

    def keyPressEvent(self, event):
        if self.unfinished is not None and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.restore_unfinished()
            event.accept()
            return
        super().keyPressEvent(event)

    def stepBy(self, steps):
        if self.unfinished is None:
            super().stepBy(steps)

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
    """Edit saved presets using the same schema as the later planting workflow."""

    def __init__(self, store, *, translate=None, account_error="", choose_store=None):
        super().__init__()
        self.store = store
        self._choose_store = choose_store
        self._translate = translate
        self._account_error = account_error
        self._accounts_read_failed = False
        self.prefs: CategoryPreferences | None = None
        self._editor_account = None
        self._editor_slot = -1
        self._editor_orphaned = False
        self._name = ""
        self._kinds = []
        self._amounts = {}
        self.account = QComboBox(self)
        self.slot = QComboBox(self)
        self.result = QLabel(self)
        self.result.setWordWrap(True)
        self.result.setTextFormat(Qt.TextFormat.PlainText)
        self.save_button = QPushButton(self.tr("保存预设"), self)
        self.save_button.clicked.connect(self.save_preset)
        self._build_editor()
        self.account.currentIndexChanged.connect(self._switch_editor)
        self.slot.currentIndexChanged.connect(self._switch_editor)
        self.reload_accounts()

    def _build_editor(self):
        self._row_order = ()
        self._rebuilding = False
        self._editing_rows = False
        self.setAutoFillBackground(True)
        page = QVBoxLayout(self)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(8)
        self.header = QHBoxLayout()
        page.addLayout(self.header)
        for combo in (self.slot, self.account):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(2)
            combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            combo.setMinimumWidth(92)
        self.account.setAccessibleName("配置账号")
        self.slot.setAccessibleName("选择预设")
        self.rename = QPushButton("重命名", self)
        self.rename.clicked.connect(self._ask_name)
        self.advanced = QPushButton("高级", self)
        menu = QMenu(self.advanced)
        self.advanced.setMenu(menu)
        priority = menu.addAction("补位顺序…", self.edit_priority)
        self.discard_action = menu.addAction("放弃未保存的修改", lambda: self.reload_accounts(discard=True))
        self.discard_action.setVisible(False)
        remove = menu.addAction("删除当前预设…", self.delete_preset)

        def refresh_menu():
            index = self.slot.currentIndex()
            saved = self.prefs is not None and 0 <= index < 5 and self.prefs.presets[index] is not None
            dirty = self._has_unsaved_preset() or self._has_uncommitted_quantity()
            self.discard_action.setVisible(dirty or self._editor_orphaned)
            priority.setEnabled(self.prefs is not None and not self._editor_orphaned)
            remove.setEnabled(saved and not dirty and not self._editor_orphaned)

        menu.aboutToShow.connect(refresh_menu)
        columns = QHBoxLayout()
        columns.setContentsMargins(8, 0, 8 + self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent), 0)
        columns.setSpacing(6)
        self.banner = QLabel("种子排序")
        self.banner.setWordWrap(True)
        for i, label in enumerate((self.banner, QLabel("目标数量"), QLabel("MAX"))):
            if i:
                label.setFixedWidth(98 if i == 1 else 34)
                label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            columns.addWidget(label, int(i == 0))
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
        page.addWidget(self.result)
        self.header.addWidget(self.slot, 1)
        self.header.addWidget(self.account, 1)
        self.header.addWidget(self.rename)
        self.header.addWidget(self.advanced)
        self.header.addWidget(self.save_button)
        self._narrow = None
        self._reflow()

    def _reflow(self):
        narrow = self.width() < 475
        if self._narrow != narrow:
            self._narrow = narrow
            self.header.setDirection(
                QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight
            )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_narrow"):
            self._reflow()

    def _ask_name(self):
        if self._editor_orphaned or not self._finish_quantity_edit():
            self.result.setText(self.tr("请先完成数量编辑，再重命名预设。"))
            return
        editor = self._editor_key()
        name, ok = QInputDialog.getText(self, "重命名", "预设名称", text=self._name)
        if ok and not self._rescope_editor(editor):
            return
        if ok and name.strip() and self.prefs is not None and 0 <= self.slot.currentIndex() < len(self.prefs.presets):
            self._name = name.strip()
            if self.prefs.presets[self.slot.currentIndex()] and not self._editing_rows:
                self.rename_preset()
            else:
                self.slot.setItemText(self.slot.currentIndex(), f"{self.slot.currentIndex() + 1} · {name.strip()}")
                self._preset_edited()

    def _load_rows(self, preset):
        self._rebuilding = True
        self._editing_rows = False
        self._row_order = preset.row_order if preset else ()
        self._fallback_only = preset.fallback_only if preset else ()
        self.rows.clear()
        self.amount_fields = {}
        self.max_fields = {}
        self._max_crops = preset.max_crops if preset else ()
        self.banner.setText("种子排序")
        keys = {QUANTITY_LABELS[k]: k for k in DEFAULT_PRIORITY}
        selected = self._selected_kinds()
        try:
            priority = self.store.load_priority(self.account.currentData()) if self.prefs else ()
        except (ValueError, OSError, RuntimeError):
            priority = ()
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
            line.addStretch(1)
            amount = self.amount_fields[key] = _SeedAmount()
            amount.setFixedWidth(98)
            amount.setStyleSheet("QSpinBox {min-height: 26px; padding:0 20px 0 6px;}")
            backup = bool(preset and kind not in selected and (not self._row_order or kind in self._fallback_only))
            use_max = kind in selected and kind not in self._amounts and kind not in self._max_crops
            amount.setRange(-1 if use_max or backup else 0, MAX_CUSTOM_QUANTITY)
            amount.setSpecialValueText("补位" if backup else "MAX" if use_max else "")
            amount.setValue(self._amounts.get(kind, -1 if use_max or backup else 0) if preset else 100)
            amount.setAccessibleName(PRIORITY_NAMES[key] + "目标数量")
            amount.setToolTip("未勾 MAX 时 0 表示完全不种；旧“补位”行先补缺量，仅额外补格时每格限100颗")
            amount.setKeyboardTracking(False)
            amount.valueChanged.connect(self._rows_changed)
            line.addWidget(amount)
            maximum = self.max_fields[key] = QCheckBox()
            maximum.setAccessibleName(PRIORITY_NAMES[key] + "使用 MAX")
            maximum.setToolTip("勾选后按选中星级弹窗显示的 MAX 取用；取消恢复原数量（0 不种）。旧版特殊值请先改成数字。")
            maximum.setEnabled(amount.value() >= 0)
            maximum.setChecked(kind in self._max_crops)
            amount.setDisabled(maximum.isChecked())
            maximum.toggled.connect(lambda checked, k=key: self._toggle_max(k, checked))
            line.addSpacing(8)
            line.addWidget(maximum)
            line.addSpacing(8)
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDropEnabled)
            item.setSizeHint(QSize(0, max(38, row.sizeHint().height() + 2)))
            self.rows.addItem(item)
            self.rows.setItemWidget(item, row)
        if legacy:
            self.banner.setText("含旧版未识别品类，保留原设置。请改用空预设。")
        self._rebuilding = False

    def _toggle_max(self, key, checked):
        field = self.amount_fields[key]
        if checked and (not self._finish_quantity_edit() or field.value() < 0):
            with QSignalBlocker(self.max_fields[key]):
                self.max_fields[key].setChecked(False)
            self.result.setText("请先输入有效数字再选择 MAX。")
            return
        field.setDisabled(checked)
        self._rows_changed()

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
        self._max_crops = tuple(QUANTITY_LABELS[k] for k in order if self.max_fields[k].isChecked())

        self._kinds.clear()
        self._amounts = {}
        self._fallback_only = tuple(
            QUANTITY_LABELS[k]
            for k in order
            if self.amount_fields[k].value() == -1 and self.amount_fields[k].specialValueText() == "补位"
        )
        for key in order:
            n = self.amount_fields[key].value()
            self.max_fields[key].setEnabled(n >= 0)
            if (n or self.max_fields[key].isChecked()) and QUANTITY_LABELS[key] not in self._fallback_only:
                kind = QUANTITY_LABELS[key]
                self._kinds.append(kind)
                if n > 0:
                    self._amounts[kind] = n
        self._preset_edited()

    def _pending_quantity_edits(self):
        return tuple(
            field
            for field in getattr(self, "amount_fields", {}).values()
            if field.unfinished is not None or field.lineEdit().isModified()
        )

    def _has_uncommitted_quantity(self):
        return bool(self._pending_quantity_edits())

    def _finish_quantity_edit(self):
        fields = self._pending_quantity_edits()
        for field in fields:
            field.restore_unfinished()
        if self._editor_orphaned:
            return not fields
        if any(field.unfinished is not None or not field.hasAcceptableInput() for field in fields):
            return False
        for field in fields:
            field.interpretText()
            field.lineEdit().setModified(False)
        return True

    def _switch_editor(self):
        valid = self._finish_quantity_edit()
        if not valid or self._has_unsaved_preset() or self._editor_orphaned:
            with QSignalBlocker(self.account), QSignalBlocker(self.slot):
                self.account.setCurrentIndex(max(0, self.account.findData(self._editor_account)))
                self.slot.setCurrentIndex(self._editor_slot)
            message = (
                "原账号不可用，草稿保留。恢复账号后保存，或在「高级」中放弃修改。"
                if self._editor_orphaned
                else "未切换：请先保存，或在「高级」中放弃未保存的修改。"
                if valid
                else "请输入有效数量，或在「高级」中放弃未保存的修改。"
            )
            self.result.setText(self.tr(message))
            return
        if self.account.currentData() != self._editor_account:
            self.load()
        else:
            self.fill()

    def _hold_account_draft(self, message):
        self._editor_orphaned = True
        self.save_button.setEnabled(False)
        self.rename.setEnabled(False)
        self.result.setText(self.tr(message))

    def _editor_key(self):
        return self.store, self.account.currentData(), self.slot.currentIndex(), self.prefs

    def _check_account_scope(self):
        if self._choose_store is None:
            return
        try:
            matched = self._choose_store() is self.store and self.account.currentData() in self.store.accounts()
        except (ValueError, RuntimeError, OSError):
            self.reload_accounts()
            raise
        if not matched:
            self.reload_accounts()
            raise ValueError("账号归属已变化，未写入原草稿或新预设。")

    def _rescope_editor(self, editor):
        try:
            self._check_account_scope()
            if self._editor_key() != editor:
                raise ValueError("预设归属已变化，未应用刚才的操作。")
        except (ValueError, RuntimeError, OSError) as exc:
            self.result.setText(self.tr(str(exc)))
            return False
        return True

    def reload_accounts(self, *, discard=False):
        valid = discard or self._finish_quantity_edit()
        keep = not discard and (not valid or self._has_unsaved_preset() or self._editor_orphaned)
        before = self._editor_account if keep else self.account.currentData()
        try:
            if self._account_error:
                raise ValueError(self._account_error)
            store = self._choose_store() if self._choose_store else self.store
            if store is not self.store:
                if keep:
                    self._hold_account_draft("预设归属已变化，草稿仍保留。恢复原账号配置后保存，或在「高级」中放弃修改。")
                    return
                before = None
            accounts = store.accounts()
            self.store = store
            if self._accounts_read_failed and not keep and not before:
                before = None
            self._accounts_read_failed = False
        except (ValueError, RuntimeError, OSError) as exc:
            self._accounts_read_failed = True
            if keep:
                self._hold_account_draft("账号配置无法确认，原草稿仍保留，暂不能保存。")
                return
            with QSignalBlocker(self.account):
                self.account.clear()
                self.account.addItem(self.tr("请选择账号"), "")
            self.load()
            self.result.setText(str(exc) or self.tr("账号配置无法确认，未更改预设。"))
            return
        with QSignalBlocker(self.account):
            self.account.clear()
            self.account.addItem(self.tr("请选择账号"), "")
            for key, label in accounts.items():
                self.account.addItem(label, key)
            index = 1 if before is None and self.account.count() == 2 else max(0, self.account.findData(before))
            self.account.setCurrentIndex(index)
        if keep:
            # Retain the original optimistic baseline; never save to another scope.
            if before != self.account.currentData():
                self._hold_account_draft("原账号不可用，草稿仍保留，暂不能保存。")
                return
            self._editor_orphaned = False
            self.save_button.setEnabled(True)
            self.rename.setEnabled(True)
            if not valid:
                self.result.setText(self.tr("请输入有效数量后再保存。"))
            else:
                self._preset_edited()
            return
        self.load()

    def _has_unsaved_preset(self):
        index = self._editor_slot
        if self.prefs is None or not 0 <= index < len(self.prefs.presets):
            return False
        saved = self.prefs.presets[index]
        if hasattr(self, "rows"):
            if not saved:
                return self._editing_rows or self._name != f"预设 {index + 1}"
            if (
                saved.row_order != self._row_order
                or saved.fallback_only != self._fallback_only
                or saved.max_crops != self._max_crops
            ):
                return True
        baseline = (saved.name, saved.kinds, dict(saved.amounts)) if saved else ("", (), {})
        return (self._name, self._selected_kinds(), self._amounts) != baseline

    def load(self):
        self._editor_orphaned = False
        self.prefs = None
        message = self.tr("请先在账号配置中登记账号，再选择预设归属。")
        if self.account.currentData():
            try:
                self.prefs = self.store.load(self.account.currentData())
                message = self.tr("选择一个位置编辑，保存后可切换。")
            except (ValueError, RuntimeError, OSError) as exc:
                message = str(exc)

        self.save_button.setEnabled(self.prefs is not None)
        self.rename.setEnabled(self.prefs is not None)
        self.update_slots()
        if hasattr(self, "rows") and self.prefs:
            message = (
                "拖动调整优先级，未勾 MAX 时 0 不种也不补位。"
                if self.prefs.presets[self.slot.currentIndex()]
                else "空预设默认每种 100 颗；数量 0 且未勾 MAX 时不种。"
            )
        self.result.setText(message)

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
        self._editor_account = self.account.currentData()
        index = self._editor_slot = self.slot.currentIndex()
        preset = self.prefs.presets[index] if self.prefs and index >= 0 else None

        self._name = preset.name if preset else ""
        self._amounts = dict(preset.amounts) if preset else {}
        self._kinds = list(preset.kinds) if preset else []
        self._load_rows(preset)
        self.result.clear()
        if hasattr(self, "rows") and not preset and self.prefs:
            self.result.setText("空预设默认每种 100 颗；数量 0 且未勾 MAX 时不种。")

    def tr(self, message: str, /, disambiguation: str | None = None, n: int = -1) -> str:
        if self._translate is not None and disambiguation is None and n == -1:
            return self._translate(message)
        return super().tr(message, disambiguation, n)

    def _selected_kinds(self):
        return tuple(self._kinds)

    def _preset_edited(self, *_):
        if self.prefs is not None:
            self.result.setText("顺序、数量或 MAX 已修改，尚未保存。")

    def _edit(self, preset):
        try:
            self._check_account_scope()
            account = self.account.currentData()
            slot = self.slot.currentIndex() + 1
            if self.prefs is None or self._editor_orphaned or not 1 <= slot <= 5:
                raise ValueError(self.tr("请先选择预设位置。"))
            self.store.save_slot(account, slot, preset, expected=self.prefs.presets[slot - 1])
            self.load()
            self.result.setText(self.tr("预设已保存。"))
        except (ValueError, RuntimeError, OSError) as exc:
            self.result.setText(self.tr(str(exc)))

    def rename_preset(self):
        if self._editor_orphaned or not self._finish_quantity_edit():
            return
        index = self.slot.currentIndex()
        saved = self.prefs.presets[index] if self.prefs and index >= 0 else None
        if saved is None:
            return
        if (
            self._selected_kinds() != saved.kinds
            or self._amounts != dict(saved.amounts)
            or self._max_crops != saved.max_crops
            or (
                hasattr(self, "rows")
                and (self._fallback_only != saved.fallback_only or self._row_order != saved.row_order)
            )
        ):
            self.result.setText(self.tr("品类或数量有未保存的修改，请先保存或重新选择预设。"))
            return
        try:
            self._edit(replace(saved, name=self._name.strip()))
        except ValueError as exc:
            self.result.setText(self.tr(str(exc)))

    def save_preset(self):
        if self._editor_orphaned:
            self.result.setText(self.tr("原账号不可用，草稿仍保留，暂不能保存。"))
            return
        if not self._finish_quantity_edit():
            self.result.setText(self.tr("请输入有效数量后再保存。"))
            return
        if (
            hasattr(self, "rows")
            and self.prefs
            and not self.prefs.presets[self.slot.currentIndex()]
            and not self._editing_rows
        ):
            self._rows_changed()
        try:
            preset = self._draft_preset()
        except ValueError as exc:
            self.result.setText(self.tr(str(exc)))
            return
        self._edit(preset)

    def _draft_preset(self):
        kinds = self._selected_kinds()
        if any(kind not in QUANTITY_LABELS.values() for kind in kinds):
            raise ValueError("旧预设包含未知品类，未覆盖原设置。请先明确移除未知项或取消修改。")
        amounts = tuple((name, self._amounts[name]) for name in kinds if name in self._amounts)
        return CategoryPreset(
            self._name.strip(), kinds, amounts, self._row_order, self._fallback_only, self._max_crops
        )

    def delete_preset(self):
        editor = self._editor_key()
        if (
            QMessageBox.question(self, self.tr("删除预设"), self.tr("仅清空当前账号的这个预设，不改游戏库存。继续吗？"))
            == QMessageBox.StandardButton.Yes
            and self._rescope_editor(editor)
        ):
            self._edit(None)

    def edit_priority(self):
        try:
            self._check_account_scope()
            editor = self._editor_key()
            account = self.account.currentData()
            draft = PriorityDraft(account, self.store.load_priority(account))
        except (ValueError, RuntimeError, OSError) as exc:
            self.result.setText(self.tr("无法读取补位顺序，未修改配置：{error}").format(error=exc))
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
        layout.addLayout(controls)
        layout.addWidget(QLabel(self.tr("Alt + ↑ / ↓ 移动所选品类。")))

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
                    item.setText(f"  ⠿    {i + 1:02}     {name}")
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
            if not self._rescope_editor(editor):
                dialog.reject()
                return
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
        save.clicked.connect(save_priority)
        cancel.clicked.connect(dialog.reject)
        render(draft.saved)
        if dialog.exec():
            self.result.setText(self.tr("已保存补位顺序。"))
        dialog.deleteLater()

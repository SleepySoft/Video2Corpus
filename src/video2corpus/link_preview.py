from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout

from .online import Collection, Entry, LinkPreview, entry_key


class PreviewDialog(QDialog):
    def __init__(self, results: list[tuple[int, str, LinkPreview | str]], queued: set[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("网络链接 · 选择加入范围")
        self.resize(880, 560)
        self.queued = queued
        self.link_choices: dict[QTreeWidgetItem, list[tuple[QTreeWidgetItem, Entry]]] = {}
        self.group_choices: dict[str, list[tuple[QTreeWidgetItem, Entry]]] = {}
        self.covered: dict[QTreeWidgetItem, tuple[Qt.CheckState, str]] = {}
        self.groups: dict[str, QTreeWidgetItem] = {}
        self.links_to_groups: dict[QTreeWidgetItem, str] = {}
        layout = QVBoxLayout(self)
        hint = QLabel("这里只预览，不下载。默认选中当前视频或分 P。合集勾选项按合集顺序入队，"
                      "同一分 P 不再单独勾选。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["链接与可选任务", "范围 / 提示"])
        self.tree.setColumnWidth(0, 445)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        layout.addWidget(self.tree, 1)

        collections: dict[str, Collection] = {}
        mentions = 0
        for line, url, result in results:
            if isinstance(result, str):
                title = QTreeWidgetItem(self.tree, [f"第 {line} 行 · 解析失败", result])
                title.setToolTip(0, url)
                title.setToolTip(1, result)
                continue
            detail = self.scope_label(result)
            if result.collection is not None:
                collection = result.collection
                mentions += 1
                previous = collections.get(collection.id)
                if previous is None or len(collection.entries) > len(previous.entries):
                    collections[collection.id] = collection
                detail += f" · 所属合集：{collection.title}（{len(collection.entries)} 条）"
            if result.warning:
                detail += " · " + result.warning
            title = QTreeWidgetItem(self.tree, [f"第 {line} 行 · {result.title}", detail])
            title.setToolTip(0, url)
            title.setToolTip(1, detail)
            if result.collection is not None:
                self.links_to_groups[title] = result.collection.id
            if len(result.entries) > 1:
                title.setFlags(title.flags() | Qt.ItemFlag.ItemIsAutoTristate | Qt.ItemFlag.ItemIsUserCheckable)
                title.setCheckState(0, Qt.CheckState.Unchecked)
            choices = self.link_choices[title] = []
            for entry in result.entries:
                self.add_choice(choices, title, entry, entry == result.default,
                                "当前 / 默认" if entry == result.default else "")
            title.setExpanded(True)

        for collection in collections.values():
            group = QTreeWidgetItem(self.tree, [f"合集 · {collection.title}",
                                               f"{len(collection.entries)} 条视频 · 展开选择（多 P 成员取 P1）"])
            group.setFlags(group.flags() | Qt.ItemFlag.ItemIsAutoTristate | Qt.ItemFlag.ItemIsUserCheckable)
            group.setCheckState(0, Qt.CheckState.Unchecked)
            self.groups[collection.id] = group
            choices = self.group_choices[collection.id] = []
            for entry in collection.entries:
                self.add_choice(choices, group, entry, False)

        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.summary = QLabel()
        controls.addWidget(self.summary, 1)
        self.show_collection = QPushButton("展开所属合集")
        self.show_collection.setEnabled(False)
        self.show_collection.clicked.connect(self.expand_selected_collection)
        controls.addWidget(self.show_collection)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        controls.addWidget(cancel)
        self.confirm = QPushButton("加入队列")
        self.confirm.setObjectName("primary")
        self.confirm.clicked.connect(self.accept)
        controls.addWidget(self.confirm)
        self.mentions = mentions
        self.tree.itemChanged.connect(self.refresh)
        self.tree.currentItemChanged.connect(
            lambda current, _previous: self.show_collection.setEnabled(current in self.links_to_groups))
        self.refresh()

    @staticmethod
    def scope_label(result: LinkPreview) -> str:
        if result.current_part is not None:
            if len(result.entries) == 1:
                return "单 P"
            return f"当前 P{result.current_part} / 共 {len(result.entries)} P · 勾选父项可选全部"
        return "当前视频" if result.default is not None else f"列表 · {len(result.entries)} 项（未预选）"

    def add_choice(self, choices: list[tuple[QTreeWidgetItem, Entry]], parent: QTreeWidgetItem,
                   entry: Entry, checked: bool, detail: str = "") -> None:
        exists = entry_key(entry) in self.queued
        child = QTreeWidgetItem(parent, [entry.title, "已在队列" if exists else detail])
        child.setToolTip(0, entry.locator)
        if exists:
            child.setDisabled(True)
        else:
            child.setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            choices.append((child, entry))

    def selected_collections(self) -> dict[str, list[Entry]]:
        return {group: [entry for item, entry in choices if item.checkState(0) == Qt.CheckState.Checked]
                for group, choices in self.group_choices.items()}

    def selected_entries(self) -> list[Entry]:
        collections = self.selected_collections()
        covered_keys = {entry_key(entry) for entries in collections.values() for entry in entries}
        selected: dict[str, Entry] = {}
        for parent, choices in self.link_choices.items():
            group = self.links_to_groups.get(parent)
            if group is not None:
                # Insert the collection at its first referring link, in platform order.
                for entry in collections.pop(group, []):
                    selected.setdefault(entry_key(entry), entry)
            for item, entry in choices:
                key = entry_key(entry)
                if key not in covered_keys and item.checkState(0) == Qt.CheckState.Checked:
                    selected.setdefault(key, entry)
        return list(selected.values())

    def refresh(self) -> None:
        covered_keys = {entry_key(entry): self.groups[group].text(0)
                        for group, entries in self.selected_collections().items() for entry in entries}
        with QSignalBlocker(self.tree):
            for choices in self.link_choices.values():
                for item, entry in choices:
                    collection = covered_keys.get(entry_key(entry))
                    if collection is not None:
                        if item not in self.covered:
                            self.covered[item] = (item.checkState(0), item.text(1))
                            item.setData(0, Qt.ItemDataRole.CheckStateRole, None)
                            item.setDisabled(True)
                        item.setText(1, f"已随{collection}选中")
                    elif item in self.covered:
                        state, detail = self.covered.pop(item)
                        item.setCheckState(0, state)
                        item.setDisabled(False)
                        item.setText(1, detail)
        count = len(self.selected_entries())
        self.summary.setText(f"已选 {count} 个新任务（去重后） · {self.mentions} 条链接属于已识别合集")
        self.confirm.setEnabled(count > 0)

    def expand_selected_collection(self) -> None:
        group_id = self.links_to_groups.get(self.tree.currentItem())
        if group_id is not None:
            group = self.groups[group_id]
            group.setExpanded(True)
            self.tree.setCurrentItem(group)
            self.tree.scrollToItem(group)

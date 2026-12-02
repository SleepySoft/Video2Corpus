from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
import sys
from threading import Event

from PySide6.QtCore import QModelIndex, QSettings, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QColor, QCloseEvent, QDesktopServices, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QStyledItemDelegate, QStyleOptionViewItem, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .link_preview import PreviewDialog
from .online import Entry, LinkPreview, entry_key, local_entries, materialize, preview_link, web_url
from .pipeline import Options, PROCESS_ERRORS, Result, run
from .progress import Progress
from .runtime import Cancelled, app_home, check_cancel

STYLE = """
QMainWindow, QDialog { background: #edf2f8; color: #172941; font-family: "Microsoft YaHei UI", sans-serif; }
QWidget { font-size: 13px; }
QLabel { color: #253a53; }
QFrame#hero { background: #142a47; border-radius: 14px; }
QFrame#hero QLabel { color: #e6effc; }
QLabel#brand { font-size: 27px; font-weight: 700; color: white; }
QFrame#panel { background: white; border: 1px solid #dce5ef; border-radius: 12px; }
QLabel#heading { font-size: 17px; font-weight: bold; color: #162944; }
QLabel#muted { color: #516681; }
QPushButton, QComboBox { color: #223b59; padding: 7px 12px; background: #f4f7fb;
    border: 1px solid #d6e0ed; border-radius: 7px; }
QPushButton:hover { background: #e7effb; }
QPushButton#primary { background: #215ee8; color: white; border-color: #215ee8; font-weight: bold; }
QPushButton#primary:hover { background: #174dc9; }
QPushButton:disabled { background: #f1f3f6; color: #687789; border-color: #e2e8ef; }
QPlainTextEdit, QLineEdit { background: #f7f9fd; color: #142a47; border: 1px solid #d6e0ed;
    border-radius: 7px; padding: 7px; }
QTableWidget { background: white; alternate-background-color: #f6f9fd; color: #192d49;
    border: 1px solid #dbe5f1; border-radius: 7px; selection-background-color: #d3e2ff;
    selection-color: #172b45; }
QHeaderView::section { border: 0; background: #eaf0f9; color: #294361; font-weight: bold; padding: 8px; }
QProgressBar { background: #e7eef9; border: 0; border-radius: 4px; max-height: 7px; }
QProgressBar::chunk { background: #215ee8; border-radius: 4px; }
"""

STAGES = {
    "download": ("下载音频", 0, 20, "bytes"),
    "prepare": ("检查媒体与工具", 20, 23, ""),
    "audio": ("准备播放音频", 23, 35, "time"),
    "source": ("检查原文字幕", 35, 38, ""),
    "asr": ("本地语音转写", 38, 73, "time"),
    "align": ("对齐字幕", 73, 76, ""),
    "ollama": ("Ollama 补译", 76, 89, "句"),
    "translate": ("内置翻译", 89, 95, "句"),
    "publish": ("发布学习包", 95, 99, "步"),
}


def describe_progress(event: Progress) -> tuple[int, str]:
    title, start, end, unit = STAGES[event.stage]
    total = event.total
    done = min(event.done, total) if total else event.done
    percent = start + (end - start) * done // total if total else start
    if unit == "bytes":
        counter = f"{done / 1048576:.1f}" + (f" / {total / 1048576:.1f}" if total else "") + " MiB"
    elif unit == "time":
        def clock(ms: int) -> str:
            minutes, milliseconds = divmod(ms, 60_000)
            return f"{minutes:02}:{milliseconds / 1000:04.1f}"
        counter = clock(done) + (f" / {clock(total)}" if total else "")
    elif unit and total:
        counter = f"{done} / {total} {unit}"
    else:
        counter = ""
    if total is None:
        counter = f"{counter} · 总量未知" if counter and done else "计算中"
    return percent, f"{title} · {counter}"


@dataclass
class Item:
    entry: Entry
    state: str = "待处理"
    detail: str = ""
    result: Result | None = None
    source: Path | None = None
    target: Path | None = None
    percent: int = 0


class Worker(QThread):
    found = Signal(object)
    preview = Signal(object)
    notice = Signal(int, str, str)
    progress = Signal(int, object)
    completed = Signal(int, object)
    log = Signal(str)

    def __init__(self, work: Callable[["Worker"], None], parent: QWidget):
        super().__init__(parent)
        self.work = work
        self.cancel = Event()

    def run(self) -> None:
        try:
            self.work(self)
        except Cancelled:
            self.log.emit("已停止，完成的学习包不会被删除。")
        except PROCESS_ERRORS as error:
            self.log.emit(str(error))


class ProgressCellDelegate(QStyledItemDelegate):
    def updateEditorGeometry(self, editor: QWidget, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        # Use the whole cell rather than the style's asymmetrically inset text area.
        editor.setGeometry(option.rect)


class Window(QMainWindow):
    def __init__(self, root: Path | None = None):
        super().__init__()
        self.root = root or app_home()
        self.settings = QSettings(str(self.root / "desktop.ini"), QSettings.Format.IniFormat)
        self.worker: Worker | None = None
        self.items: list[Item] = []
        self.link_results: list[tuple[int, str, LinkPreview | str]] | None = None
        self.batch: tuple[int, ...] = ()
        self.closing = False
        self.setWindowTitle("VideoStudy · 视频语言学习工作台")
        self.resize(1100, 760)
        self.setMinimumSize(820, 650)
        self.setAcceptDrops(True)
        self.setStyleSheet(STYLE)

        page = QWidget()
        self.setCentralWidget(page)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)
        hero, header = self.panel("hero")
        brand = QLabel("VideoStudy")
        brand.setObjectName("brand")
        header.addWidget(brand)
        header.addWidget(QLabel("视频语言学习工作台   /   导入媒体 · 生成双语材料 · 离线逐句回听"))
        layout.addWidget(hero)

        imports, controls = self.panel("panel", "01  添加媒体")
        self.links = QPlainTextEdit()
        self.links.setPlaceholderText("每行一个链接：Bilibili 视频、分 P、合集，或直链音视频\n也可以把本地文件和目录拖到窗口")
        self.links.setFixedHeight(86)
        controls.addWidget(self.links)
        row = QHBoxLayout()
        controls.addLayout(row)
        self.add_links = self.button(row, "解析链接", self.parse_links, primary=True)
        self.add_files = self.button(row, "添加文件", self.pick_files)
        self.add_folder = self.button(row, "添加目录", self.pick_folder)
        row.addStretch()
        self.language = QComboBox()
        for label, code in (("原文：自动", "auto"), ("原文：英语", "en"), ("原文：日语", "ja"),
                            ("原文：中文", "zh"), ("原文：韩语", "ko")):
            self.language.addItem(label, code)
        index = self.language.findData(self.settings.value("source_language", "auto"))
        self.language.setCurrentIndex(max(0, index))
        row.addWidget(self.language)
        self.advanced = self.button(row, "输出与模型设置…", self.edit_settings)
        layout.addWidget(imports)

        queue, jobs = self.panel("panel", "02  任务队列")
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["处理", "媒体 / 来源", "状态", "阶段或结果", "进度（估算）", "资源目录"])
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setItemDelegateForColumn(4, ProgressCellDelegate(self.table))
        self.table.verticalHeader().setDefaultSectionSize(35)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 55)
        self.table.setColumnWidth(2, 94)
        self.table.setColumnWidth(4, 115)
        self.table.setColumnWidth(5, 96)
        self.table.itemSelectionChanged.connect(self.refresh_buttons)
        self.table.cellDoubleClicked.connect(lambda _r, column: self.open_result() if column < 5 else None)
        jobs.addWidget(self.table, 1)
        self.counts = QLabel()
        self.counts.setObjectName("muted")
        jobs.addWidget(self.counts)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setValue(0)
        jobs.addWidget(self.bar)
        actions = QHBoxLayout()
        jobs.addLayout(actions)
        self.start = self.button(actions, "开始勾选项", self.start_queue, primary=True)
        self.stop = self.button(actions, "停止", self.request_cancel)
        self.retry = self.button(actions, "重试失败项", lambda: self.start_queue(failed=True))
        self.retranslate = self.button(actions, "重试补译", self.retry_translation)
        self.subtitles = self.button(actions, "指定字幕…", self.pick_subtitles)
        self.remove = self.button(actions, "移除所选", self.remove_selected)
        actions.addStretch()
        self.open = self.button(actions, "打开学习包", self.open_result)
        self.table.itemChanged.connect(lambda item: self.refresh_buttons() if item.column() == 0 else None)
        layout.addWidget(queue, 1)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFixedHeight(84)
        self.log.document().setMaximumBlockCount(200)
        self.log.setPlaceholderText("链接解析、任务日志和失败原因显示在这里")
        layout.addWidget(self.log)
        self.update_summary()

    def panel(self, name: str, heading: str = "") -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName(name)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(15, 11, 15, 11)
        if heading:
            title = QLabel(heading)
            title.setObjectName("heading")
            layout.addWidget(title)
        return frame, layout

    @staticmethod
    def button(row, text: str, action: Callable, *, primary: bool = False) -> QPushButton:
        button = QPushButton(text)
        if primary:
            button.setObjectName("primary")
        button.clicked.connect(lambda: action())
        row.addWidget(button)
        return button

    def output_override(self) -> Path | None:
        saved = self.settings.value("output", "")
        if saved and Path(saved) != Path.home() / "VideoStudy Library":
            return Path(saved)
        return None

    def output_folder(self) -> Path:
        override = self.output_override()
        if override is not None:
            return override
        if getattr(sys, "frozen", False):
            return Path(sys.executable).resolve().parent / "output"
        project = Path(__file__).resolve().parents[2]
        return (project if (project / "pyproject.toml").is_file() else Path.cwd()) / "output"

    def edit_settings(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("输出与模型设置")
        dialog.resize(650, 200)
        form = QFormLayout(dialog)
        values = {}
        for key, title, default, folder in (
            ("output", "学习包目录", "", True),
            ("asr", "本地语音识别模型", "", True),
            ("ollama", "本地 Ollama 模型名", "", False),
            ("target", "目标语言标签", "zh-Hans", False),
            ("ffmpeg", "FFmpeg 二进制目录", "", True),
        ):
            if key == "ffmpeg" and getattr(sys, "frozen", False):
                continue
            field = QLineEdit(str(self.output_override() or "") if key == "output"
                              else str(self.settings.value(key, default)))
            if key == "output":
                field.setPlaceholderText(str(self.output_folder()))
            if key == "asr":
                field.setPlaceholderText("留空使用发布包内置模型")
            if key == "ollama":
                field.setPlaceholderText("留空使用内置基础翻译；填写后优先使用 Ollama")
            values[key] = field
            if folder:
                box = QWidget()
                row = QHBoxLayout(box)
                row.setContentsMargins(0, 0, 0, 0)
                row.addWidget(field)

                def browse(f=field, caption=title, is_output=key == "output"):
                    start = f.text() or (str(self.output_folder().parent) if is_output else "")
                    path = QFileDialog.getExistingDirectory(dialog, caption, start)
                    if path:
                        f.setText(path)

                self.button(row, "浏览…", browse)
                form.addRow(title, box)
            else:
                form.addRow(title, field)
        controls = QHBoxLayout()
        controls.addStretch()
        self.button(controls, "取消", dialog.reject)
        self.button(controls, "保存", dialog.accept, primary=True)
        form.addRow(controls)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            for name, field in values.items():
                self.settings.setValue(name, field.text().strip())
            self.settings.sync()

    def defaults(self) -> Options:
        def folder(name: str) -> Path | None:
            text = self.settings.value(name, "")
            return Path(text) if text else None
        return Options(Path(), self.output_folder(),
                       source_language=self.language.currentData(),
                       target_language=str(self.settings.value("target", "zh-Hans")),
                       asr_model=folder("asr"), ffmpeg_bin=folder("ffmpeg"),
                       ollama_model=self.settings.value("ollama", "") or None)

    def pick_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "添加本地音视频")
        self.add_local(files)

    def pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "添加媒体目录")
        if folder:
            self.add_local([folder])

    def add_local(self, paths: list[str]) -> None:
        if not paths or self.worker is not None:
            return

        def work(worker: Worker) -> None:
            for path in paths:
                check_cancel(worker.cancel)
                try:
                    entries = local_entries([path])
                    if not entries:
                        worker.log.emit(f"未找到可用媒体：{path}")
                    worker.found.emit(entries)
                except PROCESS_ERRORS as error:
                    worker.log.emit(str(error))
        self.begin(work)

    def parse_links(self) -> None:
        links = [(number, line.strip()) for number, line in enumerate(self.links.toPlainText().splitlines(), 1)
                 if line.strip()]
        if not links:
            self.log.appendPlainText("请先粘贴链接，每行一个。")
            return

        def work(worker: Worker) -> None:
            results: list[tuple[int, str, LinkPreview | str]] = []
            seen: dict[str, LinkPreview | str] = {}
            for number, link in links:
                check_cancel(worker.cancel)
                if link not in seen:
                    worker.log.emit(f"正在解析第 {number} 行链接…")
                    try:
                        seen[link] = preview_link(link, worker.cancel)
                    except Cancelled:
                        raise
                    except PROCESS_ERRORS as error:
                        seen[link] = str(error)
                results.append((number, link, seen[link]))
            check_cancel(worker.cancel)
            worker.preview.emit(results)
        self.begin(work)

    def collect_preview(self, results: list[tuple[int, str, LinkPreview | str]]) -> None:
        self.link_results = results

    def append_entries(self, entries: list[Entry]) -> None:
        known = {entry_key(item.entry) for item in self.items}
        for entry in entries:
            identity = entry_key(entry)
            if identity in known:
                continue
            known.add(identity)
            row = self.table.rowCount()
            item = Item(entry)
            self.items.append(item)
            self.table.insertRow(row)
            checkbox = QTableWidgetItem()
            checkbox.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
            checkbox.setCheckState(Qt.CheckState.Checked)
            self.table.setItem(row, 0, checkbox)
            title = QTableWidgetItem(("在线  ·  " if web_url(entry.locator) else "本地  ·  ") + entry.title)
            title.setToolTip(entry.locator)
            self.table.setItem(row, 1, title)
            bar = QProgressBar()
            bar.setStyleSheet("QProgressBar { max-height: 18px; color: #172941; }"
                              "QProgressBar::chunk { background: #89abff; }")
            bar.setFixedHeight(18)
            bar.setAlignment(Qt.AlignmentFlag.AlignCenter)
            bar.setRange(0, 100)
            bar.setValue(0)
            cell = QWidget()
            layout = QHBoxLayout(cell)
            layout.setContentsMargins(6, 0, 6, 0)
            layout.addWidget(bar, 1, Qt.AlignmentFlag.AlignVCenter)
            self.table.setCellWidget(row, 4, cell)
            directory = QPushButton("打开目录")
            directory.setToolTip("打开此任务的音频、字幕、语料和网页所在目录")
            directory.setEnabled(False)
            directory.clicked.connect(lambda _checked=False, owner=item: self.open_directory(owner))
            self.table.setCellWidget(row, 5, directory)
            self.set_state(row, "待处理", "")
        self.update_summary()

    def start_queue(self, *, failed: bool = False) -> None:
        defaults = self.defaults()
        self.settings.setValue("source_language", defaults.source_language)
        states = {"失败", "已停止"} if failed else {"待处理", "失败", "已停止"}
        queue = [(i, item.entry, item.source, item.target) for i, item in enumerate(self.items)
                 if item.state in states and (failed or self.table.item(i, 0).checkState() == Qt.CheckState.Checked)]
        if not queue:
            self.log.appendPlainText("没有符合条件的任务。")
            return

        def work(worker: Worker) -> None:
            for i, entry, source, target in queue:
                check_cancel(worker.cancel)
                worker.notice.emit(i, "进行中", "读取输入 / 检查缓存")
                def report(event: Progress) -> None:
                    worker.progress.emit(i, event)
                try:
                    options = materialize(entry, replace(defaults, subtitle=source, target_subtitle=target),
                                          self.root, worker.cancel, report)
                    title = entry.title if web_url(entry.locator) else options.input.stem
                    options = replace(options, queue_number=i + 1, display_title=title)
                    result = run(options, self.root, worker.cancel, lambda _step: None, report=report)
                except Cancelled:
                    worker.notice.emit(i, "已停止", "可再次开始，已保存的检查点会被复用。")
                    raise
                except PROCESS_ERRORS as error:
                    worker.notice.emit(i, "失败", str(error))
                    worker.log.emit(f"{entry.title}：{error}")
                else:
                    worker.completed.emit(i, result)
        self.begin(work, tuple(row for row, *_ in queue))

    def begin(self, work: Callable[[Worker], None], batch: tuple[int, ...] = ()) -> None:
        if self.worker is not None:
            return
        self.worker = Worker(work, self)
        self.worker.found.connect(self.append_entries)
        self.worker.preview.connect(self.collect_preview)
        self.worker.notice.connect(self.set_state)
        self.worker.progress.connect(self.set_progress)
        self.worker.completed.connect(self.completed)
        self.worker.log.connect(self.log.appendPlainText)
        self.worker.finished.connect(self.finished)
        self.batch = batch
        for row in batch:
            self.set_percent(row, 0)
        self.bar.setRange(0, 100 if batch else 0)
        self.update_summary()
        self.refresh_buttons()
        self.worker.start()

    def set_state(self, row: int, state: str, detail: str) -> None:
        self.items[row].state = state
        self.items[row].detail = detail
        status = QTableWidgetItem(state)
        status.setForeground(QColor({"待处理": "#516681", "进行中": "#215ee8", "已完成": "#137151",
                                      "失败": "#b32736", "已停止": "#9b520d"}[state]))
        self.table.setItem(row, 2, status)
        self.set_detail(row, detail)
        if state == "已完成":
            self.set_percent(row, 100)
        elif state == "待处理":
            self.set_percent(row, 0)
        self.update_summary()

    def set_detail(self, row: int, detail: str) -> None:
        self.items[row].detail = detail
        text = QTableWidgetItem(detail)
        text.setToolTip(detail)
        self.table.setItem(row, 3, text)

    def set_percent(self, row: int, percent: int) -> None:
        self.items[row].percent = percent
        cell = self.table.cellWidget(row, 4)
        if cell is not None:
            bar = cell.findChild(QProgressBar)
            if bar is not None:
                bar.setValue(percent)

    def set_progress(self, row: int, event: Progress) -> None:
        percent, detail = describe_progress(event)
        item = self.items[row]
        self.set_percent(row, max(percent, item.percent))
        if detail != item.detail:
            self.set_detail(row, detail)
        self.update_batch()

    def completed(self, row: int, result: Result) -> None:
        self.items[row].result = result
        button = self.table.cellWidget(row, 5)
        if isinstance(button, QPushButton):
            button.setEnabled(True)
        label = {"bilingual": "双语", "partial_bilingual": "部分双语", "source_only": "仅原文"}[result.status]
        self.set_state(row, "已完成", f"{label} · {result.translated}/{result.total} 句有译文")
        for warning in result.warnings:
            self.log.appendPlainText(f"{self.items[row].entry.title}：{warning}")

    def update_summary(self) -> None:
        done = sum(item.state == "已完成" for item in self.items)
        failed = sum(item.state == "失败" for item in self.items)
        self.summary = f"{len(self.items)} 项  ·  {done} 已完成  ·  {failed} 失败"
        self.update_batch()
        self.refresh_buttons()

    def update_batch(self) -> None:
        if not self.batch:
            self.counts.setText(self.summary)
            return
        finished = sum(self.items[row].state in {"已完成", "失败"} for row in self.batch)
        progress = sum(100 if self.items[row].state in {"已完成", "失败"} else self.items[row].percent
                       for row in self.batch) // len(self.batch)
        self.bar.setValue(progress)
        self.counts.setText(f"{self.summary}  |  本批已处理 {finished}/{len(self.batch)} · 估算 {progress}%")

    def refresh_buttons(self) -> None:
        busy = self.worker is not None
        for widget in (self.links, self.add_links, self.add_files, self.add_folder, self.advanced, self.language):
            widget.setEnabled(not busy)
        row = self.table.currentRow()
        self.start.setEnabled(not busy and any(item.state in {"待处理", "失败", "已停止"}
                              and (checkbox := self.table.item(i, 0)) is not None
                              and checkbox.checkState() == Qt.CheckState.Checked for i, item in enumerate(self.items)))
        self.stop.setEnabled(self.worker is not None and not self.worker.cancel.is_set())
        self.retry.setEnabled(not busy and any(item.state in {"失败", "已停止"} for item in self.items))
        self.retranslate.setEnabled(not busy and row >= 0 and self.items[row].result is not None)
        self.remove.setEnabled(not busy and row >= 0)
        self.subtitles.setEnabled(not busy and row >= 0)
        self.open.setEnabled(row >= 0 and self.items[row].result is not None)

    def retry_translation(self) -> None:
        row = self.table.currentRow()
        result = self.items[row].result if row >= 0 else None
        if result is None:
            return
        # A blank desktop setting clears the saved model; None would retain it.
        defaults = self.defaults()
        model = defaults.ollama_model or ""

        def work(worker: Worker) -> None:
            worker.notice.emit(row, "进行中", "准备补译")
            try:
                updated = run(None, self.root, worker.cancel, lambda _step: None, previous=result.run_id,
                              ollama_override=model, queue_output=(defaults.output, row + 1),
                              report=lambda event: worker.progress.emit(row, event))
            except Cancelled:
                worker.notice.emit(row, "已完成", "已取消补译，仍可打开上一次学习包。")
                raise
            except PROCESS_ERRORS as error:
                worker.notice.emit(row, "已完成", "补译未成功，仍可打开上一次学习包。")
                worker.log.emit(str(error))
            else:
                worker.completed.emit(row, updated)
        self.begin(work, (row,))

    def pick_subtitles(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        item = self.items[row]
        for role, name in (("source", "原文"), ("target", "译文")):
            path, _ = QFileDialog.getOpenFileName(self, f"为 {item.entry.title} 选择{name}字幕（可跳过）",
                                                   filter="字幕 (*.srt *.vtt)")
            if path:
                setattr(item, role, Path(path))
        self.set_state(row, "待处理", "已更新字幕设置")

    def remove_selected(self) -> None:
        for row in sorted({index.row() for index in self.table.selectedIndexes()}, reverse=True):
            self.table.removeRow(row)
            del self.items[row]
        self.update_summary()

    def request_cancel(self) -> None:
        if self.worker is not None:
            self.worker.cancel.set()
            self.refresh_buttons()

    def finished(self) -> None:
        cancelled = self.worker is not None and self.worker.cancel.is_set()
        if self.worker is not None:
            self.worker.deleteLater()
            self.worker = None
        if not self.batch:
            self.bar.setRange(0, 100)
            self.bar.setValue(0)
        self.update_summary()
        self.batch = ()
        results, self.link_results = self.link_results, None
        if self.closing:
            self.close()
        elif results and not cancelled:
            dialog = PreviewDialog(results, {entry_key(item.entry) for item in self.items}, self)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.append_entries(dialog.selected_entries())

    def open_result(self) -> None:
        row = self.table.currentRow()
        result = self.items[row].result if row >= 0 else None
        if result is not None and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(result.directory / "study.html"))):
            QMessageBox.warning(self, "无法打开", "系统未能打开学习页面。")

    def open_directory(self, item: Item) -> None:
        if item.result is None:
            return
        directory = item.result.directory
        if not directory.is_dir() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory))):
            QMessageBox.warning(self, "无法打开", f"无法打开任务资源目录：\n{directory}")

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self.worker is None and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        self.add_local([url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()])
        event.acceptProposedAction()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.worker is not None:
            self.closing = True
            self.request_cancel()
            event.ignore()
        else:
            super().closeEvent(event)


def launch(*, smoke_test: bool = False) -> int:
    application = QApplication(sys.argv)
    if smoke_test:
        from importlib.resources import files
        from tempfile import TemporaryDirectory

        files("video2corpus").joinpath("study.html").read_bytes()
        with TemporaryDirectory(prefix="videostudy-smoke-") as temp:
            window = Window(Path(temp))
            window.show()
            application.processEvents()
            window.close()
        return 0
    window = Window()
    window.show()
    return application.exec()

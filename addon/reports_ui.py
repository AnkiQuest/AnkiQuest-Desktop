"""A report is a separate, optional action. Hold the receipt only in its dialog."""
from enum import Enum, auto

from aqt.qt import QComboBox, QDateTime, QDialog, QHBoxLayout, QLocale, QPushButton, QTimer, QVBoxLayout, Qt

from . import reports, share_ui
from .language import _locale, tr


def button(parent, api, owns, run, source):
    """Resolve the current selection on click, then keep it fixed through confirmation."""
    if not reports.available(api):
        return None

    def choose():
        if not owns() or not reports.available(api):
            return
        selected = source()
        if selected is not None:
            _Dialog(parent, api, owns, run, selected)

    action = QPushButton(tr("Report"))
    action.clicked.connect(choose)
    return action


def _submitted(ms):
    # Include seconds so two reports within a minute remain distinguishable.
    when = QDateTime.fromMSecsSinceEpoch(ms)
    locale = _locale()
    return locale.toString(when.date(), QLocale.FormatType.ShortFormat) + " " + locale.toString(when.time(), "HH:mm:ss")


def settings(parent, layout, api, owns, run):
    """Load nothing until the signed-in player opens Your reports."""
    if not reports.available(api):
        return

    def open_list():
        if owns() and reports.available(api):
            _Dialog(parent, api, owns, run, None)

    action = QPushButton(tr("Your reports"))
    action.clicked.connect(open_list)
    layout.addWidget(action)


class _Phase(Enum):
    LOADING = auto()
    FAILED = auto()
    EMPTY = auto()
    SELECTING = auto()
    CHOOSING = auto()
    SENDING = auto()
    SENT = auto()
    WITHDRAWING = auto()
    WITHDRAWN = auto()
    CLOSED = auto()


class _Dialog:
    def __init__(self, parent, api, owns, run, source):
        self._api, self._current, self._run, self._source = api, owns, run, source
        self._phase = _Phase.CHOOSING
        self._dialog = QDialog(parent)
        self._dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._dialog.setWindowTitle(tr("Report") if source is not None else tr("Your reports"))
        # Qt keeps the window alive, and the window keeps the controller alive.
        self._dialog._report = self
        self._dialog.finished.connect(self._closed)
        layout = QVBoxLayout(self._dialog)
        self._notice = share_ui._plain(tr(
            "The server stores your username. Operators see the selected item, its author and your reason. "
            "Reporting does not mute anyone. Reports are deleted 30 days after resolution or 90 days "
            "after submission, whichever comes first."))
        layout.addWidget(self._notice)
        self._choices = QComboBox()
        layout.addWidget(self._choices)
        self._status = share_ui._plain("")
        layout.addWidget(self._status)

        actions = QHBoxLayout()
        self._send = QPushButton(tr("Send report"))
        self._send.setEnabled(False)
        self._send.clicked.connect(self._submit)
        actions.addWidget(self._send)
        self._withdraw = QPushButton(tr("Withdraw report"))
        self._withdraw.hide()
        actions.addWidget(self._withdraw)
        self._cancel = QPushButton(tr("Cancel"))
        self._cancel.clicked.connect(self._dialog.reject)
        actions.addWidget(self._cancel)
        layout.addLayout(actions)

        # A profile change can invalidate a list even while no request is in flight.
        watch = QTimer(self._dialog)
        watch.timeout.connect(self._check_owner)
        watch.start(1000)
        if source is None:
            self._notice.hide()
            self._send.hide()
            self._withdraw.clicked.connect(self._withdraw_selected)
            self._choices.currentIndexChanged.connect(self._selected)
            self._load()
        else:
            self._reasons()
        self._dialog.open()

    def _reasons(self):
        self._choices.setAccessibleName(tr("Choose a reason"))
        self._choices.setPlaceholderText(tr("Choose a reason"))
        self._choices.addItem(tr("Spam"), reports.Reason.SPAM)
        self._choices.addItem(tr("Harassment"), reports.Reason.HARASSMENT)
        self._choices.addItem(tr("Other"), reports.Reason.OTHER)
        self._choices.setCurrentIndex(-1)
        self._choices.currentIndexChanged.connect(lambda index: self._send.setEnabled(index >= 0))

    def _load(self):
        self._phase = _Phase.LOADING
        self._choices.hide()
        self._withdraw.hide()
        self._status.setText(tr("Loading…"))
        share_ui.run_owned(self._run, self._owns, lambda: reports.history(self._api), self._loaded)

    def _loaded(self, future):
        try:
            rows = future.result()
        except Exception:
            self._phase = _Phase.FAILED
            self._status.setText(tr("Could not complete the report action. Try again."))
            self._withdraw.setText(tr("Refresh"))
            self._withdraw.show()
            return
        if not rows:
            self._phase = _Phase.EMPTY
            self._status.setText(tr("No reports to withdraw."))
            self._cancel.setText(tr("Done"))
            return
        self._rows = rows
        self._choices.setAccessibleName(tr("Your reports"))
        self._choices.setPlaceholderText(tr("Your reports"))
        for row in rows:
            self._choices.addItem(_submitted(row.submitted))
        self._choices.setCurrentIndex(-1)
        self._choices.show()
        self._phase = _Phase.SELECTING
        self._withdraw.setText(tr("Withdraw report"))
        self._withdraw.setEnabled(False)
        self._withdraw.show()
        self._status.clear()

    def _selected(self, index):
        if self._phase is _Phase.SELECTING:
            self._withdraw.setEnabled(index >= 0)
            self._status.setText(tr("Withdraw this report?") if index >= 0 else "")

    def _withdraw_selected(self):
        if not self._owns():
            return
        if self._phase is _Phase.FAILED:
            self._load()
            return
        index = self._choices.currentIndex()
        if self._phase is _Phase.SELECTING and index >= 0:
            self._undo(self._rows[index].receipt)

    def _check_owner(self):
        if self._phase is not _Phase.CLOSED and not self._owns():
            self._dialog.reject()

    def _closed(self, _result):
        self._phase = _Phase.CLOSED
        self._dialog._report = None

    def _owns(self):
        return self._phase is not _Phase.CLOSED and self._current() and reports.available(self._api)

    def _submit(self):
        if self._phase is not _Phase.CHOOSING or not self._owns():
            return
        reason = self._choices.currentData()
        if reason is None:
            return
        self._phase = _Phase.SENDING
        self._choices.setEnabled(False)
        self._send.setEnabled(False)
        self._status.setText(tr("Sending…"))
        share_ui.run_owned(self._run, self._owns, lambda: reports.send(self._api, self._source, reason), self._sent)

    def _sent(self, future):
        try:
            receipt = future.result()
        except Exception:
            self._phase = _Phase.CHOOSING
            self._choices.setEnabled(True)
            self._send.setEnabled(True)
            self._status.setText(tr("Could not complete the report action. Try again."))
            return
        self._phase = _Phase.SENT
        self._send.hide()
        self._choices.hide()
        self._notice.hide()
        self._status.setText(tr("Report sent"))
        self._cancel.setText(tr("Done"))
        self._withdraw.clicked.connect(lambda: self._undo(receipt))
        self._withdraw.show()

    def _undo(self, receipt):
        if self._phase not in (_Phase.SENT, _Phase.SELECTING) or not self._owns():
            return
        self._phase = _Phase.WITHDRAWING
        self._choices.setEnabled(False)
        self._withdraw.setEnabled(False)
        self._status.setText(tr("Saving…"))
        share_ui.run_owned(self._run, self._owns, lambda: reports.withdraw(self._api, receipt), self._withdrawn)

    def _withdrawn(self, future):
        try:
            future.result()
        except Exception:
            self._phase = _Phase.SENT if self._source is not None else _Phase.SELECTING
            self._choices.setEnabled(True)
            self._withdraw.setEnabled(True)
            self._status.setText(tr("Could not complete the report action. Try again."))
            return
        self._phase = _Phase.WITHDRAWN
        self._choices.hide()
        self._cancel.setText(tr("Done"))
        self._withdraw.hide()
        self._status.setText(tr("Report withdrawn"))

"""A report is a separate, optional action. Hold the receipt only in its dialog."""
from enum import Enum, auto

from aqt.qt import QComboBox, QDialog, QHBoxLayout, QPushButton, QVBoxLayout, Qt

from . import reports, share_ui
from .language import tr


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


class _Phase(Enum):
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
        self._dialog.setWindowTitle(tr("Report"))
        # Qt keeps the window alive, and the window keeps the controller alive.
        self._dialog._report = self
        self._dialog.finished.connect(self._closed)
        layout = QVBoxLayout(self._dialog)
        self._notice = share_ui._plain(tr(
            "The server stores your username. Operators see the selected item, its author and your reason. "
            "Reporting does not mute anyone. Reports are deleted 30 days after resolution or 90 days "
            "after submission, whichever comes first."))
        layout.addWidget(self._notice)
        self._reason = QComboBox()
        self._reason.setAccessibleName(tr("Choose a reason"))
        self._reason.setPlaceholderText(tr("Choose a reason"))
        self._reason.addItem(tr("Spam"), reports.Reason.SPAM)
        self._reason.addItem(tr("Harassment"), reports.Reason.HARASSMENT)
        self._reason.addItem(tr("Other"), reports.Reason.OTHER)
        self._reason.setCurrentIndex(-1)
        layout.addWidget(self._reason)
        self._status = share_ui._plain("")
        layout.addWidget(self._status)

        actions = QHBoxLayout()
        self._send = QPushButton(tr("Send report"))
        self._send.setEnabled(False)
        self._send.clicked.connect(self._submit)
        self._reason.currentIndexChanged.connect(lambda index: self._send.setEnabled(index >= 0))
        actions.addWidget(self._send)
        self._withdraw = QPushButton(tr("Withdraw report"))
        self._withdraw.hide()
        actions.addWidget(self._withdraw)
        self._cancel = QPushButton(tr("Cancel"))
        self._cancel.clicked.connect(self._dialog.reject)
        actions.addWidget(self._cancel)
        layout.addLayout(actions)
        self._dialog.open()

    def _closed(self, _result):
        self._phase = _Phase.CLOSED
        self._dialog._report = None

    def _owns(self):
        return self._phase is not _Phase.CLOSED and self._current()

    def _submit(self):
        if self._phase is not _Phase.CHOOSING or not self._owns():
            return
        reason = self._reason.currentData()
        if reason is None:
            return
        self._phase = _Phase.SENDING
        self._reason.setEnabled(False)
        self._send.setEnabled(False)
        self._status.setText(tr("Sending…"))
        share_ui.run_owned(self._run, self._owns, lambda: reports.send(self._api, self._source, reason), self._sent)

    def _sent(self, future):
        try:
            receipt = future.result()
        except Exception:
            self._phase = _Phase.CHOOSING
            self._reason.setEnabled(True)
            self._send.setEnabled(True)
            self._status.setText(tr("Could not complete the report action. Try again."))
            return
        self._phase = _Phase.SENT
        self._send.hide()
        self._reason.hide()
        self._notice.hide()
        self._status.setText(tr("Report sent"))
        self._cancel.setText(tr("Done"))
        self._withdraw.clicked.connect(lambda: self._undo(receipt))
        self._withdraw.show()

    def _undo(self, receipt):
        if self._phase is not _Phase.SENT or not self._owns():
            return
        self._phase = _Phase.WITHDRAWING
        self._withdraw.setEnabled(False)
        self._status.setText(tr("Saving…"))
        share_ui.run_owned(self._run, self._owns, lambda: reports.withdraw(self._api, receipt), self._withdrawn)

    def _withdrawn(self, future):
        try:
            future.result()
        except Exception:
            self._phase = _Phase.SENT
            self._withdraw.setEnabled(True)
            self._status.setText(tr("Could not complete the report action. Try again."))
            return
        self._phase = _Phase.WITHDRAWN
        self._withdraw.hide()
        self._status.setText(tr("Report withdrawn"))

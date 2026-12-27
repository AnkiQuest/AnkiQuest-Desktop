"""Read-only collection settings. No transfer or consent change is available."""

from aqt.qt import QCheckBox, QLabel, QPushButton, Qt

from .donation import Recipient
from .language import tr


LABELS = {
    Recipient.SERVER: "Donate review data to AnkiQuest",
    Recipient.CAMPAIGN: "Donate review data to Jonathan Schoreels’ RWKV donation campaign",
}
CHECK = "Check donation status"
UNKNOWN = "Donation status unknown."
UNAVAILABLE = "This version of Anki can't make the donation export"
SUMMARY = "Donate this collection's review history from all synced devices to AnkiQuest and Jonathan Schoreels’ RWKV donation campaign"


class Controls:
    def __init__(self, layout, choices=None, run=None):
        self._choices = choices
        self._run = run
        self._pending = None
        self._button = None
        self._boxes = {}
        for recipient, label in LABELS.items():
            box = QCheckBox(tr(label))
            box.setObjectName("ankiquest_donation_" + recipient.value)
            box.setToolTip(tr(SUMMARY))
            box.setEnabled(False)
            layout.addWidget(box)
            self._boxes[recipient] = box
        self._note = QLabel()
        self._note.setTextFormat(Qt.TextFormat.PlainText)
        self._note.setWordWrap(True)
        layout.addWidget(self._note)
        if run and choices and choices.available():
            self._button = QPushButton(tr(CHECK))
            self._button.setObjectName("ankiquest_donation_check")
            self._button.setAutoDefault(False)
            self._button.clicked.connect(self._check)
            layout.addWidget(self._button)
        self._render(False)

    def close(self):
        self._pending = None
        if self._choices:
            self._choices.clear()

    def current(self, current):
        """Discard the old status as soon as a different connection is staged."""
        if not current:
            self.close()
        self._render(current)

    def _render(self, current):
        for recipient, box in self._boxes.items():
            box.setChecked(bool(current and self._choices and self._choices.enrolled(recipient)))
        note = tr(UNAVAILABLE)
        if self._button is not None:
            self._button.setEnabled(current and self._pending is None and self._choices.available())
        if not current or not self._choices or not self._choices.verified():
            note = tr("Loading…" if self._pending else UNKNOWN) + " " + note
        self._note.setText(note)

    def _check(self):
        fetch = self._choices.begin()
        self._pending = fetch
        self._render(True)
        if fetch is None:
            return

        def done(future):
            if self._pending is not fetch:
                return
            self._pending = None
            try:
                reply = future.result()
            except Exception:
                self._choices.clear()
            else:
                self._choices.accept(reply)
            self._render(True)

        self._run(fetch, done)

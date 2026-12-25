"""Read-only collection settings. No transfer or consent change is available."""

from aqt.qt import QCheckBox, QLabel, Qt

from .donation import Recipient
from .language import tr


LABELS = {
    Recipient.SERVER: "Donate review data to AnkiQuest",
    Recipient.CAMPAIGN: "Donate review data to Jonathan Schoreels’ RWKV donation campaign",
}
UNAVAILABLE = "This version of Anki can't make the donation export"
SUMMARY = "Donate this collection's review history from all synced devices to AnkiQuest and Jonathan Schoreels’ RWKV donation campaign"


class Controls:
    def __init__(self, layout, choices=None):
        self._choices = choices
        self._boxes = {}
        for recipient, label in LABELS.items():
            box = QCheckBox(tr(label))
            box.setObjectName("ankiquest_donation_" + recipient.value)
            box.setToolTip(tr(SUMMARY))
            box.setEnabled(False)
            layout.addWidget(box)
            self._boxes[recipient] = box
        note = QLabel(tr(UNAVAILABLE))
        note.setTextFormat(Qt.TextFormat.PlainText)
        note.setWordWrap(True)
        layout.addWidget(note)
        self.current(False)

    def current(self, current):
        """Hide both choices while a different connection is staged."""
        for recipient, box in self._boxes.items():
            box.setChecked(bool(current and self._choices and self._choices.enrolled(recipient)))

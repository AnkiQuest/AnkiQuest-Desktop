"""Donation settings shown even before the add-on can export donated study data."""

from aqt.qt import QCheckBox, QLabel, Qt

from .donation import Recipient
from .language import tr

# The recipient labels match Android. The export is not implemented in the add-on.
LABELS = {
    Recipient.SERVER: "Donate review data to AnkiQuest",
    Recipient.CAMPAIGN: "Donate review data to the RWKV campaign",
}
UNAVAILABLE = "This version of Anki can't make the donation export"


class Controls:
    def __init__(self, layout, choices=None):
        self._choices = choices
        self._current = False
        self._boxes = {}
        for recipient, label in LABELS.items():
            box = QCheckBox(tr(label))
            box.setObjectName("ankiquest_donation_" + recipient.value)
            box.setToolTip(tr(UNAVAILABLE))
            box.clicked.connect(lambda checked, picked=recipient: self._changed(picked, checked))
            layout.addWidget(box)
            self._boxes[recipient] = box
        note = QLabel(tr(UNAVAILABLE))
        note.setTextFormat(Qt.TextFormat.PlainText)
        note.setWordWrap(True)
        layout.addWidget(note)
        self.current(False)

    def current(self, current):
        """Connection edits are staged; old-account choices cannot be changed in that form."""
        self._current = current
        for recipient, box in self._boxes.items():
            enrolled = bool(current and self._choices is not None and self._choices.enrolled(recipient))
            box.setChecked(enrolled)
            # A saved choice can be turned off offline. No positive enrollment is available.
            box.setEnabled(enrolled)

    def _changed(self, recipient, checked):
        if not checked and self._current and self._choices is not None:
            self._choices.stop(recipient)
        self.current(self._current)

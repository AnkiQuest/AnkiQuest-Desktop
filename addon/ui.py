"""The dialogs behind the Tools menu: settings and deck sharing."""

import html
from enum import Enum
from pathlib import Path

from aqt.qt import (
    QCheckBox,
    QComboBox,
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from aqt.qt import Qt

from .client import DEFAULT_SERVER
from .decks import label, ordered
from .language import tr
from .share import face_path
from .today_ui import settings_section
from . import companion_art, donation_ui, help_ui, mood_debug_ui, optimize_reminder_ui, reminders_ui, settings_sync, updates
from .profile_choice import Profile

# Anki-tan's CC BY-SA 4.0 licence asks for this credit; Android shows the same on its About screen.
ANKI_TAN_URL = "https://shigeyukey.github.io/shige-addons-wiki/Anki-tan.html"
SHIGEYUKI_URL = "https://www.patreon.com/Shigeyuki"
CC_BY_SA_URL = "https://creativecommons.org/licenses/by-sa/4.0/"


def _scroller(widgets):
    inner = QWidget()
    layout = QVBoxLayout(inner)
    for widget in widgets:
        layout.addWidget(widget)
    layout.addStretch(1)
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setWidget(inner)
    return area


def _row(*widgets):
    holder = QWidget()
    layout = QHBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    for widget in widgets:
        layout.addWidget(widget)
    return holder


def _buttons(dialog, accept_text, extra=()):
    row = QHBoxLayout()
    for widget in extra:
        row.addWidget(widget)
    row.addStretch(1)
    cancel = QPushButton(tr("Cancel"))
    cancel.clicked.connect(dialog.reject)
    accept = QPushButton(accept_text)
    accept.setDefault(True)
    accept.clicked.connect(dialog.accept)
    row.addWidget(cancel)
    row.addWidget(accept)
    return row


def _brand(dialog, layout, companion="aki"):
    """Local art works even before a server is configured or while offline."""
    if companion == "none":
        return
    dialog.setWindowIcon(companion_art.icon(companion))
    image = QLabel()
    image.setPixmap(companion_art.pixmap(face_path(companion), 48))
    layout.addWidget(_row(image, QLabel(tr("Your study companion."))))


class Ask(Enum):
    """What the account dialog asks for next, after the server refused a sign-in."""

    NOTHING = "nothing"
    # The password was right; the account wants its two-factor code or a recovery code.
    CODE = "code"


def account_dialog(parent, url, on_submit, companion="aki", dismiss=None, on_done=None, providers=None):
    """Signs in or creates an account. `on_submit(values, finish)` talks to the server and calls
    `finish(account, error, ask)`; the dialog stays open with the error until it succeeds.

    `providers`, when given, signs in with Google, GitHub or GitLab in the browser:
    `providers.load(url, show)` calls `show(url, [(key, name), ...])` with those the server offers,
    and `providers.start(url, key, finish)` returns a function that stops waiting for the browser."""
    dialog = QDialog(parent)
    dialog.setWindowTitle("AnkiQuest")
    layout = QVBoxLayout(dialog)
    _brand(dialog, layout, companion)

    server = QLineEdit(url or DEFAULT_SERVER)
    user = QLineEdit()
    password = QLineEdit()
    password.setEchoMode(QLineEdit.EchoMode.Password)
    display = QLineEdit()
    display_label = QLabel(tr("Display name (optional)"))
    for title, field in ((tr("Server"), server), (tr("Username"), user), (tr("Password"), password)):
        layout.addWidget(QLabel(title))
        layout.addWidget(field)
    layout.addWidget(display_label)
    layout.addWidget(display)

    # Shown once the server asks for a second factor; until then nothing sends a code.
    code_label = QLabel(tr("Authenticator code or recovery code"))
    code = QLineEdit()
    code.setObjectName("ankiquest_sign_in_code")
    for widget in (code_label, code):
        layout.addWidget(widget)
        widget.hide()
    new = QCheckBox(tr("Create a new account"))
    layout.addWidget(new)
    public = QCheckBox(tr("Public profile"))
    public.setObjectName("ankiquest_sign_in_public")
    layout.addWidget(public)
    public_hint = QLabel(tr("Anyone can open your profile and you are listed on the global leaderboard."))
    public_hint.setWordWrap(True)
    layout.addWidget(public_hint)
    hint = QLabel(tr("Usernames use lowercase letters, numbers, - and _. Passwords need at least 10 characters."))
    hint.setWordWrap(True)
    layout.addWidget(hint)
    # Shown once the server says it signs the add-on in with a provider.
    provider_row = QWidget()
    provider_row.setObjectName("ankiquest_sign_in_providers")
    provider_buttons = QHBoxLayout(provider_row)
    provider_buttons.setContentsMargins(0, 0, 0, 0)
    provider_row.hide()
    layout.addWidget(provider_row)
    status = QLabel()
    status.setTextFormat(Qt.TextFormat.PlainText)
    status.setWordWrap(True)
    layout.addWidget(status)

    row = QHBoxLayout()
    row.addStretch(1)
    cancel = QPushButton(dismiss or tr("Cancel"))
    cancel.clicked.connect(dialog.reject)
    submit = QPushButton()
    submit.setDefault(True)
    row.addWidget(cancel)
    row.addWidget(submit)
    layout.addLayout(row)

    def toggle():
        creating = new.isChecked()
        for widget in (display_label, display, hint, public, public_hint):
            widget.setVisible(creating)
        submit.setText(tr("Create account") if creating else tr("Sign in"))

    new.toggled.connect(toggle)
    toggle()

    # A code answers the challenge for one server, username and mode; editing any of them drops it.
    def drop_code():
        code.clear()
        code_label.hide()
        code.hide()

    server.textChanged.connect(drop_code)
    user.textChanged.connect(drop_code)
    new.toggled.connect(drop_code)
    result = {}

    closed = False
    # Stops waiting for the browser of a provider sign-in in progress.
    stop_waiting = None

    def finished(accepted):
        nonlocal closed
        closed = True
        if stop_waiting is not None:
            stop_waiting()
        if on_done is not None:
            dialog.deleteLater()
            on_done(result if accepted else None)

    dialog.finished.connect(finished)

    def finish(account, error, ask=Ask.NOTHING):
        nonlocal stop_waiting
        if closed:
            return
        stop_waiting = None
        submit.setEnabled(True)
        provider_row.setEnabled(True)
        if error:
            status.setText(error)
            asking = ask is Ask.CODE
            code_label.setVisible(asking)
            code.setVisible(asking)
            if asking:
                code.clear()
                code.setFocus()
            return
        result.update(account)
        dialog.accept()

    def go():
        values = {
            "url": server.text().strip().rstrip("/"),
            "user": user.text().strip().lower(),
            "password": password.text(),
            "display": display.text().strip(),
            "new": new.isChecked(),
            "code": code.text().strip() if code.isVisibleTo(dialog) else "",
            "profile": Profile.PUBLIC if public.isChecked() else Profile.PRIVATE,
        }
        if not values["url"] or not values["user"] or not values["password"]:
            status.setText(tr("Fill in the server, username and password."))
            return
        submit.setEnabled(False)
        status.setText(tr("Connecting…"))
        on_submit(values, finish)

    submit.clicked.connect(go)

    def show_providers(asked, offered):
        # An answer for a server address the player has since changed is dropped.
        if closed or asked != server.text().strip().rstrip("/"):
            return
        while provider_buttons.count():
            provider_buttons.takeAt(0).widget().deleteLater()
        for key, name in offered:
            button = QPushButton(tr("Sign in with %s") % name)
            button.setObjectName("ankiquest_sign_in_" + key)
            button.clicked.connect(lambda _checked=False, key=key: with_provider(key))
            provider_buttons.addWidget(button)
        provider_row.setVisible(bool(offered))

    def with_provider(key):
        nonlocal stop_waiting
        submit.setEnabled(False)
        provider_row.setEnabled(False)
        drop_code()
        status.setText(tr("Finish signing in in your browser, then come back here."))
        stop_waiting = providers.start(server.text().strip().rstrip("/"), key, finish)

    def load_providers():
        provider_row.hide()
        address = server.text().strip().rstrip("/")
        if address:
            providers.load(address, show_providers)

    if providers is not None:
        server.editingFinished.connect(load_providers)
        load_providers()
    if on_done is not None:
        dialog.open()
        return dialog
    if not dialog.exec():
        return None
    return result


def ask_profile_retry(parent, profile):
    """Tells the player the server did not take the new account's "Public profile" answer.
    True when they want to send it again now."""
    from aqt.qt import QMessageBox
    box = QMessageBox(parent)
    box.setWindowTitle("AnkiQuest")
    publish = profile is Profile.PUBLIC
    if publish:
        box.setText(tr(
            "The server didn’t confirm your public profile. "
            "Choose Make public to try again, or change your profile in Friends."
        ))
    else:
        box.setText(tr(
            "Your account was created, but the server did not save your Public profile choice. "
            "Until it does, your profile may not be set the way you chose. "
            "AnkiQuest tries again each time it connects."
        ))
    retry = box.addButton(tr("Make public") if publish else tr("Try again"), QMessageBox.ButtonRole.AcceptRole)
    later = box.addButton(tr("Later"), QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(later if publish else retry)
    box.setEscapeButton(later)
    box.exec()
    return box.clickedButton() is retry


def _credit():
    """Credit for Anki-tan, with the links Android's About screen has."""
    text = tr('<a href="%s">Anki-tan</a> by <a href="%s">Shigeyuki</a>, <a href="%s">CC BY-SA 4.0</a>.')
    label = QLabel(text % (ANKI_TAN_URL, SHIGEYUKI_URL, CC_BY_SA_URL))
    label.setObjectName("ankiquest_anki_tan_credit")
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setOpenExternalLinks(True)
    label.setWordWrap(True)
    return label


def _folded(title, layout):
    """Keep occasional controls reachable without making the main dialog longer."""
    toggle = QPushButton(title)
    toggle.setCheckable(True)
    holder = QWidget()
    contents = QVBoxLayout(holder)
    contents.setContentsMargins(0, 0, 0, 0)
    toggle.toggled.connect(holder.setVisible)
    holder.hide()
    layout.addWidget(toggle)
    layout.addWidget(holder)
    return contents


def display_name_section(parent, layout, taskman, api, current, on_saved):
    _name_section(parent, layout, taskman, api, current, on_saved, None)


def username_section(parent, layout, taskman, api, current, on_saved, open_link):
    _name_section(parent, layout, taskman, api, current, on_saved, open_link)


def _name_section(parent, layout, taskman, api, current, on_saved, open_link):
    """Keep edits separate from the connection staged in Settings."""
    username = open_link is not None
    methods = {}
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    edit = QPushButton(tr("Change username…") if username else tr("Change display name…"))
    edit.setObjectName("ankiquest_username_edit" if username else "ankiquest_display_edit")
    for widget in (label, edit):
        layout.addWidget(widget)
        widget.hide()

    def loaded(future):
        if not current():
            return
        try:
            if username:
                methods.update(future.result())
                display = api.name if methods.get("account") else None
            else:
                display = future.result()
            if display is None:
                return
            editable = True
        except Exception as error:
            display = str(error)
            editable = False
        try:
            label.setText(display)
            label.show()
            edit.setVisible(editable)
        except RuntimeError:
            return  # The settings window closed while loading.

    def open_editor():
        if not current():
            return
        dialog = QDialog(parent)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        title = tr("Username") if username else tr("Display name")
        dialog.setWindowTitle(title)
        form = QVBoxLayout(dialog)
        field = QLineEdit(label.text())
        field.setAccessibleName(title)
        field.selectAll()
        form.addWidget(field)
        hint = QLabel(tr("You can change your username once every 30 days. Your old name stays reserved and old links stop working.")
                      if username else tr("Up to 40 characters. Leave blank to use your username."))
        hint.setWordWrap(True)
        form.addWidget(hint)
        password = None
        if username and methods.get("password"):
            password = QLineEdit()
            password.setPlaceholderText(tr("Password"))
            password.setAccessibleName(tr("Password"))
            password.setEchoMode(QLineEdit.EchoMode.Password)
            form.addWidget(password)
        elif username:
            verify = QLabel(tr("Sign in again in your browser, then return here and save."))
            verify.setWordWrap(True)
            form.addWidget(verify)

            def confirm(provider):
                def ready(future):
                    if not current():
                        return
                    try:
                        if dialog.isVisible():
                            open_link(future.result())
                    except RuntimeError:
                        return
                    except Exception as error:
                        status.setText(str(error))
                taskman.run_in_background(lambda: api.confirm_username(provider), ready)

            for item in methods.get("providers", []):
                if item.get("linked"):
                    button = QPushButton(item["name"])
                    button.clicked.connect(lambda checked=False, key=item["provider"]: confirm(key))
                    form.addWidget(button)
        status = QLabel()
        status.setTextFormat(Qt.TextFormat.PlainText)
        status.setWordWrap(True)
        form.addWidget(status)
        save = QPushButton(tr("Save"))
        cancel = QPushButton(tr("Cancel"))
        cancel.clicked.connect(dialog.reject)
        form.addWidget(_row(cancel, save))
        save.setDefault(True)

        def saved(future):
            if not current():
                return
            try:
                edit.setEnabled(True)
            except RuntimeError:
                pass
            try:
                display = future.result()
            except Exception as error:
                try:
                    status.setText(tr("Could not save this choice (%s).") % str(error))
                    field.setEnabled(True)
                    save.setEnabled(True)
                except RuntimeError:
                    pass
                return
            on_saved(display)
            try:
                label.setText(display)
                dialog.accept()
            except RuntimeError:
                pass  # The write completed after the window closed.

        def submit():
            if not current():
                dialog.reject()
                return
            value = field.text().strip()
            if username:
                value = value.lower()
                if password is not None and not password.text():
                    password.setFocus()
                    return
            if value == label.text():
                dialog.accept()
                return
            if not username and (len(value) > 40 or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value)):
                status.setText(tr("Use at most 40 characters without control characters."))
                return
            edit.setEnabled(False)
            field.setEnabled(False)
            save.setEnabled(False)
            status.setText(tr("Saving…"))
            if username:
                secret = password.text() if password is not None else None
                if password is not None:
                    password.clear()
                taskman.run_in_background(lambda: api.set_username(value, secret), saved)
            else:
                taskman.run_in_background(lambda: api.set_display_name(value), saved)

        save.clicked.connect(submit)
        dialog.open()

    edit.clicked.connect(open_editor)
    taskman.run_in_background(api.sign_in_methods if username else api.display_name, loaded)


def settings_dialog(
    parent, config, on_test, on_upload_all, companion="aki", on_account=None, *,
    extra=None, on_manage=None, on_decks=None, on_privacy=None, on_two_factor=None, on_countdowns=None,
    on_debug=None, donation_choices=None, donation_run=None,
):
    """One scrollable dialog. Server sections save only for the account they loaded."""
    dialog = QDialog(parent)
    dialog.setWindowTitle("AnkiQuest")
    screen = dialog.screen().availableGeometry()
    dialog.resize(min(640, screen.width() - 80), min(640, screen.height() - 80))
    layout = QVBoxLayout(dialog)
    _brand(dialog, layout, companion)
    scroll = _scroller([])
    scroll.setObjectName("ankiquest_settings_scroll")
    layout.addWidget(scroll, 1)
    contents = scroll.widget().layout()
    groups = {}
    for key, title in (
        ("account", tr("Account")), ("notify", tr("Notify me about")),
        ("sharing", tr("Sharing")), ("app", tr("App and privacy")),
    ):
        group = QGroupBox(title)
        groups[key] = QVBoxLayout(group)
        contents.insertWidget(contents.count() - 1, group)
    account_layout = groups["account"]

    # Connection edits are staged until Save; server choices keep their original owner.
    url = QLineEdit(config.get("url", ""))
    url.setPlaceholderText(DEFAULT_SERVER)
    user = QLineEdit(config.get("user", ""))
    # The token is never shown: signing in replaces it and signing out clears it.
    token = config.get("token", "")

    def connection():
        return url.text().strip(), user.text().strip(), token.strip()

    original = connection()
    signed_in = all(original)
    signed_server = url.text().strip() if signed_in else None
    identity = QLabel(tr("Signed in as %s on %s") % (user.text(), signed_server) if signed_in else "")
    identity.setTextFormat(Qt.TextFormat.PlainText)
    identity.setWordWrap(True)
    identity.setVisible(signed_in)
    account_layout.addWidget(identity)
    manage = QPushButton(tr("Manage account on the website…")) if on_manage is not None else None
    sign_out = QPushButton(tr("Sign out"))
    if on_account is not None:
        account = QPushButton(tr("Switch account…") if signed_in else tr("Sign in or create account…"))

        def change_account():
            nonlocal signed_server, token
            answer = on_account(url.text().strip())
            if not answer:
                return
            url.setText(answer["url"])
            user.setText(answer["user"])
            token = answer["token"]
            signed_server = answer["url"]
            identity.setText(tr("Signed in as %s on %s") % (answer["user"], signed_server))
            identity.show()
            account.setText(tr("Switch account…"))
            sign_out.show()
            if manage is not None:
                manage.show()
            account_changed()

        account.clicked.connect(change_account)
        account_layout.addWidget(account)
    if manage is not None:
        manage.clicked.connect(lambda: on_manage(signed_server))
        manage.setVisible(signed_in)
        account_layout.addWidget(manage)

    # Two-factor is set up on the website.
    if on_two_factor is not None and signed_in:
        two_factor = QPushButton(tr("Two-factor authentication…"))
        two_factor.clicked.connect(lambda: on_two_factor(signed_server))
        two_factor_note = QLabel(tr("Set it up or turn it off on the website."))
        two_factor_note.setWordWrap(True)
        account_layout.addWidget(two_factor)
        account_layout.addWidget(two_factor_note)

    def forget_account():
        nonlocal token
        url.clear()
        user.clear()
        token = ""
        dialog.accept()

    sign_out.clicked.connect(forget_account)
    sign_out.setVisible(signed_in)
    account_layout.addWidget(sign_out)
    fields = _folded(tr("Manual connection"), account_layout)
    for title, field in ((tr("Server"), url), (tr("Player"), user)):
        fields.addWidget(QLabel(title))
        fields.addWidget(field)
    data = _folded(tr("Data"), account_layout)
    upload = QPushButton(tr("Upload everything again"))
    upload.clicked.connect(on_upload_all)
    data.addWidget(upload)
    donations = donation_ui.Controls(data, donation_choices, donation_run)
    dialog.finished.connect(donations.close)

    rank = QCheckBox(tr("Tell me when my place on the leaderboard changes"))
    rank.setChecked(bool(config.get("notify_rank", True)))
    groups["notify"].addWidget(rank)
    reminders = reminders_ui._Controls(groups["notify"], config)
    hours = reminders._hours

    # Control-click opens the hidden mood debug menu (mood_debug_ui); a plain click is nothing.
    version = mood_debug_ui.VersionLabel(tr("Version: %s") % help_ui.installed_label(Path(__file__).parent), on_debug)
    version.setObjectName("ankiquest_version_label")
    groups["app"].addWidget(version)
    groups["app"].addWidget(QLabel(tr("Updates: %s") % updates.SOURCE.value))
    groups["app"].addWidget(_credit())

    # Only a build that updates itself from GitHub has a channel to pick.
    channel = None
    if updates.SOURCE is updates.UpdateSource.GITHUB:
        channel = QComboBox()
        channel.setObjectName("ankiquest_update_channel")
        for value, title in (("stable", tr("Stable releases")), ("nightly", tr("Nightly builds (untested)"))):
            channel.addItem(title, value)
        channel.setCurrentIndex(1 if config.get("update_channel") == "nightly" else 0)
        groups["app"].addWidget(_row(QLabel(tr("Update channel")), channel))
    today_values = settings_section(groups["app"], config, notify_layout=groups["notify"])

    # The countdown list saves on its own and works without an account.
    if on_countdowns is not None:
        countdown_button = QPushButton(tr("Edit countdowns"))
        countdown_button.clicked.connect(on_countdowns)
        groups["app"].addWidget(countdown_button)

    # A synced setting, together with the reminder's snooze and dismissal.
    optimize_values = optimize_reminder_ui.settings_switch(groups["app"], config)

    # This device's switch for the settings above that follow the account.
    sync = QCheckBox(tr("Sync settings"))
    sync.setObjectName("ankiquest_sync_settings")
    sync.setChecked(settings_sync.enabled(config))
    sync_note = QLabel(tr("Keep AnkiQuest settings the same on all your devices. This switch applies only to this device."))
    sync_note.setWordWrap(True)
    groups["app"].addWidget(sync)
    groups["app"].addWidget(sync_note)
    if on_privacy is not None:
        privacy = QPushButton(tr("Privacy notice"))
        privacy.clicked.connect(on_privacy)
        groups["app"].addWidget(privacy)

    # Local settings stay editable while account-bound sections wait for a saved connection.
    server_groups = {"data": data}
    server_panels = []
    for key, group_layout in groups.items():
        panel = QWidget()
        server_panels.append(panel)
        server_groups[key] = QVBoxLayout(panel)
        server_groups[key].setContentsMargins(0, 0, 0, 0)
        group_layout.addWidget(panel)
    if on_decks is not None:
        button = QPushButton(tr("Deck completion notifications"))
        button.clicked.connect(on_decks)
        server_groups["sharing"].addWidget(button)
    server_groups["reminders"] = reminders
    finish = extra(dialog, server_groups) if extra else None
    account_note = QLabel(tr("Save this account, then reopen settings to load its choices."))
    account_note.setWordWrap(True)
    account_layout.addWidget(account_note)

    def account_changed():
        changed = original != connection()
        for panel in server_panels:
            panel.setEnabled(signed_in and not changed)
        reminders._set_account(reminders_ui._Account.SAVED if signed_in and not changed else reminders_ui._Account.STAGED)
        upload.setEnabled(signed_in and not changed)
        donations.current(signed_in and not changed)
        account_note.setVisible(changed)

    for field in (url, user):
        field.textChanged.connect(account_changed)
    account_changed()
    test = QPushButton(tr("Test connection"))
    test.clicked.connect(lambda: on_test(_values(*connection(), rank, hours, channel, config)))
    fields.addWidget(test)
    layout.addLayout(_buttons(dialog, tr("Save")))

    if not dialog.exec():
        return None
    if finish and original == connection():
        finish()
    return dict(
        _values(*connection(), rank, hours, channel, config), **today_values(), **reminders._values(), **optimize_values(),
        **{settings_sync.SWITCH: sync.isChecked()},
    )


def _values(url, user, token, rank, hours, channel, config):
    # Without a channel picker the saved channel stays as it was.
    picked = config.get("update_channel", "stable") if channel is None else channel.currentData()
    return {
        "update_channel": picked or "stable",
        "url": url,
        "user": user,
        "token": token,
        "notify_rank": rank.isChecked(),
        "streak_hours": hours.value(),
    }


def deck_dialog(parent, settings, companion="aki"):
    """A tree of decks and a list of recipients; ticking a deck ticks its subdecks."""
    decks = ordered(settings.get("decks") or [])
    people = settings.get("recipients") or []
    dialog = QDialog(parent)
    dialog.setWindowTitle(tr("Deck completion notifications"))
    dialog.resize(680, 520)
    layout = QVBoxLayout(dialog)
    _brand(dialog, layout, companion)
    layout.addWidget(
        QLabel(tr("The people you pick hear once a day when you finish a shared deck."))
    )

    tree = QTreeWidget()
    tree.setHeaderHidden(True)
    items = []
    for index, deck in enumerate(decks):
        item = QTreeWidgetItem([label(deck)])
        item.setCheckState(0, Qt.CheckState.Checked if deck.get("enabled") else Qt.CheckState.Unchecked)
        item.setToolTip(0, "<p>%s</p>" % html.escape(deck["name"]))
        items.append(item)
        parts = deck["name"].split("::")
        owner = None
        for other in range(index - 1, -1, -1):
            if decks[other]["name"] == "::".join(parts[:-1]):
                owner = items[other]
                break
        if owner is None:
            tree.addTopLevelItem(item)
        else:
            owner.addChild(item)
    tree.expandAll()

    guard = {"busy": False}

    def spread(item, _column):
        """A branch shares one answer, without the change bouncing back up."""
        if guard["busy"]:
            return
        guard["busy"] = True
        state = item.checkState(0)
        stack = [item.child(i) for i in range(item.childCount())]
        while stack:
            child = stack.pop()
            child.setCheckState(0, state)
            stack.extend(child.child(i) for i in range(child.childCount()))
        guard["busy"] = False

    tree.itemChanged.connect(spread)

    chosen = set()
    for deck in decks:
        if deck.get("enabled"):
            chosen.update(deck.get("recipients") or [])
    recipients = {}
    for person in people:
        box = QCheckBox("%s (%s)" % (person.get("display") or person["user"], person["user"]))
        box.setChecked(person["user"] in chosen)
        recipients[person["user"]] = box

    columns = QHBoxLayout()
    columns.addWidget(_titled(tr("Decks"), tree), 2)
    columns.addWidget(
        _titled(tr("Notify"), _scroller(list(recipients.values()) or [QLabel(tr("Nobody else plays yet."))])),
        1,
    )
    layout.addLayout(columns)

    every = QPushButton(tr("All / none"))

    def toggle_all():
        checked = Qt.CheckState.Checked
        select = any(item.checkState(0) != checked for item in items)
        for item in items:
            item.setCheckState(0, Qt.CheckState.Checked if select else Qt.CheckState.Unchecked)

    every.clicked.connect(toggle_all)
    layout.addLayout(_buttons(dialog, tr("Save"), (every,)))

    if not dialog.exec():
        return None
    checked = Qt.CheckState.Checked
    shared = [deck["id"] for deck, item in zip(decks, items) if item.checkState(0) == checked]
    unshared = [deck["id"] for deck, item in zip(decks, items) if item.checkState(0) != checked]
    picked = [user for user, box in recipients.items() if box.isChecked()]
    return shared, unshared, picked, None, None


def _titled(title, widget):
    holder = QWidget()
    layout = QVBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    label = QLabel("<b>%s</b>" % title)
    layout.addWidget(label)
    layout.addWidget(widget)
    return holder

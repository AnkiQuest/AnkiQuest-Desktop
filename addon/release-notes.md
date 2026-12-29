The AnkiQuest add-on for Anki: streaks, friends, leaderboards and moments, on the same account as [AnkiQuest for Android](https://github.com/AnkiQuest/AnkiQuest-Android).

**Study companion.** Choose your study companion under Settings → Account. Ankilope joins you when you reach a level, with a short reveal; "Reduce motion" under App and privacy shows a fade instead. Anki-tan joins the companions, earned with a 66-day streak. Aki greets you once after you install or update the add-on. Your companion's pose follows your streak: asleep, happy, on fire, sad, hopeful, frozen or neglected. Bluma and Anki-tan show their own drawn poses, Bluma's face included, and Ankilope shows her own streak pose; moments with no picture of their own show a full pose, not the face.

**Sign in with Google, GitHub or GitLab.** On a server that offers it, the sign-in dialog has a button for each provider. It opens your browser and signs you in, or creates your account.

**No tokens to copy.** You sign in with your username and password, or with a provider. The token field under Manual connection is gone, and the token this computer keeps after signing in moves out of the add-on's configuration into its own file, so it no longer shows in Anki's add-on config editor. You stay signed in.

**Today.** The streak flame stays unlit until today counts. Friends' study stays hidden until you upload your first reviews. Between Monday and the weekly board's switch, the XP already counting for next week is shown.

**Countdowns.** Tools → AnkiQuest → Countdowns lists your events and exams by date, each with an optional deck, and Today counts down to the nearest one.

**AnkiQuest Lite.** A day counted on answers that AnkiQuest Lite read from AnkiDroid without review times shows as studied, with "time not known", on Today, the heatmap and History. Leaderboard rows and your level mark such XP "Observed".

**Study time.** Progress has a Study time tab: today, this week, this month, total and per study day, from this collection's review history, uploaded or not.

**Optimize reminder.** When Optimize All Presets in deck options last ran at least 30 days and 1,000 reviews ago, a reminder offers Open deck options, Remind me in a week and Dismiss. For RWKV-Curve and RWKV-Instant presets it says that only their FSRS fallback is optimized and RWKV itself isn't trained. Turn it off with Settings → App and privacy → Remind me to optimize presets. A snooze, a dismissal and the switch apply on all your devices.

**Sharing.** Choose who gets each moment you share, including older moments, completed decks and your weekly place. Share pictures are drawn on your computer, so they work offline, and streak pictures change with the length of the streak. When Undo of a share fails, the add-on says so.

**Deck alerts.** The inbox names the sender of each deck alert and has "Stop deck alerts from" for each sender. The daily deck-sharing prompt is separate from the other notifications.

**Sync settings.** Rank and streak notifications, deck markers, session recap, goal celebrations and the review heatmap stay the same on all your devices, Android included. Turn it off under Settings → App and privacy → Sync settings.

**Review heatmap.** Under the streaks, the heatmap says on what share of the days since your first review you studied. Today jumps back to the current day. Collapsing the heatmap hides the calendar and keeps the numbers.

**Conquered cards.** Conquest details count learning days, as on Android. A lapse counts only when you pressed Again: the add-on sends your review history once more, with the button pressed, to a server that stores it.

**Sign-in.** Accounts with two-factor authentication ask for the authenticator or recovery code after the password; set it up on the website. Players signed in with a token from the server's configuration are asked to set a password. New accounts use ankiquest.org; saved accounts on the old address move there by themselves.

**Notifications.** Streak warnings wait until your quiet hours end, with the same checks as on Android.

**Rate and report.** Tools → AnkiQuest ends with Rate AnkiQuest (on AnkiWeb or GitHub), AnkiQuest changelog, which shows these notes, and Report a bug. Settings credits Shigeyuki for Anki-tan.

**Server.** This version needs the current AnkiQuest server. An older server shows "Update your AnkiQuest server" instead of leaving features out.

**Anki 24.11.** This version needs Anki 24.11 or newer. On Anki 23.10, the GitHub updater continues to serve [addon-15](https://github.com/AnkiQuest/AnkiQuest-Desktop/releases/tag/addon-15).

**Fixes.** A review on a freeze-protected day counts toward today instead of reading "not studied yet".

**Server.** This version needs a current AnkiQuest server. On an older one, the inbox, leaderboard, progress, companion unlocks and sharing say "Update your AnkiQuest server".

Companion pictures come from AnkiQuest-Art art-11.

Study uploads contain review history (card id, timestamp, previous and new interval, time taken, review type and the button pressed) and deck progress, never card content.

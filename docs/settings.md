# Settings and themes

## What it is

Settings holds appearance, notifications, agents, editor, backups and other preferences. The appearance choices include Light, Dark, Dim, Paper, High contrast, Fjord, IntelliJ Dark and Match system.

![Appearance settings with Paper selected](images/settings-themes.png)

## How to choose a theme

1. Open the avatar menu and choose **Settings** → **Appearance**.
2. Choose a theme tile; the dashboard previews it immediately. **Paper** is the warm, light theme used throughout this guide.
3. Adjust the available accent or text choices if you want, then choose **Save**. **Cancel** returns to the earlier appearance.

## The database beside the files

Ensemble also saves its state to a database beside its files and reads the lists, the Inbox and the chats from it. That needs no setting: it starts by itself, and the files stay complete.

To turn it off, close Ensemble, add `"database": false` to `settings.json` in the `.ensemble` folder of your home folder, and start it again. `"readListsFrom": "files"`, `"readInboxFrom": "files"` and `"readChatsFrom": "files"` send only the lists, the Inbox or the chats back to the files. Ensemble never changes a value you wrote there. [More about the database](database.md#on-by-itself).

# Files and the file viewer

## What it is

The file viewer opens project files from the Files panel or a file link in a message. A source file shows with line numbers; an HTML page, such as a plan or report an agent wrote, opens rendered as a page. Either way you can comment on a passage and send your notes to the PO, a task or a thread.

![A fictional release plan open rendered, with a comment on one passage](images/file-comment.png)

## How to read and comment on a file

1. Open **Files** in a project, or select a file link in a chat message. Choose a file to open it.
   On a computer, a file link in a chat (the PO's, a thread, a task's, or a card in them) opens the file as a panel at the right of the conversation, as Files does; a file already open there comes to the front, at the line the link names. Ctrl-click (⌘-click on a Mac) or middle-click a link to open it in a new browser tab instead. On a phone, and for a file that is not there yet or a folder, the link opens in a new tab.
2. An HTML page opens in **Preview**: it is shown sandboxed, with its scripts off. Use **Source** to see its markup with line numbers.
3. Select the passage or lines you want to discuss and use **Comment**, then write your note. The passage stays highlighted with a number, and the note waits in the comment tray, so you can add more before sending.
4. Choose **Send to** for the main PO chat, an existing thread, a new thread or a task, then send your notes together.
   In a file panel beside a conversation, **Send to** starts on the conversation on screen: the thread you are reading, or the main chat when no thread is open. It follows you when you open another thread or go back to the main chat. Once you pick a place yourself, that place stays for as long as the panel is open. A file in its own browser tab keeps the place you picked for it, as before.
5. A page or a picture takes the width of the panel or window it is shown in, and follows it as you resize. It is never narrower than 320 pixels (in a narrower panel it scrolls sideways) and never wider than 1600 pixels (in a wider window it stays centred). A picture is never shown larger than its own size unless you zoom it.
6. If the file changes while the viewer is open, use **Reload** when the **This file changed** notice appears. Recheck the passage before commenting on the new version.

![The file changed notice in the viewer](images/file-changed-notice.png)

## Zoom a file on its own

Use **−** and **+** in the file's bar to make the file bigger or smaller without zooming the rest of Ensemble; click the percentage to go back to 100%. Ctrl (⌘ on a Mac) with the mouse wheel over the file, or Ctrl/⌘ with **+**, **−** and **0**, do the same, and on a touch screen two fingers on the file zoom it. A diff in **Changes** has the same control in its bar. The level is remembered on this device for each kind of file: pages, Markdown, code and text, pictures and diffs. A PDF uses the browser's own viewer and its zoom.

## Where the agents' work is kept

Every project has a home folder in the hub's projects folder, `~/EnsembleProjects/<project>/` by default (you can choose another projects folder in the setup wizard or Settings, before the first project is created). Agents write their documents there rather than leaving them in a chat:

| Path | What it holds |
|---|---|
| `Documents/` | Reports, plans and design notes, named after their task with a simple name, such as `ED-12-search-release-plan.html` or `.md`: words joined with `-`, only letters, digits, `-`, `_` and `.`, so a link to it needs no encoding. The hub says once when an agent's new file breaks this, and renames nothing. Open it from the project's Workspace (under **Tasks & notes** when the project's code lives elsewhere). |
| `ROADMAP.md`, `PO-HANDOVER.md` | The PO's plan for the project and its notes for the next PO session |
| One folder per task | `TASK-HANDOVER.md` (the owner's state when a session hands over) and `REVIEW-LOG.md` (every review verdict); a code task's checkout is its `repo/` folder |

Because these are plain files, you can read them in any editor as well as in the viewer, and [back them up](maintenance.md) to a Git remote of your own.

## Tidy up a project's documents

After some months a project has hundreds of documents, and most of them tell how things were. **Tidy up…**, beside **Documents** in the project's Workspace, makes one documentation of everything that is still true: what the project is, the plan, how to work in it, the open questions, the decisions in force with their reasons, and how things work today. It becomes the project's `ROADMAP.md`, and the documents that are not needed any more go to an archive.

1. Choose **Tidy up…**, then **Prepare**. Every document and every decision is read by a model on your own plan. You can close the dialog and go on; **Stop** ends it, and what was read is kept for the next try.
2. Look at the proposal. **Documentation** is the new text, each line with its sources; mark a line **Obsolete** when it is not true any more, and answer the open questions you want settled. **Obsolete** lists what goes to the archive, and why; keep a document, or say that a decision is still true.
3. Choose **Approve**. Nothing changes before that. **Undo** puts everything back. If an archived document no longer exists, Undo names it and brings back the rest.

The first time takes the longest and uses the most of your plan; the dialog says about how many dollars of usage, worked out from the amount to read, before you choose **Prepare**. Later only what is new is read, and the lines that still hold stay as they are. New agents are pointed to the documentation when they start. They read its general part and then only the subjects they work on, and a PO changes single lines in it; an agent cannot replace it with a much shorter text.

The **Archive** is the last row under Documents. Search it, open what is in it, or use **Restore** to bring one document back; links to an archived document still open it. Nothing in it is deleted by itself: **Empty…** does that, for good, when you ask for it. Nothing else can be uploaded, moved or created in the archive.

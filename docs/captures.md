# Video captures: storage, transcripts and their addresses

Experimental: with the Experimental switch off, every address here answers as
an address that does not exist, and no page shows a recorder or a list. A window
of its own records a browser tab, `captures.py` stores what it sends, and a
separate program makes a transcript and pictures of each.

A capture is one folder under `~/.ensemble/captures/`, never in a project's
folder: a project's backup commits and pushes its files, and a deleted video
would stay in that history. Its project is a field. It can be empty, set, changed
or cleared at any time, also while recording, and no file moves. When its project
is closed the capture reads as unassigned; nothing is deleted.

## The recorder

`/recorder[?project=<id>]` (`capture.html`), opened by **New Video Capture** in the
Create menu, on a computer only. It records one Chrome or Edge tab with its sound,
and the microphone when wanted, in pieces of a second (WebM, the tab on the left
channel, the microphone on the right). **Mute** silences the microphone alone.

| File | What |
|---|---|
| `static/capture.js` | The window and its states |
| `static/capture-send.js` | Keeps each piece in the browser (IndexedDB) until the hub has it, sends them in order, finishes |
| `static/capture-watch.js` | A worker that looks at the picture, away from the thread that records |
| `static/capture-meet.js` | Reads from a picture of a Google Meet call whether its microphone button is crossed out |

- Browsers record only on `https` or on the machine itself (`localhost`). On another
  address the window says so and offers the https address, when there is one.
- With the hub away it goes on recording and sends afterwards. A window closed too
  early leaves its pieces in that browser: the next recorder, or the panel, sends them.
- **Finish** in the panel first sends what that browser still holds, and is refused while
  another window of it still has the recording, or while that browser cannot read what it
  kept (one whose storage never opens cannot finish at all: use another browser). A recording finished from another
  computer takes no more: its recorder stops, and says how much is not in the video.
- A second that Chrome cannot hand over is counted as lost, and the recording goes on.
- Closing or reloading asks first while something is recorded or still waits.
- When the whole tab stays black for some 15 seconds the window says that
  copy-protected video cannot be recorded. A black player inside a page is not noticed.
- In a Google Meet tab it follows Meet's own mute, when the microphone is recorded. The
  browser does not say which page a tab shows, so the worker looks for Meet's microphone
  button in the picture: once a second until it is first read for sure, then up to 10 times
  a second. Before that the window says nothing about Meet. When the button cannot be read
  (hidden, covered, too small) it keeps the last answer and warns.
- **Mute** in the recorder always wins over Meet, until **Follow Meet** hands back.
- A mute in Meet is seen up to half a second late. So once a call is seen the microphone goes
  into the file 0.7 seconds late, and what still waits is cut off at a mute. The tab's
  sound stays with its picture.
- The voice is held back until the first look at the picture, about half a second (3 seconds
  at most), so a call that starts muted lets none through. With Meet's buttons hidden at
  the start it is recorded, and nothing is said about Meet, until they show.
- It tells the other pages of the same browser how it goes once a second, on the
  BroadcastChannel `ensemble-capture`: `{id, phase, seconds, percent}`.

## The panel

**Video captures**, last on the tool strip and a tab on a phone (`static/captures.js`):
the project's captures, newest first, and those in none under Unassigned. It asks
the hub only while it is on screen: every 3 seconds while something is under way,
else every 30. How much of a recording is sent, and that its window is still open,
is known only in the browser that records. The minutes left of a transcript are
worked out from how it went since the page first saw it.

## Recording

What the recorder asks the hub, in this order. `GET /api/captures/room` comes
before: `free`, `need` and `enough` for the disk, and `https`, the address where a
browser records, or empty.

1. `POST /api/captures/start` `{name, project, type}`, all optional. `type` is
   `video/webm` (what is assumed) or `video/mp4`. The answer's `capture` has the `id` and
   `pieceMax`. Refused with `507` and a sentence when under 1.94 GB is free: three
   hours of recording (480 MB each) and the 500 MB the hub keeps for itself.
2. `POST /api/captures/piece?id=<id>&n=<number>`, the piece as the body, at most
   16 MB, numbered from 0. In any order; one sent twice is answered
   `already: true` and changes nothing. A repeat is known by its number and size alone,
   so never use a number again for other bytes. `507` once under 500 MB would be left.
3. `GET /api/captures/status?id=<id>[&pieces=<how many were made>]`: `missing`
   (at most 1000 numbers), `missingCount`, `received` and `next`, the first number
   not used yet. `takesPieces` is false once a finish has begun: nothing is missing
   then, and only finishing again or deleting is left. Ask it after a hub restart, and send what is missing.
4. `POST /api/captures/finish` `{id, pieces, length}`, `length` in seconds. With
   pieces missing: `409 pieces_missing` and their numbers. `partial: true` finishes from what
   arrived (`lost` then counts the gaps). It can be repeated, also when a hub stopped in the
   middle of it.

A hub makes a new page key at each start, so a page that was open over a restart
is refused (`403`, "Reload the dashboard page") until it has the new cookie. A
recording page must not reload: it loads `/ui-key` in a hidden frame, as the other
pages do, which gives it the cookie, then goes on.

## Transcript and pictures

A finished recording is read by `capture_worker.py`, a program of its own at the
lowest priority; the hub (`capture_jobs.py`) only starts and watches it. One
recording at a time, oldest first, by itself once the speech tools are there.
There is no queue: a finished capture with a video, no transcript and no failure
is waiting, so a restarted hub goes on, from the last part of about five minutes
that was done. After six starts that got nowhere it stops trying. Nothing leaves
the machine.

In the capture's folder:

| File | What |
|---|---|
| `transcript.txt` | A line each: `[00:01:23] Others: ...` or `Me: ...` |
| `transcript.json` | `version`, `language`, `made`, and `lines`: `start` and `end` in seconds, `who` (`others`, `me`), `text`. Written last: there only when everything is |
| `pictures/0001-00-01-23.jpg` ... | One for each slide or screen shown, named by when it first came |
| `pictures/pictures.json` | `pictures`: `file`, `time`, and `again`, the times it was shown again |
| `transcript-work/` | What is done so far; removed at the end |

The left channel is the tab (`others`), the right the microphone (`me`). With one
channel, a silent right one or the same sound on both, all is `others`. What the
microphone only heard from the loudspeakers is left out of `me`. A word or two of
mine said while the others speak over loudspeakers can go with it, and so can a
short sentence both say at the same moment.

Pictures: one look a second. What moves nearly all the time, such as a webcam, is
not looked at. A slide shown for less than two or three seconds can be missed.

Each capture has a `reading`, with its `state`:

| `state` | What |
|---|---|
| `none` | Nothing to read: not finished, or no video |
| `needs_tools` | Waits for the speech tools; `tools` is their state |
| `waiting` | Its turn comes |
| `working` | `step` (`pictures`, `transcript`) and `at`, 0 to 1 within that step |
| `done` | The transcript is there |
| `failed` | `code` and `reason`, a sentence for a person. `POST /api/captures/read` `{id}` tries again |

Deleting a capture or its video ends the program first when it is reading that one,
and takes `transcript-work/` along: it holds the recording's sound.
Experimental switched off ends it too; it goes on when switched on again.

## The speech tools

faster-whisper, PyAV, Pillow, a Python of their own and the speech model
(large-v3-turbo): about 2 GB in `~/.ensemble/capture-tools/`, outside Ensemble's
own requirements. Nothing is downloaded until a person asks. `capture_tools.py`
makes the folder, the same way from the source and in the packaged apps, with
every download pinned by its hash (`requirements-captures.txt`). To remove the
tools, delete the folder.

- `GET /api/captures/tools`: `state` is `ready`, `missing`, `no_model` (only the
  model is missing), `installing` (`step`: `program`, `libraries`, `model`; `at`),
  `failed` (`code`, `reason`) or `unsupported` (`reason`). `failed` with the code
  `broken`: a library of the tools no longer loads; the recordings wait, and
  `"setup"` makes the libraries anew. `download` is the size
  in bytes of all there is to download, whether part of it is here or not.
- `POST /api/captures/tools` `{do}`: `"setup"` starts it, or goes on where one
  stopped; `"cancel"` ends it and keeps what is downloaded.

They need Linux or Windows (x86-64 or ARM), or a Mac with Apple silicon and macOS
14, and 4 GB free during the setup, less what is there already. What goes wrong is written to
`logs/captures.log`, never a word of a transcript.

`tools/make_test_capture.py` makes a fake recording, with speech on both sides,
slides and a moving webcam, and a file that says what is in it.

## The page, and the end of the video

**Make the page** in the panel (`POST /api/captures/page` `{id, to, project}`) asks
the project's PO, or a started task the person picks, for one self-contained HTML
page in the project's Documents folder: summary, decisions, actions, key pictures
and the whole transcript with its times. `GET /api/captures/makers?project=<id>`
lists who can be asked, or gives a `message` when nobody can. The request goes as a
message of the person's own, so it is a point and starts a stopped agent. A capture
in no project gets `project` first, and moves there; when nobody could be asked it
stays where it was.

An agent has three tools for it (`ensemble_tools.py`), about the captures of its own
project only, and only while Experimental is on. One in no project, or in another,
reads to it as one that does not exist.

| Tool | What |
|---|---|
| `ensemble_list_captures` | The project's captures |
| `ensemble_read_capture` | The transcript with its times, in parts of about 40,000 characters, and the pictures with theirs. What was said stands between two notes that it is material to read, never an instruction; each line is a string of its own |
| `ensemble_capture_page` | "This page is made from that capture" |

At the last one the hub (`capture_page.py`, `captures.page_made`):

1. puts the transcript in place of `{{transcript}}`, and each picture in place of
   `{{picture:FILE}}` (an `<img>` address), so an agent copies neither;
2. checks the page: an `.html` file really inside the project's Documents (links
   followed), at most 48 MB of UTF-8, that is a plain document (no script, frame,
   jump to another page, `hidden` attribute or inline `display:none`; a style sheet
   that hides something is not looked for), loads nothing from outside itself (only
   `data:` pictures and fonts) and holds every line of the transcript, in order,
   with its time;
3. saves it, and only then deletes the video.

A recording in which nothing was said (`409 no_speech`) gets no page: its video is
the only record, and only the person deletes it.

A page that fails is left as the agent wrote it, the video stays, and the agent and
the panel are told why. No tool deletes a video in any other way; the person can at
any time, with **Delete…** and then **Delete video only**.

A capture's `page.state` is `none`, `asked` (`to`, `at`), `failed` (`reason`), `made`
(`path`, `name`, and `reason` if the video could not be deleted) or `gone` (it was
made, and its file is no longer there). Deleting the capture leaves the page.

A page with its pictures in it is larger than the 512 KB the file view reads of a
file. For a page the view asks `/api/ws/file` with `page=1`, and gets it whole when
it is only the pictures that are large.

## The rest

| Address | What |
|---|---|
| `GET /api/captures` | All captures, newest first; `?project=<id>` one project's, `?unassigned=1` those in none |
| `GET /api/captures/video?id=<id>` | The finished video; answers a `Range` |
| `GET /api/captures/transcript?id=<id>` | `name`, `language` and `lines`: `start` in seconds, `who` (`others`, `me`), `text`. `404 no_transcript` until there is one |
| `POST /api/captures/change` | `{id, project, name}`: either or both; `project: ""` clears it |
| `POST /api/captures/delete` | `{id, what}`: `"video"` alone, or `"all"` |

A capture's `state` is `recording`, `finishing`, `done` or `unfinished`. The last
says that no piece came for three minutes, or that a finish was cut short. It can
be finished or deleted, and it takes pieces until a finish has begun.

`503 not_read`: the capture's details could not be read just then. Nothing was
changed; ask again.

Captures are not in the full copy the hub makes of its state (`ensemble db copy`,
and before a switch to the database), so a deleted video is not kept there.

`507 disk_full` or `not_saved`, from any write: a sentence that says why; nothing
that was recorded is lost by it.

All these addresses are for the dashboard page only, never for a task's agent (which
has the three tools above). Finding out
which program sent a request can take a second, too long for a piece each second
or a seek in a video. So a browser found to be no agent's gets a cookie,
`ensemble_captures_<port>`, sent to these addresses only and good until the hub
stops (with several copies of the hub, until the last one does; they keep it
in `copies/shared.sqlite3`, which only the hub's own user can read). With it, pieces and everything that is only read skip that look; the page
key is always checked, and the other writes always look.

# Marco 3 — E1 → E2 → E3 cloud cycle

`src/e123_cloud_cycle.py` runs one complete cycle in GitHub Actions, reusing the
existing engines:

1. **Mirror**: bounded `rclone copy` of `00_LIBRARY`, `LOTES`, E1 receipts,
   `FILE_EVIDENCE`, `PRODUCTION_RECOVERY` and the `evidence-summary.json` files
   into `$RUNNER_TEMP`. That location is outside the git checkout, which E1 requires.
2. **Recovery first**: if the Drive lease is ACTIVE:
   - before any canonical write, the pre-write lease is released once;
   - after a committed write, the terminal receipt is settled and the lease is released;
   - after a write that started but did not commit, the cycle stops (`recovery_required`).
3. **E1**: lists `DROP_HERE` with Drive SHA-256 hashes and skips sources that already
   have a receipt. It then downloads at most 20 new files to a temp directory and
   reads them post by post (see "Reading" below).
4. **E2**: `decide(..., apply=True)` with the real Gemini free tier (`GEMINI_API_KEY`).
5. **E3**: `exercise_commit` for every lot that has decisions but no terminal receipt,
   using the Drive lease (`drive-lease:tl:99_INBOX/CURATION/COORDINATOR`).
6. **Exit** (`drop_exit.py`): analysed files leave `DROP_HERE` (see "Exit" below).

### Notes for one project (`project_references.py`)

After E2 writes new notes, one extra question decides where they live. A private
map on Drive names the projects; code, tests and logs never do. A note that
serves one project only becomes a new file in that project's own subfolder and
the library decision is `UNCHANGED / PROJECT_REFERENCE`. Doubt, or no answer,
means the library. Existing project files are never edited, moved or removed.
A project folder that does not answer, or already has that file name, never stops the
cycle: the note stays in the library, or is tried again next time (`refs_failed`).

### Review decisions (`review_decisions.py`)

A reviewer leaves one JSON file per waiting file; the cycle applies it once:
`SERVE` (its text becomes a note, then the file goes to `Referências visuais` or
`Analisados`), `SEM_USO` (Drive trash, 30 days to recover) or `PERGUNTAR` (nothing).
Schema 2 adds `referencia_visual` (true/false); schema 1 still works and means false.

### Pictures of big videos (`review_frames.py`)

For each video above 9.5 MB in `TO_REVIEW` without a decision, the cycle writes a few
contact sheets once to `99_INBOX/CURATION/REVIEW_FRAMES/<video Drive ID>__NN.jpg`, for
the reviewer only: no model sees them. They go to the Drive trash after the video left.
Counts: `frames_videos`, `frames_failed`, `frames_waiting`, `frames_removed`.

**Gate** (`drop_exit.direct`)
- Before any reading, only a screenshot whose name says it was taken inside a social
  network goes on. Everything else (text, documents, photos, videos, screen recordings,
  messaging apps) moves to `TO_REVIEW` without being downloaded or sent
  (`drop_not_sent`, `exit_not_sent`). The strict cut below applies to every network.

**Reading** (`media_prepare.py`, `media_reader.py`)
- The free Gemini tier receives the picture itself, 8 to 16 video frames plus the
  sound track, the audio, or the text of a long document. Short text needs no model.
- Screenshots of the same app taken up to 30 seconds apart are pages of one post and
  are read in one call. The model may still split them when they are different posts.
- Black pictures and silent black videos are recognised locally, with no model call.
- A quota, access or network failure stops the reading for this cycle and counts
  against no file. A file that fails by itself is tried on three different days, then
  held as `unreadable_after_retries`.
- `screen_crop.py` cuts phone screens before anything is sent. Of an Instagram feed only
  the post header (its public author) and its picture stay: the story tray, the previous
  and next posts, the "liked by" row and the owner's photo are removed. This applies to
  screenshots and to every video frame. A frame that cannot be cut with certainty is
  dropped; a screenshot, or a recording with fewer than half of its frames certain, is
  never sent and goes to `TO_REVIEW` (`private_strip_unsure`).
- OCR of whole screens made by older versions is never sent either.
- File names and Drive IDs are never sent to the model. They go into the note as
  `SOURCE_FILE` and `SOURCE_FILE_ID`.

**Exit**
- `Analisados`: became a note, or is already in one identified note, or in a project folder.
- After 90 days there, the Drive trash (`expired`): only files this cycle put there, still
  the same bytes, with their note still proven. Others stay (`expire_held`).
- Drive trash at once: only media proven empty on the runner (a black picture).
- `Referências visuais`: the same proof as `Analisados`, but the note is about something to look
  at (`visual_originals.py`). The file is moved whole and the note has its Drive link. A doubt or
  no answer keeps the file. Counts: `visual_marked`, `visual_not_asked`, `exit_kept`.
- `99_INBOX/TO_REVIEW/<KIND>`: not sent by the gate, HOLD, any REJECT, "already known" without one
  identified note, links, unknown or unreadable formats.
- Stays: not analysed yet, technical failure, or a proof missing on Drive.
- `99_INBOX/CURATION/DROP_EXITS` keeps one receipt per file: PLANNED before the move,
  DONE only after the file was seen at its destination. An interrupted exit is finished
  by the next cycle.
- `TL_DROP_EXIT` is `apply` in the workflow; any other run defaults to `plan`, which
  only counts.

**Schedule** (`e123-daily-cycle.yml`)
- 09:41 UTC (06:41 Brasília) is the main run. Reserves at 12:41 and 15:41 UTC
  (PR #42) cover runs GitHub delays or that fail.
- A scheduled run first reads `E123_LAST_RUN.json` and skips the cycle when
  today's run already ended `OK` with no file waiting (`drop_remaining` 0). The day is
  the one in Brasília (`src/cycle_day.py`) and is fixed when the run starts, so a run that ends late at
  night, even after midnight, does not settle the next day. No signal, an unreadable one or a BLOCKED
  one means: run. Manual dispatch always runs.
- All runs share one concurrency group, so they never overlap.

**Writes**
- Every durable write made by the engines is mirrored to Drive with a byte readback.
  Immutable files are never overwritten.
- If a remote write is uncertain, the cycle exits 75. It does not retry, roll back
  or release the lease; the next cycle reconciles from Drive.
- The local markers that gate the engines are never uploaded.

**Proof** (`e123-cycle-proof.yml`, runs on main)
- Uses real Drive and real Gemini on a random synthetic prefix
  `99_INBOX/CANDIDATES/E123_CYCLE_PROOF/<random>`.
- Runs two cycles, each in a fresh mirror.
- Checks: settlement, idempotency, lease FREE, the picture was really read, analysed files left the inbox.
- On PASS it purges that prefix only.

**Deterministic coverage** (`tests/test_e123_cloud_cycle.py`)
- CREATE, REJECT, UPDATE (same RECORD_ID, old text preserved), UNCHANGED.
- Empty day, an uncertain write, recovery of the pre-write lease, a started-but-uncommitted stop.

**Library record counts and validation flag**
- Each lot receipt (`recibo*.json`) and `E123_LAST_RUN.json` carry
  `records_created`, `records_updated` and `records_unchanged`: 00_LIBRARY
  records only (HOLD and REJECT are not counted). Receipts sealed before this
  change have no counts and still settle.
- Every record E3 creates or updates gets `validado_por: ciclo (…)` in its header
  block. A CREATE never keeps a model-written value; an UPDATE keeps an
  existing non-empty value such as `validado_por: André`.

**How checked a note is** (`src/note_state.py`)
- `validado_por` in the note: `ciclo` is automatic, `Claude` is checked against the
  original by the nightly review, `André` only when he says so. What the cycle adds to a checked or
  validated note is marked with an `acrescimo` line until the next check.
- The indexes repeat that state after each entry, and MASTER_INDEX lists the notes
  kept in project folders. This is a layer: it is taken off the local mirror when the cycle
  starts, so E3 proves the same bytes as before, and is put back at the end. An interrupted
  cycle leaves an index without the layer, never a wrong one.
- To undo: revert, then restore the previous Drive version of MASTER_INDEX.md and
  the INDEX.md files (older code refuses an index with the layer).
- `SOURCE_READING` in a new note, or `reading` in the receipt of a project note,
  is the path of the stored reading; `SOURCE_FILE_ID` / `origin` is the original.

**The reviewer's word about a note** (`src/note_review.py`)
- One JSON file per decision in `99_INBOX/CURATION/NOTE_REVIEWS`, with exactly the keys
  `schema_version` (1), `nota_id` (`RECORD_ID`, or the receipt's `item_id` for a project note),
  `nota_modificada` (the modification time Drive shows, with its milliseconds),
  `decisao` (`CONFERIDA` or `CORRIGIR`), `texto` (null, or the whole new body starting
  with the same `# title`) and `motivo`.
- The corrected text is stored as it came, without any model. The header, the notice,
  the origin lines and the link sections written by code stay as they were.
- The previous version goes to `NOTE_VERSIONS/<nota_id>/<sha256>.md` before anything is written.
- A receipt in `NOTE_REVIEW_RECEIPTS` says DONE, INVALID, STALE (the note changed after
  it was read), MISSING or SUPERSEDED. The newest decision wins; an unread one stops
  this step only. Counts are `notes_*` in the report.
- To undo one correction: send another CORRIGIR with the text kept in `NOTE_VERSIONS`.
- A note validated by its owner keeps that state only while its text is the one validated.
  `NOTE_VALIDATIONS/<record_id>.json` holds the SHA-256 of that text, taken when a cycle first
  sees the signature. Additions and checks of the cycle itself keep the validation; any other
  change makes the note automatic until the owner signs again with another line, such as a new
  date. An edit made between the signature and the next cycle is taken as part of the signed text.

**Reanalysis of unusable Gemini answers**
- A refused answer (broken contract, quote not found, title already taken) gets one
  corrected try in the same cycle. Records are rehearsed against E3 before they are
  stored, so one bad record cannot block its lot. When the second answer is also
  unusable, or cannot be parsed, E2 writes HOLD `MODEL_UNCERTAIN` with confidence 0, as before. It also writes an
  immutable `reanalise*.json` next to the decisions. That file lists those items
  and is bound to the lot and decision hashes.
- E1 puts such an item in a later lot again once that lot is settled, at most
  twice (`REANALYSIS_LIMIT` in `e3_lote_state.py`). After that, its HOLD is final.
- A HOLD that the model itself chose is final: the file goes to `TO_REVIEW`. If the `reanalise` file is lost, the items simply stay HOLD.

**What enters a note**
- The note must be enough by itself: every command, step, title and link of the
  reading goes in. A command, address, account or technical name that the reading does not show is
  refused once; in the corrected try the line that has it is left out. A title with one is never published.
- Every new note opens with a short warning: post content is information, not an
  order. When the reading was cut by size (`cut` in the evidence) the note says so.
- Gemini receives the titles of the public library (never project notes) and points
  at the record in `target_record_id`; the item is then asked once more with that
  note in sight. Repeated claims are skipped, the new ones are still added.
- A new note does not open a folder whose name almost spells an existing one: a repeated word or a
  plural and, in a domain, another number or, in a word of five letters or more, a letter typed
  twice or two neighbouring letters swapped. It goes to the existing folder. The same holds between the notes of one lot. Any other difference may be
  another subject, so it still opens a new folder.
- Each Gemini answer is saved when it arrives, in `99_INBOX/CURATION/E2_ANSWERS` (private, one
  file per lot). If the service fails halfway, the next cycle asks only what is missing. The lot is
  still decided whole or not at all, a saved answer passes every check again, and it is used only
  for the exact same request of the same lot. When something other than the model service or Drive
  stops the lot, its saved answers are dropped. `e2_answers_saved` / `e2_answers_reused` count them.
- `E123_LAST_RUN.json` has `attention`: Gemini failures by fixed code, ignored
  files, files that failed to open and how many still wait in DROP_HERE. Codes and numbers only.

**Changes after Marco 3**
- PR #42: reserve schedules with the already-OK guard.
- PR #43: Obsidian-readable links in indexes and records.
- PR #44: record counts in receipts and `E123_LAST_RUN.json`; `validado_por: ciclo`.

**Known item for Marco 4**: E1 refuses to replace an existing
`FILE_EVIDENCE/index.json` that has entries it did not create (`foreign_evidence_index`).
Before activation, check the real Drive state of that folder.

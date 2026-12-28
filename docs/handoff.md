# Handoff: events in, digested receipts out

`handoff` drives normalized events through the [continuity](continuity.md) store and makes receipts of what that store accepted.
The store stays the only state; this command keeps no file of its own.

Source only: not installed, no hook set up, no real message ever sent or received through it. All examples are made up.

## Run it

    python examples/handoff/demo.py              replay and bundle, step by step; ends with 1 if a claim fails

From `src`, with a continuity store that already has the team and a claimed task:

    python -m fleet_ai handoff replay EVENTS --store S --json
    python -m fleet_ai handoff bundle EVENTS --store S --json
    python -m fleet_ai handoff reduce PAYLOAD --provider claude --at TIME --json     (standard input without PAYLOAD)

## Replay

`handoff --help` lists the event types. `examples/handoff/events.json` shows the file. Every field is present in every event; a fact
nobody saw is `"unknown"`. Ids and codes take letters, digits and `._:#-` only, so a sentence, path or address does not fit.

| Event | Store command | Store state after |
|---|---|---|
| review_requested | `submit --send` | intended |
| send_intended | `effect intend --kind send` | intended |
| send_unknown, held | `effect record --outcome unknown`, `held` | sent_unknown |
| transport_receipt | `effect record --outcome receipted` | receipted |
| expired, delivery_settled | `effect reconcile --outcome not-done`, `done` | reconciled_not_done, reconciled_done |
| picked_up | `effect pickup`, by the recipient's own seat | picked_up |
| review_returned | `verdict` | |
| checkpointed, resumed | `checkpoint`, `resume` | |

Each event is `applied`, `duplicate`, `pass_reused`, `refused` with a code, or `skipped`. The store decides, except for what it cannot
see in one request: `WRONG_RECIPIENT`, `WRONG_SENDER`, `WRONG_SEAT`, a send reported with another revision, a claim without evidence,
`WRONG_SESSION` (a `session_ref` that is not the bound session's), `OLDER_EVIDENCE`, and an event id used twice in one file.

- **A task stops at its first refused event.** Its later events are `skipped`, because they were recorded by someone who did not know of
  the refusal. Other tasks go on. So the same file, in any order, replayed again or after an interruption at any event, gives the same
  store and the same outcomes, with `duplicate` for what was already recorded. This holds while nothing else writes to those tasks.
- **Same id, other content is refused.** The store keeps a digest of the whole event as its evidence. An event it holds is a
  `duplicate`, whatever came later. That is not leave to act again: read `continuity status` for who holds the task.
- **Older evidence never clears a later hold.** `expired` and `delivery_settled` must name the task's last event as their prior, and are
  refused when their stated time is before that of an earlier report on the same send.
- **Every event that moves the task names its prior event** too. A report on a send that ends no doubt may leave it unknown.
- **A PASS belongs to one digest.** Asking again for a passed revision sends nothing. When it is also the current revision, nothing is
  recorded, so the next event follows the same prior.
- **The next action** follows the latest send to the reviewer of the revision in review: send again after `expired`, otherwise review it.
  A send to another seat never counts. A task that has passed, was checkpointed or is on a newer revision keeps its own.

### When a task stopped

`delta.halted` names each stopped task, the refused event, the code and `last_event`, the last event the store holds for that task.
The refused and skipped events are not in the store. Work on a copy of the file, one stop at a time:

1. **`STALE_EVENT`:** the event names a prior that is not the task's last event, often because that one was removed, refused or never
   recorded. If the event did happen after `last_event`, set its `prior_event` to `last_event`. `prior_event` is only a link, so this
   changes no evidence. If it happened earlier, or you cannot tell, remove it. This matters most for `expired` and
   `delivery_settled`: an old one must not end a newer hold.
2. **`EVENT_CONFLICT`:** the id already stands for other content. Remove the wrong version. If both things happened, give this one a new id.
3. **Any other code:** remove the event (for `UNKNOWN_WORK`, first add the task if it is a real one). It did not happen that way, came too late, or was a mistake that the store rightly refused. If
   it only stood too early in the file, move it to its true place instead.
4. Change or remove every identical copy of the event in the file in the same way. Replay the corrected file. What was recorded before
   reads `duplicate`. Repeat from 1 if the task stops again; each round settles one event, so this ends.
5. Retire the old file once a corrected one has been replayed. The task has moved on, so the old file could now have an event accepted
   that you removed.

Never alter evidence to make an event fit: not its time, revision, outcome, sender, recipient, seat, generation or evidence reference.

A file with a malformed event is refused whole, before anything is recorded.

`STORE_BUSY` is no refusal: replay stops there and nothing is concluded. Run the same file again.

## Bundle

For the host's existing writer to record once. A receipt is made only for an event whose exact content the store holds.

| Recorder field | From |
|---|---|
| matter, work, task | `matter`, `work`, `task` |
| provider, profile, seat | `provider`, `profile`, `seat`, `generation` |
| event type, observed time | `type`, `observed_at` (as the caller stated it) |
| sender, recipient | `sender`, `recipient`: seat ids checked against the store's roster |
| revision digest, artifact reference | `revision`, `artifact` |
| outcome, reason, prior event | `outcome`, `reason`; `prior_event` as the store recorded it |
| no raw transcript | there is no field for one; `session_ref` is a digest of the store's session id |

`operations` keeps `sent`, `held_or_expired` and `pickup` apart for each send, with seconds between event times. `works` has `review`,
and `installed` and `served_live`, which are always `"unknown"`: nothing here installs anything or reads a page.
`receipt_digest` and `bundle_digest` detect a change. They are digests, not signatures, and do not say who made the bundle.
`source` is `synthetic` or `observed`, as the file says, and is inside every receipt's digest.

## Reduce

Turns one native payload into metadata. Only listed words, digests, a time or `"unknown"` can come out; a value outside the documented
words reads `unlisted`. Prompt, message, tool input, tool answer, title, path and folder are never copied, in errors either.
The result is an observation with unknown work, seats and revision, not an event that can be replayed as it is.

**Claude Code hooks** (`https://code.claude.com/docs/en/hooks`, read 28 December 2026):

- Payloads carry no time, so `--at` states it or it stays unknown.
- `PostToolUse` of `SendMessage` gives `send_unknown`. The tool may have answered "Not sent", or the message may be held; that answer
  is text and is not kept.
- No hook proves a pickup. `UserPromptSubmit` also runs for a message from another session, but no documented field says so.
- No hook is documented for a held or expired message. A session in the Desktop app cannot show the approval dialog, so a message
  held by default there expires (`https://code.claude.com/docs/en/cross-session-messaging`).

**Codex app-server**: `thread/started`, `turn/started` and `turn/completed`, with thread and turn ids as digests, status and time.
Other methods are refused. `turn/started` says a turn began, not whose message began it. A sender that holds the turn id from its own
`turn/start` answer could match it to `turn_ref`; this command does not do that. The protocol has no held or expired message,
no named recipient seat and no review verdict for a revision, so those are unsupported.

## Not verified

- No real named sender and recipient. The step that would prove it, once authorised: two named Claude Code sessions of the same OS
  user on one machine, both `crossSessionInbound: accept`; one sends a made-up task's digest with `SendMessage`; the recipient's own
  session records `picked_up` with its evidence; then `replay` and `bundle` of those events with `source: observed`.
- No real hook payload was read; the field names come from the documentation.
- That a bundle reaches the host's recorder. Its writer has not seen one, and its schema was not available here.
- Who recorded an event, and when, is stated by the caller. Clocks of two machines can differ; a negative time reads `"unknown"`.
- A digest hides an id that is hard to guess. It does not hide a short or guessable one.

"""Replay handoff events into the continuity store, and make digested receipts of what it accepted.

replay    drive each event through the continuity store's own rules; say what was applied or refused
bundle    receipts for the events that store holds, with every fact nobody recorded marked "unknown"
reduce    one Claude Code hook payload, or Codex app-server notification, as metadata without its text

The store stays the only state: this command keeps no file of its own. An events file holds
schema_version "1", source ("synthetic" for made-up data, else "observed") and events; each event has
exactly the fields in EVENT below, with "unknown" where a fact was not seen. The store records the
digest of the whole event, so an event id can never be used again with other content. An event that
moves the task or ends a doubt must name its prior event. A task stops at its first refused event, so
replaying a file again, or after an interruption, never accepts what was refused before.

  review_requested, send_intended     about to send a revision to its paired reviewer (first, or again)
  transport_receipt, send_unknown     the transport took it, or gave no clear answer
  held, expired, delivery_settled     set aside by the recipient's side; dropped there; found to have arrived
  picked_up, review_returned          the recipient itself has it; its verdict on that exact revision
  checkpointed, resumed               the handover to another profile or session

Nothing is sent, no network is used, and neither who recorded an event nor its time is authenticated.
"""
import collections
import datetime
import json
import re
import statistics
import sys
from pathlib import Path

from fleet_ai import cli
from fleet_ai.commands import continuity
from fleet_ai.contract import InputError, digest, receipt

VERSION, UNKNOWN = "1", "unknown"
EVENT = ("event_id", "type", "matter", "work", "task", "provider", "profile", "seat", "generation", "session_ref",
         "observed_at", "sender", "recipient", "revision", "artifact", "operation", "outcome", "reason", "evidence", "prior_event")
NEEDED = ("event_id", "work", "profile", "seat", "sender", "recipient", "revision")
SENDS = ("review_requested", "send_intended", "transport_receipt", "send_unknown", "held", "expired", "delivery_settled", "picked_up")
TYPES = SENDS + ("review_returned", "checkpointed", "resumed")
REPORTS = SENDS[2:]
CLEARS = ("expired", "delivery_settled")  # these end a doubt
# These act on what the task was at that moment, so each names the event it follows; the store refuses it if there is a later one.
FOLLOWS = ("review_requested", "send_intended", *CLEARS, "review_returned", "checkpointed", "resumed")
UNPROVEN = ("review_requested", "send_intended", "send_unknown", "checkpointed")  # these claim nothing that needs evidence
WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:#-]{0,119}")  # no spaces, slashes or @: not a sentence, a path or an address
SHA = re.compile(r"[0-9a-f]{64}")

# reduce: the only values that can come out are these words, a digest, a time, or "unknown"
TOOLS = ("SendMessage", "SubagentHandback", "Agent", "TaskCreate", "TaskUpdate")
HOOKS = {   # hook event -> the field that says more, and the documented words it may hold
    "SessionStart": ("source", ("startup", "resume", "clear", "compact", "fork")),
    "SessionEnd": ("reason", ("clear", "resume", "logout", "prompt_input_exit", "other")),
    "StopFailure": ("error", ("rate_limit", "authentication_failed", "oauth_org_not_allowed", "account_on_hold", "billing_error",
                              "invalid_request", "model_not_found", "server_error", "max_output_tokens", "cloud_credential_error",
                              "unknown")),
    "Interrupt": ("reason", ("stop", "permission_denied", "rewind", "other")),
    "Notification": ("notification_type", ("permission_prompt", "idle_prompt", "agent_needs_input", "agent_completed",
                                           "quota_auto_resume_fired", "quota_auto_resume_stale", "quota_auto_resume_disabled")),
    **dict.fromkeys(("UserPromptSubmit", "Stop", "SubagentStart", "SubagentStop", "TeammateIdle", "TaskCreated", "TaskCompleted",
                     "PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest", "PermissionDenied"), (None, ()))}
CODEX = ("thread/started", "turn/started", "turn/completed")
TURN = ("completed", "interrupted", "failed", "inProgress")


def add_arguments(parser):
    actions = parser.add_subparsers(dest="action", required=True, metavar="action")
    for name, text in (("replay", "drive the events through the store"), ("bundle", "receipts of what the store accepted")):
        command = actions.add_parser(name, help=text, allow_abbrev=False)
        command.add_argument("events", metavar="EVENTS", help="events file, as JSON")
        command.add_argument("--store", metavar="FILE", help='the continuity store; or "store" in the settings')
    reduce_ = actions.add_parser("reduce", help="one native payload as metadata only", allow_abbrev=False)
    reduce_.add_argument("payload", metavar="FILE", nargs="?", help="the payload, as JSON; standard input when left out")
    reduce_.add_argument("--provider", required=True, choices=("claude", "codex"))
    reduce_.add_argument("--at", metavar="TIME", help="when it was seen, with its offset; hook payloads carry no time")


# ---- the events file

def bad(message):
    raise InputError("EVENTS_INVALID", message)


def pairs(items):
    if len(dict(items)) != len(items):
        raise ValueError("a field appears twice")
    return dict(items)


def load(path):
    try:
        value = json.loads(Path(path).read_text("utf-8-sig"), object_pairs_hook=pairs)
    except (OSError, ValueError, RecursionError):
        raise InputError("EVENTS_UNREADABLE", "the events file is missing or is not readable JSON") from None
    if not isinstance(value, dict) or set(value) != {"schema_version", "source", "events"} or value["schema_version"] != VERSION:
        bad(f'the file needs exactly schema_version "{VERSION}", source and events')
    if value["source"] not in ("synthetic", "observed") or not isinstance(value["events"], list):
        bad("source must be synthetic or observed, and events a list")
    owner = {}
    for n, event in enumerate(value["events"], 1):
        check(event, f"event {n}")
        if event["type"] in SENDS and owner.setdefault(event["operation"], event["work"]) != event["work"]:
            bad(f"event {n} operation is already used by another work")
    return value


def check(event, where):
    if not isinstance(event, dict) or set(event) != set(EVENT):
        bad(f"{where} needs exactly: {', '.join(EVENT)}")
    if event["type"] not in TYPES:
        bad(f"{where} type must be one of: {', '.join(TYPES)}")
    if type(event["generation"]) is not int or event["generation"] < 1:
        bad(f"{where} generation must be a whole number from 1")
    for name in set(EVENT) - {"generation", "observed_at"}:
        if not isinstance(event[name], str) or not WORD.fullmatch(event[name]):
            bad(f"{where} {name} must be an id or a code of at most 120 letters, digits and ._:#- (or \"unknown\")")
    needed = NEEDED + (("operation",) if event["type"] in SENDS else ()) + (("prior_event",) if event["type"] in FOLLOWS else ())
    missing = [name for name in needed if event[name] == UNKNOWN]
    if missing:
        bad(f"{where} cannot be replayed while this is unknown: {', '.join(missing)}")
    for name, pattern in (("revision", continuity.revision), ("observed_at", when)):
        try:
            pattern(event[name])
        except (ValueError, AttributeError, OverflowError):
            bad(f"{where} {name} is not " + ("a full sha256 or git id" if name == "revision" else 'a time with its offset, or "unknown"'))
    if event["session_ref"] != UNKNOWN and not SHA.fullmatch(event["session_ref"]):
        bad(f"{where} session_ref must be the digest that reduce gives, never the native id")
    if event["session_ref"] != UNKNOWN and event["provider"] == UNKNOWN:
        bad(f"{where} session_ref needs its provider")
    allowed = {"review_returned": ("pass", "fail"), "checkpointed": ("pass", UNKNOWN)}.get(event["type"], (UNKNOWN,))
    if event["outcome"] not in allowed:
        bad(f"{where} outcome must be {' or '.join(allowed)}")


def when(value):
    return None if value == UNKNOWN else datetime.datetime.fromisoformat(continuity.moment(value))


def opaque(provider, kind, value):
    """A native id as a digest: the same id always gives the same reference, and the id is not kept."""
    return digest([provider, kind, value]) if isinstance(value, str) and value else UNKNOWN


def mark(event):
    """What the store keeps as the event's evidence: a digest of every field, and the stated time for a later comparison."""
    return f"handoff:{event['type']}:{digest(event)}:{event['observed_at']}"


def stated_time(evidence):
    """The time in a mark made here, or None. Evidence recorded directly through continuity is free text, whatever it starts with."""
    parts = (evidence or "").split(":", 3)
    if len(parts) != 4 or parts[0] != "handoff" or parts[1] not in TYPES or not SHA.fullmatch(parts[2]):
        return None
    try:
        return when(parts[3])
    except (ValueError, OverflowError):
        return None


# ---- replay: the continuity command does the deciding

PARSER = cli.Parser(prog="continuity", allow_abbrev=False)
continuity.add_arguments(PARSER)


class Busy(Exception):
    """The store could not be read or written now. That says nothing about the event, so nothing is concluded from it."""


def store_do(store, action, work, **options):
    words = [*action.split(), work, f"--store={store}", *(f"--{k}={v}" for k, v in options.items() if v is not None)]
    args = PARSER.parse_args(words)
    args.settings, args.settings_dir = {}, Path.cwd()
    said = continuity.run(args)
    if "STORE_BUSY" in said["reason_codes"]:
        raise Busy
    return said


def misfit(event, task, history):
    """What the store cannot see in one request: who the event says it was for, which revision a send carried, and when."""
    engineer, reviewer, kind = task["engineer"], task["reviewer"], event["type"]
    route = (reviewer, engineer) if kind == "review_returned" else (engineer, engineer) if kind in ("checkpointed", "resumed") \
        else (engineer, reviewer)
    if event["recipient"] != route[1]:
        return "WRONG_RECIPIENT"
    if event["sender"] != route[0]:
        return "WRONG_SENDER"
    if kind in ("review_requested", "send_intended", "transport_receipt", "send_unknown", "held", "resumed") and event["seat"] != engineer:
        return "WRONG_SEAT"
    if kind == "resumed" and event["revision"] != task["revision"]:
        return "STALE_DIGEST"
    if kind in REPORTS and any(effect["operation_id"] == event["operation"] and effect["digest"] != event["revision"]
                               for effect in task["effects"]):
        return "STALE_DIGEST"
    if kind in CLEARS and event["observed_at"] != UNKNOWN:  # the prior event gives the order; a stated time must not contradict it
        seen = [stated_time(old["evidence_ref"]) for old in history if old["operation_id"] == event["operation"]]
        if any(at and when(event["observed_at"]) < at for at in seen):
            return "OLDER_EVIDENCE"
    return "EVIDENCE_MISSING" if kind not in UNPROVEN and event["evidence"] == UNKNOWN else None


def had_pass(event, history):
    """Whether, at the prior event it names, the asker held the task and this exact revision had its PASS.
    Judged on recorded history up to there, so the answer never changes, however far the task has moved since."""
    prior = next((old["seq"] for old in history if old["event_id"] == event["prior_event"]), 0)
    past = [old for old in history if old["seq"] <= prior]
    claims = [(old["profile_id"], old["generation"]) for old in past if old["action"] in ("claimed", "resumed")]
    submitted = [old["digest"] for old in past if old["action"] == "submitted"]
    return claims[-1:] == [(event["profile"], event["generation"])] and submitted[-1:] == [event["revision"]] and any(
        old["action"] == "passed" and old["digest"] == event["revision"] for old in past)


def drive(store, event, task, history):
    """One event that the store does not hold yet. Returns (result, code)."""
    kind, work, revision, engineer = event["type"], event["work"], event["revision"], event["sender"]
    code = misfit(event, task, history)
    if not code and event["session_ref"] != UNKNOWN:
        try:
            bound = continuity.session_of(store, event["profile"], event["seat"], event["generation"])
        except continuity.Refused:  # a plain read refuses only when the store is busy
            raise Busy from None
        code = "WRONG_SESSION" if bound and event["session_ref"] != opaque(event["provider"], "session", bound) else None
    if code:
        return "refused", code
    who = {"profile": event["profile"], "generation": event["generation"], "event": event["event_id"],
           "prior": None if event["prior_event"] == UNKNOWN else event["prior_event"]}
    proof, seat, send = {"evidence": mark(event)}, {"seat": event["seat"]}, {"operation": event["operation"]}
    reused = False
    if kind == "review_requested":  # a revision that already has its PASS goes to nobody
        reused = any(old["action"] == "passed" and old["digest"] == revision for old in history)
        said = store_do(store, "submit", work, **who, digest=revision, **proof, send=None if reused else event["operation"])
        if said["reason_codes"] in (["SAME_REVISION"], ["STALE_EVENT"]) and had_pass(event, history):
            return "pass_reused", "SAME_REVISION"
    elif kind == "send_intended":
        said = store_do(store, "effect intend", work, **who, **send, **proof, kind="send", target=event["recipient"], digest=revision)
    elif kind in ("transport_receipt", "send_unknown", "held"):
        outcome = {"transport_receipt": "receipted", "send_unknown": "unknown", "held": "held"}[kind]
        said = store_do(store, "effect record", work, **who, **send, **proof, outcome=outcome)
    elif kind in CLEARS:
        # the next step changes only while this is the latest send of the revision now in review; otherwise it stays as it is
        waiting = task["state"] == "in_review" and not task["checkpoint_event"] and task["revision"] == revision \
            and task["effects"] and task["effects"][-1]["operation_id"] == event["operation"]
        step = task["next_action"] if not waiting else f"{engineer}: send this exact revision again" if kind == "expired" \
            else f"{event['recipient']}: review this exact revision"
        said = store_do(store, "effect reconcile", work, **who, **send, **proof, **seat, next=step,
                        outcome="not-done" if kind == "expired" else "done")
    elif kind == "picked_up":
        said = store_do(store, "effect pickup", work, **who, **send, **proof, **seat)
    elif kind == "review_returned":
        said = store_do(store, "verdict", work, **who, **proof, **seat, digest=revision, result=event["outcome"])
    elif kind == "checkpointed":
        good = event["outcome"] == "pass"
        said = store_do(store, "checkpoint", work, **who, **proof, **seat, artifact=revision, reviewed=revision if good else None,
                        next=f"{engineer}: " + ("release this exact revision" if good else "continue from this exact revision"))
    else:
        said = store_do(store, "resume", work, **who, authority=mark(event))
    if said["status"] != "usable":
        return "refused", said["reason_codes"][0]
    return "pass_reused" if reused else "applied", None


def step(store, event, first, halted, seen):
    """One event of the file, in order. A task stops at its first refused event: whatever follows was recorded by someone who
    did not know of the refusal, and accepting it would give the refused event another state to be tried against next time."""
    if event["work"] not in seen:  # read again only after something was recorded; the store itself decides every write
        seen[event["work"]] = store_do(store, "status", event["work"])
    now = seen[event["work"]]
    task, history = (now["delta"]["tasks"][0], now["delta"]["events"]) if now["status"] == "usable" else (None, [])
    row = next((old for old in history if old["event_id"] == event["event_id"]), None)
    if row and row["evidence_ref"] == mark(event):
        return "duplicate", None
    if event["work"] in halted:
        return "skipped", "AFTER_REFUSAL"
    if row or first != digest(event):
        return "refused", "EVENT_CONFLICT"
    return drive(store, event, task, history) if task else ("refused", now["reason_codes"][0])


def replay(args, store):
    value = load(args.events)
    results, first, halted, seen, busy = [], {}, {}, {}, False
    for event in value["events"]:
        try:
            result, code = step(store, event, first.setdefault(event["event_id"], digest(event)), halted, seen)
        except Busy:
            busy = True
            break
        if result in ("applied", "pass_reused"):
            seen.pop(event["work"])
        elif result == "refused":
            now = seen[event["work"]]  # the last event is what a corrected event may have to follow
            last = now["delta"]["tasks"][0]["last_event"] if now["status"] == "usable" else UNKNOWN
            halted[event["work"]] = {"work": event["work"], "event_id": event["event_id"], "code": code, "last_event": last, "skipped_count": 0}
        elif result == "skipped":
            halted[event["work"]]["skipped_count"] += 1
        results.append({"event_id": event["event_id"], "type": event["type"], "result": result, "code": code})
    counts = collections.Counter(row["result"] for row in results)
    stops = list(halted.values())
    resends = sum(row["type"] in ("review_requested", "send_intended") and row["code"] in ("EFFECT_UNRESOLVED", "EFFECT_ALREADY_DONE")
                  for row in results)
    delta = {"source": value["source"], "events_count": len(value["events"]),
             **{f"{name}_count": counts[name] for name in ("applied", "duplicate", "pass_reused", "refused", "skipped")},
             "avoided": {"events_recorded_twice": counts["duplicate"], "sends_repeated": resends, "reviews_repeated": counts["pass_reused"]},
             "halted": stops, "results": results}
    good = counts["applied"] + counts["duplicate"] + counts["pass_reused"]
    return receipt("handoff.replay", digest(value), "blocked" if busy or not good else "usable", delta=delta,
                   reason_codes=[stop["code"] for stop in stops] + ["STORE_BUSY"] * busy + ["NO_EVENTS"] * (not value["events"]),
                   next_action="replay the same file again; the store was busy" if busy else
                   f"{stops[0]['work']} stopped at {stops[0]['event_id']} ({stops[0]['code']}), after its last recorded event "
                   f"{stops[0]['last_event']}: correct the file there, then replay it" if stops
                   else "run handoff bundle on the same file and store" if results else "add an event to the file")


# ---- bundle: what the store holds, in the fields the host's recorder reads

def seconds(start, end):
    start, end = (when(at) if at else None for at in (start, end))
    return UNKNOWN if None in (start, end) or end < start else (end - start).total_seconds()


def operation(name, events, returned):
    """One send, step by step. A step nobody recorded is "unknown", never "no"."""
    at = {event["type"]: event["observed_at"] for event in events}
    first = next((at[kind] for kind in ("review_requested", "send_intended") if kind in at), None)
    back = next((event for event in returned if event["revision"] == events[0]["revision"]), None) if "picked_up" in at else None
    return {"operation": name, "work": events[0]["work"], "recipient": events[0]["recipient"], "revision": events[0]["revision"],
            "sent": "transport_receipt" if "transport_receipt" in at else "settled_later" if "delivery_settled" in at else UNKNOWN,
            "held_or_expired": "expired" if "expired" in at else "held" if "held" in at else UNKNOWN,
            "pickup": "picked_up" if "picked_up" in at else UNKNOWN,
            "receipt_seconds": seconds(first, at.get("transport_receipt")), "pickup_seconds": seconds(first, at.get("picked_up")),
            "review_seconds": seconds(at.get("picked_up"), back and back["observed_at"])}


def bundle(args, store):
    value = load(args.events)
    tasks, history, listed = {}, {}, {}
    receipts, kept, other, conflicts = [], [], [], []
    for event in value["events"]:
        listed.setdefault((event["work"], event["event_id"]), []).append(event)
    for work in sorted({work for work, _ in listed}):
        seen = store_do(store, "status", work)
        if seen["status"] == "usable":
            tasks[work] = seen["delta"]["tasks"][0]
            history[work] = {row["event_id"]: row for row in seen["delta"]["events"]}
    for (work, name), versions in listed.items():
        row = history.get(work, {}).get(name)
        event = next((event for event in versions if row and row["evidence_ref"] == mark(event)), None)
        if not event:
            (conflicts if row else other).append(name)
            continue
        session = UNKNOWN if event["provider"] == UNKNOWN else opaque(event["provider"], "session", row["session_id"])
        if event["session_ref"] not in (UNKNOWN, session):
            conflicts.append(name)
            continue
        kept.append(event)
        body = {"schema_version": VERSION, "source": value["source"], **event, "session_ref": session,
                "prior_event": row["prior_event_id"] or UNKNOWN}
        receipts.append({**body, "receipt_digest": digest(body)})
    sends, returned = collections.defaultdict(list), collections.defaultdict(list)
    for event in kept:
        if event["type"] in SENDS and event["operation"] in {effect["operation_id"] for effect in tasks[event["work"]]["effects"]}:
            sends[event["work"], event["operation"]].append(event)
        elif event["type"] == "review_returned":
            returned[event["work"]].append(event)
    operations = [operation(name, events, returned[work]) for (work, name), events in sorted(sends.items())]
    works = [{"work": work, "revision": task["revision"] or UNKNOWN,
              "review": {"passed": "pass", "changes_needed": "fail"}.get(task["state"], UNKNOWN), "reviewed": task["reviewed"] or UNKNOWN,
              "resumed_count": sum(event["type"] == "resumed" and event["work"] == work for event in kept), "held": task["held"],
              "installed": UNKNOWN, "served_live": UNKNOWN,  # nothing here installs or reads a page, so it cannot say
              "store_events_not_listed": len(set(history[work]) - {event["event_id"] for event in kept})}
             for work, task in tasks.items()]
    times = [row["pickup_seconds"] for row in operations if row["pickup_seconds"] != UNKNOWN]
    delta = {"source": value["source"], "receipts_count": len(receipts), "receipts": receipts, "works": works, "operations": operations,
             "pickup_latency": {"measured_count": len(times), "median_seconds": statistics.median(times) if times else UNKNOWN,
                                "max_seconds": max(times) if times else UNKNOWN},
             "not_recorded": sorted(other), "conflicting": sorted(conflicts)}
    delta["bundle_digest"] = digest(delta)
    return receipt("handoff.bundle", digest([value, receipts, works]), "usable" if receipts else "blocked", delta=delta,
                   reason_codes=[code for code, there in (("EVENT_CONFLICT", conflicts), ("EVENT_NOT_RECORDED", other),
                                                          ("NO_EVENTS", not value["events"])) if there],
                   evidence_refs=[row["receipt_digest"] for row in receipts],
                   next_action="replay the events file into this store first" if not receipts else
                   "the host's own writer records these receipts once; nothing here is installed or live")


# ---- reduce: keep only what is on a list

def listed_word(value, words):
    """The word itself when it is a documented one. Anything else could be text, so it is not repeated."""
    return UNKNOWN if value is None else value if isinstance(value, str) and value in words else "unlisted"


def claude(payload):
    name = payload.get("hook_event_name")
    if not isinstance(name, str) or name not in HOOKS:
        raise InputError("PAYLOAD_UNSUPPORTED", "hook_event_name is missing or is not one this command reduces")
    field, words = HOOKS[name]
    tool = listed_word(payload.get("tool_name"), TOOLS)
    return {"source_event": name, "tool": tool, "detail": listed_word(payload.get(field), words) if field else UNKNOWN,
            "session_ref": opaque("claude", "session", payload.get("session_id")),
            "turn_ref": opaque("claude", "prompt", payload.get("prompt_id")),
            "agent_ref": opaque("claude", "agent", payload.get("agent_id")),
            "call_ref": opaque("claude", "call", payload.get("tool_use_id")),
            # the tool returned, but its answer may say "Not sent", and that answer is text this command does not keep
            "type": "send_unknown" if tool == "SendMessage" and name in ("PostToolUse", "PostToolUseFailure") else UNKNOWN}, None


def codex(payload):
    name, params = payload.get("method"), payload.get("params")
    if not isinstance(name, str) or name not in CODEX or not isinstance(params, dict):
        raise InputError("PAYLOAD_UNSUPPORTED", f"only these notifications are reduced: {', '.join(CODEX)}")
    thread, turn = (params.get(key) if isinstance(params.get(key), dict) else {} for key in ("thread", "turn"))
    at = turn.get({"turn/started": "startedAt", "turn/completed": "completedAt"}.get(name))
    try:
        at = datetime.datetime.fromtimestamp(at, datetime.timezone.utc).isoformat() if type(at) is int else None
    except (ValueError, OverflowError, OSError):
        at = None
    return {"source_event": name, "tool": UNKNOWN, "detail": listed_word(turn.get("status"), TURN),
            "session_ref": opaque("codex", "session", thread.get("id") if name == "thread/started" else params.get("threadId")),
            "turn_ref": opaque("codex", "turn", turn.get("id")), "agent_ref": UNKNOWN, "call_ref": UNKNOWN, "type": UNKNOWN}, at


def reduce_payload(args):
    try:
        raw = Path(args.payload).read_bytes() if args.payload else sys.stdin.buffer.read()
        payload = json.loads(raw.decode("utf-8-sig"))
    except (OSError, ValueError, RecursionError):  # the message must not carry any of the payload
        payload = None
    if not isinstance(payload, dict):
        raise InputError("PAYLOAD_UNREADABLE", "the payload is missing or is not a JSON object") from None
    try:
        at = continuity.moment(args.at) if args.at else None
    except (ValueError, OverflowError):
        raise InputError("USAGE", "--at needs a time with its offset") from None
    seen, own = {"claude": claude, "codex": codex}[args.provider](payload)
    observation = {**dict.fromkeys(EVENT, UNKNOWN), "schema_version": VERSION, "provider": args.provider,
                   "observed_at": at or own or UNKNOWN, **seen}
    # the digest is of what was kept: one of the payload would let a guessed prompt be confirmed
    return receipt("handoff.reduce", digest(observation), "usable", delta={"observation": observation},
                   next_action="fill in work, seats and revision from the task's own records before replay; do not guess them")


def run(args):
    if args.action == "reduce":
        return reduce_payload(args)
    store = args.store
    if not store:
        if not isinstance(args.settings.get("store"), str):
            raise InputError("NO_STORE", 'name a store with --store, or "store" in the settings')
        store = args.settings_dir / args.settings["store"]
    try:
        return {"replay": replay, "bundle": bundle}[args.action](args, store)
    except Busy:
        return receipt(f"handoff.{args.action}", digest([args.action]), "blocked", reason_codes=["STORE_BUSY"],
                       next_action="run the same command again; the store was busy")

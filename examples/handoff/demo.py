"""Replay the made-up handoffs in events.json, then bundle what the store accepted. Run: python demo.py

Everything runs through the same commands as the command line, on a throwaway store. Each claim is
checked against the receipts: the demo ends with 1 if any fails. No message is sent.
"""
import json
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "src"))
from fleet_ai import cli  # noqa: E402

OTHER = HERE.parent / "continuity"
EVENTS = HERE / "events.json"
MISTAKE = "h-03"  # a resend by guesswork, while the first send is in doubt


def setup(store, lanes=(1, 2)):
    """A team in two profiles, reviewer-1 on its second session, and one claimed task per lane."""
    def do(*words):
        value = cli.run(["continuity", *map(str, words), "--store", str(store)])
        if value["status"] != "usable":
            raise SystemExit(f"setup failed: {value['reason_codes']}")
    do("init", "--template", OTHER / "seats.json")
    for file in (OTHER / "roster-a.json", OTHER / "roster-b.json", HERE / "roster-a-newer.json"):
        do("roster", "load", file)
    for lane in lanes:
        me = ("--profile", "profile-a", "--generation", 1)
        do("task", "add", f"W-{lane}", "--module", f"made-up-module-{lane}", "--goal", "a made-up change",
           "--engineer", f"engineer-{lane}", "--event", f"add-{lane}", *me)
        do("claim", f"W-{lane}", "--seat", f"engineer-{lane}", "--event", f"claim-{lane}", *me)


def main():
    failed = []

    def check(claim, true):
        print(f"   [{'ok' if true else 'FAILED'}] {claim}")
        if not true:
            failed.append(claim)

    with tempfile.TemporaryDirectory() as folder:
        store = str(Path(folder) / "store.db")
        setup(store)
        whole = json.loads(EVENTS.read_text("utf-8"))
        event = {row["event_id"]: row for row in whole["events"]}

        def replay(events):
            path = Path(folder) / "events.json"
            path.write_text(json.dumps({**whole, "events": events}), "utf-8")
            return cli.run(["handoff", "replay", str(path), "--store", store])

        def refused(name, code, base, **changes):
            check(f"{name}: {code}", replay([{**event[base], **changes}])["reason_codes"] == [code])

        def show(said):
            for row in said["delta"]["results"]:
                print(f"   {row['event_id']}  {row['type']:<18} {row['result']:<12} {row['code'] or ''}")

        print("== Replay a file with one mistake in it")
        said = replay(whole["events"])
        show(said)
        print(f"   next: {said['next_action']}")
        check("W-1 stopped at the mistake and W-2 went on", said["delta"]["halted"] == [
            {"work": "W-1", "event_id": MISTAKE, "code": "EFFECT_UNRESOLVED", "last_event": "h-02", "skipped_count": 14}])
        again = replay(whole["events"])["delta"]
        check("the same file again accepts nothing more", (again["applied_count"], again["halted"]) == (0, said["delta"]["halted"]))

        print("== Single events that do not fit")
        refused("another reviewer picks it up", "WRONG_RECIPIENT", "h-10", event_id="x-1", recipient="reviewer-2", seat="reviewer-2")
        refused("the reviewer's replaced session picks it up", "BINDING_STALE", "h-10", event_id="x-2", generation=1, operation="send-1")
        refused("a PASS for a revision nobody submitted", "STALE_DIGEST", "h-12", event_id="x-3", revision="0" * 64, prior_event="h-02")
        refused("a used event id with other content", "EVENT_CONFLICT", "h-01", reason="changed")

        print("== Replay the corrected file")
        corrected = [row for row in whole["events"] if row["event_id"] != MISTAKE]
        said = replay(corrected)
        show(said)
        check("nothing was refused or skipped", (said["delta"]["refused_count"], said["delta"]["skipped_count"]) == (0, 0))
        check("the revision that had its PASS was not sent for review again", said["delta"]["pass_reused_count"] == 1)
        refused("the old profile asks for a review", "FENCED", "h-17", event_id="x-4", profile="profile-a", prior_event="h-18")

        made = cli.run(["handoff", "bundle", str(EVENTS), "--store", store])["delta"]
        print("== Bundle")
        for row in made["operations"]:
            print(f"   {row['operation']}  sent {row['sent']}, held or expired {row['held_or_expired']}, pickup {row['pickup']}, "
                  f"{row['pickup_seconds']} s to pickup")
        sends = {row["operation"]: (row["sent"], row["held_or_expired"], row["pickup"]) for row in made["operations"]}
        check("expired, picked up, receipt only, and held then settled stay four different things", sends == {
            "send-1": ("unknown", "expired", "unknown"), "send-2": ("transport_receipt", "unknown", "picked_up"),
            "send-5": ("transport_receipt", "unknown", "unknown"), "send-6": ("transport_receipt", "held", "picked_up")})
        works = {row["work"]: row for row in made["works"]}
        check("the PASS of the first revision is not given to the second", (works["W-1"]["review"], works["W-1"]["reviewed"]) == ("unknown", "unknown"))
        check("installed and live are unknown, not guessed", {(w["installed"], w["served_live"]) for w in works.values()} == {("unknown", "unknown")})
        repeat = cli.run(["handoff", "bundle", str(EVENTS), "--store", store])["delta"]
        check("only the mistake and the reused PASS have no receipt", made["not_recorded"] == ["h-03", "h-16"])
        check("the same file and store give the same bundle", repeat == made)
    print(f"\n{'FAILED: ' + '; '.join(failed) if failed else 'Every claim above was checked and held.'} All data is made up; nothing was sent.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

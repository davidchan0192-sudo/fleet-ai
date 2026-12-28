"""One task moves from made-up profile A to made-up profile B after its review. Run: python demo.py

Everything runs through the real command line on a throwaway store. Each fact printed is read back
from that store or from a receipt, and each claim is checked: the demo ends with 1 if any fails.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
SRC = HERE.parents[1] / "src"
sys.path.insert(0, str(SRC))
from fleet_ai import contract  # noqa: E402

ENV = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(SRC)}
FAILED, EVENTS = [], iter(range(1, 1000))
A, B = "profile-a", "profile-b"


def call(*words):
    done = subprocess.run([sys.executable, *map(str, words), "--json"], env=ENV, capture_output=True, text=True)
    return json.loads(done.stdout)


def do(action, *where, **values):
    options = [part for name, value in values.items() for part in ("--" + name, value)]
    return call("-m", "fleet_ai", "continuity", *action.split(), *where, "--store", STORE, *options)


def act(action, work, profile, **values):
    return do(action, work, profile=profile, generation=1, event=f"demo-{next(EVENTS)}", **values)


def task(work="W-1"):
    return do("status", work)["delta"]["tasks"][0]


def title(text):
    print(f"\n== {text}")


def show(name, value):
    print(f"   {name:<22} {value}")


def check(claim, true):
    print(f"   [{'ok' if true else 'FAILED'}] {claim}")
    if not true:
        FAILED.append(claim)


def refused(name, value, code):
    show(name, f"{value['status']}: {', '.join(value['reason_codes'])}")
    show("next", value["next_action"])
    check(f"refused as {code}", value["status"] == "blocked" and value["reason_codes"] == [code])


def delivery(name):
    out = FOLDER / name
    held = do("export-delivery", out=out)["delta"]["held"]
    return call("-m", "fleet_ai", "delivery", "status", "--store", out)["delta"]["items"], held


def reviewed(work, lane, digest):
    act("task add", work, A, module=f"made-up-module-{lane}", goal="a made-up change", engineer=f"engineer-{lane}")
    act("claim", work, A, seat=f"engineer-{lane}")
    act("submit", work, A, digest=digest)
    return act("verdict", work, A, seat=f"reviewer-{lane}", digest=digest, result="pass", evidence="made-up:verdict")


def main():
    digest = contract.digest(b"the made-up change, exactly as reviewed")
    do("init", template=HERE / "seats.json")
    for letter in "abc":
        do("roster load", HERE / f"roster-{letter}.json")

    title("Three profiles, one team")
    seats = {p: [(s["seat_id"], s["pair"]) for s in do("roster check", profile=p)["delta"]["seats"]] for p in (A, B, "profile-c")}
    for profile, found in seats.items():
        show(profile, f"{len(found)} seats bound")
    check("all three map to the same 14 seats and pairs", len(seats[A]) == 14 and seats[A] == seats[B] == seats["profile-c"])

    title("Before: what the existing delivery view alone would hand over")
    reviewed("W-1", 1, digest)
    row = delivery("before.json")[0][0]
    show("it knows", f"{row['id']} is {row['state']}, revision {row['revision'][:12]}")
    now = task()
    lost = [name for name in ("claim", "fence", "checkpoint_event", "effects", "blocked_reason") if name in now and name not in row]
    show("it has no field for", ", ".join(lost))
    check("the profile claim, fence, checkpoint and unsettled effects would be lost", len(lost) == 5)

    title("Checkpoint in profile A, after the PASS")
    act("checkpoint", "W-1", A, artifact=now["revision"], reviewed=now["reviewed"], prior=now["last_event"],
        next="engineer-1: release this exact revision to made-up-module-1")
    before = task()
    for name in ("work_id", "state", "reviewed", "claim", "fence", "next_action"):
        show(name, before[name])
    check("the checkpoint is on the reviewed digest", bool(before["checkpoint_event"]) and before["reviewed"] == digest)

    title("Resume in profile B")
    act("resume", "W-1", B, authority="made-up:owner chose profile B")
    after = task()
    for name in ("work_id", "state", "reviewed", "claim", "fence", "next_action"):
        show(name, after[name])
    events = do("status", "W-1")["delta"]["events"]
    show("events", " > ".join(f"{e['action']} ({e['profile_id'][-1].upper()})" for e in events))
    check("same work, digest and next action", all(before[k] == after[k] for k in ("work_id", "revision", "reviewed", "next_action")))
    check("one verdict, not two", [e["action"] for e in events].count("passed") == 1)
    check("the claim is profile B's, and only the fence moved it", after["claim"]["profile"] == B and after["fence"] == before["fence"] + 1)
    check("earlier events still say profile A", {e["profile_id"] for e in events[:-1]} == {A})

    title("Profile A tries to carry on")
    refused("profile A submits", act("submit", "W-1", A, digest="0" * 64), "FENCED")
    title("Profile C tries to resume the same checkpoint")
    refused("profile C resumes", act("resume", "W-1", "profile-c", authority="made-up:nobody asked"), "ALREADY_RESUMED")
    check("neither attempt changed the task", task() == after)

    title("Profile B's release loses its answer")
    act("effect intend", "W-1", B, operation="release-1", kind="release", target="made-up-module-1", digest=digest)
    act("effect record", "W-1", B, operation="release-1", outcome="unknown")
    held = task()
    show("release-1", held["effects"][0]["state"])
    show("held", ", ".join(held["held"]))
    refused("release again", act("effect intend", "W-1", B, operation="release-2", kind="release", target="made-up-module-1",
                                 digest=digest), "EFFECT_UNRESOLVED")
    act("checkpoint", "W-1", B, artifact=digest, reviewed=digest, prior=held["last_event"], next="engineer-1: settle release-1")
    refused("hand over again", act("resume", "W-1", "profile-c", authority="made-up:owner chose profile C"), "EFFECT_UNRESOLVED")

    title("Another lane, meanwhile")
    reviewed("W-2", 2, contract.digest(b"another made-up change"))
    show("W-2", f"{task('W-2')['state']}, held by {task('W-2')['held'] or 'nothing'}")
    check("W-2 was claimed, submitted and passed while W-1 was held", task("W-2")["state"] == "passed" and task()["held"] != [])

    title("Someone looks, finds the release did happen, and says so with evidence")
    items, held = delivery("held.json")
    check("until then it is not exported as released", {i["id"]: i["state"] for i in items}["W-1"] == "passed" and "W-1" in held)
    act("effect reconcile", "W-1", B, operation="release-1", outcome="done", evidence="made-up:release log",
        next="engineer-1: read back made-up-module-1")
    show("release-1", task()["effects"][0]["state"])
    check("nothing holds W-1 now", task()["held"] == [])

    title("Final `delivery status`, from the real fleet_ai command")
    items, held = delivery("after.json")
    for row in items:
        show(row["id"], f"{row['state']}, live {row['live']}, next {row['next_who']}: {row['next_step']}")
    states = {row["id"]: (row["state"], row["live"]) for row in items}
    check("W-1 is released but not called live, W-2 has passed", states == {"W-1": ("released", 0), "W-2": ("passed", 0)})

    print(f"\n{'FAILED: ' + '; '.join(FAILED) if FAILED else 'Every claim above was checked and held.'} "
          "All names and data are made up; nothing was sent or released.")
    return 1 if FAILED else 0


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        FOLDER = Path(folder)
        STORE = FOLDER / "store.db"
        sys.exit(main())

"""Native payloads become metadata only: no text, path or native id can come out, whatever goes in."""
import contextlib
import io
import json
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from fleet_ai import cli
from fleet_ai.commands import handoff

SECRET = "CANARY /srv/someone/secret.jsonl"
# every input field named in the hooks reference for the events reduced here, and a few that do not exist
TEXT = ("transcript_path", "cwd", "scratchpad_dir", "permission_mode", "model", "agent_type", "agent_transcript_path", "prompt",
        "last_assistant_message", "message", "title", "session_title", "error_details", "task_id", "task_subject", "task_description",
        "teammate_name", "team_name", "duration_ms", "via", "background_tasks", "session_crons", "attachments", "effort",
        "context_window", "tool_input", "tool_response", "mcp_server", "not_a_real_field", "source", "reason", "error",
        "notification_type", "tool_name", "session_id", "prompt_id", "agent_id", "tool_use_id")
KEYS = {*handoff.EVENT, "schema_version", "source_event", "tool", "detail", "turn_ref", "agent_ref", "call_ref"}
WORDS = {"unknown", "unlisted", "1", "claude", "codex", "send_unknown", *handoff.TOOLS, *handoff.HOOKS, *handoff.CODEX, *handoff.TURN,
         *(word for _, words in handoff.HOOKS.values() for word in words)}
TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?\+00:00")


class Reduce(unittest.TestCase):
    def setUp(self):  # the shell reads every command file again on each call; read the list once per test
        change = mock.patch.object(cli, "commands", return_value=cli.commands())
        change.start()
        self.addCleanup(change.stop)

    def call(self, payload, provider="claude", *more):
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw))), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["handoff", "reduce", "--provider", provider, *more, "--json"])
        self.assertEqual(err.getvalue(), "")
        return code, out.getvalue()

    def seen(self, *args):
        code, text = self.call(*args)
        self.assertEqual(code, 0, text)
        return json.loads(text)["delta"]["observation"]

    def closed(self, observation):
        """Every key is known, and every value is a listed word, a digest or a time. So nothing else can be in it."""
        self.assertEqual(set(observation), KEYS)
        for name, value in observation.items():
            self.assertTrue(value in WORDS or handoff.SHA.fullmatch(value) or TIME.fullmatch(value), (name, value))

    def test_no_text_comes_out_of_any_field_of_any_hook(self):
        for shape in (SECRET, [SECRET], {"text": SECRET, SECRET: 1}, {"deep": [{"deeper": SECRET}]}):
            for hook in handoff.HOOKS:
                with self.subTest(hook=hook, shape=type(shape).__name__):
                    code, text = self.call({**dict.fromkeys(TEXT, shape), "hook_event_name": hook})
                    self.assertEqual(code, 0)
                    self.assertNotIn("CANARY", text)
                    self.assertNotIn("someone", text)
                    self.closed(json.loads(text)["delta"]["observation"])

    def test_text_does_not_change_the_receipt(self):
        """Not even as a digest that would let a guessed prompt be confirmed."""
        base = {"hook_event_name": "UserPromptSubmit", "session_id": "made-up", "prompt_id": "made-up"}
        kept = {"session_id", "prompt_id", "agent_id", "tool_use_id", "tool_name"}
        for name in set(TEXT) - kept:
            self.assertEqual(self.call(base), self.call({**base, name: SECRET}), name)

    def test_errors_do_not_repeat_the_payload(self):
        for payload in (b'{"prompt": "' + SECRET.encode(), {"hook_event_name": SECRET}, {"hook_event_name": [SECRET]}, {SECRET: SECRET},
                        [SECRET], SECRET, b"\xff" + SECRET.encode(), b"[" * 100000, b"", {"method": SECRET, "params": SECRET}):
            for provider in ("claude", "codex"):
                code, text = self.call(payload, provider)
                self.assertEqual(code, 1)
                self.assertNotIn("CANARY", text)
                self.assertIn(json.loads(text)["reason_codes"][0], ("PAYLOAD_UNREADABLE", "PAYLOAD_UNSUPPORTED"))

    def test_ids_become_stable_references(self):
        one = self.seen({"hook_event_name": "Stop", "session_id": "made-up-1", "prompt_id": "made-up-1"})
        two = self.seen({"hook_event_name": "SessionEnd", "session_id": "made-up-1", "reason": "logout"})
        self.assertEqual(one["session_ref"], two["session_ref"])
        self.assertEqual(one["session_ref"], handoff.opaque("claude", "session", "made-up-1"))
        self.assertNotEqual(one["session_ref"], one["turn_ref"])  # the same text as another kind of id does not match
        self.assertEqual((two["detail"], two["agent_ref"]), ("logout", "unknown"))

    def test_only_a_finished_send_tool_says_anything_about_a_handoff(self):
        for hook in handoff.HOOKS:
            for tool in ("SendMessage", "Bash", "mcp__made_up__SendMessage"):
                got = self.seen({"hook_event_name": hook, "tool_name": tool, "tool_response": "Not sent"})
                sure = tool == "SendMessage" and hook in ("PostToolUse", "PostToolUseFailure")
                self.assertEqual(got["type"], "send_unknown" if sure else "unknown")
        self.assertEqual({got[name] for name in ("work", "recipient", "revision", "matter", "observed_at", "outcome")}, {"unknown"})

    def test_time_is_the_callers_or_unknown(self):
        hook = {"hook_event_name": "Stop", "timestamp": "2030-01-01T00:00:00Z"}
        self.assertEqual(self.seen(hook)["observed_at"], "unknown")
        self.assertEqual(self.seen(hook, "claude", "--at", "2030-01-01T08:00:00+08:00")["observed_at"], "2030-01-01T00:00:00.000000+00:00")
        self.assertEqual(self.call(hook, "claude", "--at", "yesterday")[0], 1)

    def test_codex_notifications(self):
        turn = {"id": "made-up-turn", "status": "completed", "startedAt": 1893456000, "completedAt": 1893456060, "error": {"message": SECRET},
                "items": [{"type": "agentMessage", "text": SECRET}], "clientTurnId": SECRET, "rootTurnId": SECRET}
        done = self.seen({"method": "turn/completed", "params": {"threadId": "made-up-thread", "turn": turn}}, "codex")
        self.closed(done)
        self.assertEqual((done["detail"], done["observed_at"], done["type"]), ("completed", "2030-01-01T00:01:00+00:00", "unknown"))
        started = self.seen({"method": "thread/started", "params": {"thread": {"id": "made-up-thread", "preview": SECRET, "cwd": SECRET}}}, "codex")
        self.closed(started)
        self.assertEqual(started["session_ref"], done["session_ref"])
        for at in (SECRET, 10 ** 30, True, None):
            got = self.seen({"method": "turn/started", "params": {"threadId": 5, "turn": {**turn, "status": SECRET, "startedAt": at}}}, "codex")
            self.closed(got)
            self.assertEqual((got["observed_at"], got["detail"], got["session_ref"]), ("unknown", "unlisted", "unknown"))
        self.assertEqual(self.call({"method": "item/completed", "params": {}}, "codex")[0], 1)


if __name__ == "__main__":
    unittest.main()

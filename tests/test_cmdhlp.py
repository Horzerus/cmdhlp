import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import cmdhlp  # noqa: E402


class FakeIn(io.StringIO):
    def __init__(self, text="", tty=False):
        super().__init__(text)
        self._tty = tty

    def isatty(self):
        return self._tty


class FakeOut(io.StringIO):
    def __init__(self, tty=False):
        super().__init__()
        self._tty = tty

    def isatty(self):
        return self._tty


class FakeKeychain:
    def __init__(self, key=None, available=True):
        self.key = key
        self.available = available

    def get(self):
        return self.key if self.available else None

    def set(self, key):
        self.key = key

    def delete(self):
        had, self.key = self.key is not None, None
        return had


class FakeResponse:
    def __init__(self, data):
        self.data = json.dumps(data).encode()

    def read(self):
        return self.data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeUrlopen:
    """Replies in order: dict -> JSON response, exception -> raise."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append((req, timeout))
        r = self.responses.pop(0)
        if isinstance(r, BaseException):
            raise r
        return FakeResponse(r)


def http_error(code, message=None):
    body = json.dumps({"type": "error", "error": {"message": message}}).encode() if message else b"oops"
    return urllib.error.HTTPError("https://api.anthropic.com/x", code, "Err", {}, io.BytesIO(body))


GOOD_KEY = "sk-ant-api03-" + "A" * 40 + "wxyz"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = {
            "SHELL": "/bin/zsh",
            "XDG_CONFIG_HOME": os.path.join(self.tmp.name, "config"),
            "XDG_CACHE_HOME": os.path.join(self.tmp.name, "cache"),
        }
        self.keychain = FakeKeychain()
        self.urlopen = FakeUrlopen()
        self.typed_key = GOOD_KEY

    def fake_getpass(self, prompt, stream=None):
        return self.typed_key

    def run_main(self, argv, stdin_text="", tty=False, err_tty=None):
        out, err = FakeOut(), FakeOut(tty if err_tty is None else err_tty)
        code = cmdhlp.main(argv, stdin=FakeIn(stdin_text, tty), stdout=out, stderr=err, env=self.env,
                           keychain=self.keychain, urlopen=self.urlopen, getpass=self.fake_getpass)
        return code, out.getvalue(), err.getvalue()

    def write_config(self, data):
        d = os.path.join(self.env["XDG_CONFIG_HOME"], "cmdhlp")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "config.json"), "w") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))


class TestInput(Base):
    def test_args_joined(self):
        """REQ-INPUT-1"""
        q = cmdhlp.read_query(["find", "files", "*.png"], FakeIn(), io.StringIO())
        self.assertEqual(q, "find files *.png")

    def test_stdin_pipe(self):
        """REQ-INPUT-2"""
        q = cmdhlp.read_query([], FakeIn("  list ports\nopen\n", tty=False), io.StringIO())
        self.assertEqual(q, "list ports\nopen")

    def test_tty_prompt(self):
        """REQ-INPUT-3"""
        err = io.StringIO()
        q = cmdhlp.read_query([], FakeIn("disk usage\nignored\n", tty=True), err)
        self.assertEqual(q, "disk usage")
        self.assertEqual(err.getvalue(), "cmdhlp> ")

    def test_empty_query(self):
        """REQ-INPUT-4"""
        code, out, err = self.run_main([], stdin_text="   \n")
        self.assertEqual(code, 2)
        self.assertIn("empty query", err)
        self.assertEqual(out, "")

    def test_dash_words_are_query(self):
        """REQ-INPUT-5"""
        code, out, _ = self.run_main(["--show-prompt", "ls", "-la", "-m", "x"])
        self.assertEqual(code, 0)
        body = json.loads(out)
        self.assertEqual(body["messages"][-1]["content"], "ls -la -m x")
        self.assertEqual(body["model"], cmdhlp.DEFAULT_MODEL)


class TestContext(Base):
    def test_fields(self):
        """REQ-CTX-1"""
        ctx = cmdhlp.system_context({"SHELL": "/opt/homebrew/bin/fish"})
        self.assertEqual(set(ctx), {"os", "arch", "shell"})
        self.assertEqual(ctx["shell"], "fish")

    def test_shell_unknown(self):
        """REQ-CTX-1"""
        self.assertEqual(cmdhlp.system_context({})["shell"], "unknown")

    def test_no_private_data(self):
        """REQ-CTX-2, REQ-PRIV-2"""
        env = dict(self.env, USER="secretuser", HOME="/Users/secretuser", PWD="/secret/dir")
        self.env = env
        _, text, _ = self.run_main(["--show-prompt", "hello"])
        for s in ("secretuser", "/secret/dir", os.getcwd(), self.tmp.name):
            self.assertNotIn(s, text)

    def test_no_subprocess(self):
        """REQ-CTX-3"""
        with mock.patch("subprocess.run") as run, mock.patch("subprocess.Popen") as popen:
            cmdhlp.system_context(self.env)
        run.assert_not_called()
        popen.assert_not_called()


class TestPrompt(Base):
    def test_rules_and_context(self):
        """REQ-PROMPT-1, REQ-PROMPT-2"""
        ctx = {"os": "macOS 26.0", "arch": "arm64", "shell": "zsh"}
        sp = cmdhlp.build_system_prompt(ctx)
        for s in ("macOS 26.0", "arm64", "zsh", "no Markdown", "up to 3 variants", "# ", "same language"):
            self.assertIn(s, sp)

    def test_show_prompt_offline(self):
        """REQ-PROMPT-3"""
        with mock.patch("urllib.request.urlopen") as urlopen, mock.patch("subprocess.run") as run:
            code, out, _ = self.run_main(["--show-prompt", "find", "png"])
        self.assertEqual(code, 0)
        urlopen.assert_not_called()
        run.assert_not_called()
        body = json.loads(out)
        self.assertEqual(body["messages"], [{"role": "user", "content": "find png"}])
        self.assertIn("zsh", body["system"])
        self.assertEqual(set(body), {"model", "max_tokens", "system", "messages", "output_config"})

    def test_show_prompt_without_key_lookup(self):
        """REQ-PROMPT-3, REQ-KEY-5"""
        self.keychain = mock.Mock(available=True)
        self.env["ANTHROPIC_API_KEY"] = GOOD_KEY
        code, out, err = self.run_main(["--show-prompt", "x"])
        self.assertEqual(code, 0)
        self.keychain.get.assert_not_called()
        self.assertNotIn(GOOD_KEY, out + err)


class TestModel(Base):
    def resolve(self, cli=None):
        return cmdhlp.resolve_model(cli, self.env)

    def test_priority(self):
        """REQ-MODEL-1"""
        self.assertEqual(self.resolve(), cmdhlp.DEFAULT_MODEL)
        self.write_config({"model": "from-config"})
        self.assertEqual(self.resolve(), "from-config")
        self.env["CMDHLP_MODEL"] = "from-env"
        self.assertEqual(self.resolve(), "from-env")
        self.assertEqual(self.resolve("from-cli"), "from-cli")

    def test_broken_config(self):
        """REQ-MODEL-2"""
        self.write_config("{not json")
        self.assertEqual(self.resolve(), cmdhlp.DEFAULT_MODEL)

    def test_xdg_dirs(self):
        """REQ-MODEL-3"""
        self.assertTrue(cmdhlp.config_dir(self.env).startswith(self.env["XDG_CONFIG_HOME"]))
        self.assertTrue(cmdhlp.cache_dir(self.env).startswith(self.env["XDG_CACHE_HOME"]))


class FakeSecurity:
    """Fakes /usr/bin/security: stores one password."""

    def __init__(self, read_error=False):
        self.calls = []
        self.stored = None
        self.read_error = read_error

    def __call__(self, argv, input=None, capture_output=None, text=None):
        self.calls.append((argv, input))
        cmd = argv[1]
        if cmd == "-i":
            parts = input.split()
            self.stored = parts[parts.index("-w") + 1]
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd == "find-generic-password":
            if self.read_error:
                return SimpleNamespace(returncode=51, stdout="", stderr="")
            if self.stored is None:
                return SimpleNamespace(returncode=44, stdout="", stderr="")
            return SimpleNamespace(returncode=0, stdout=self.stored + "\n", stderr="")
        if cmd == "delete-generic-password":
            had, self.stored = self.stored is not None, None
            return SimpleNamespace(returncode=0 if had else 44, stdout="", stderr="")
        raise AssertionError(argv)


class TestKeychain(Base):
    def test_lookup_order(self):
        """REQ-KEY-1"""
        self.assertEqual(cmdhlp.get_key(FakeKeychain(), self.env), (None, None))
        self.assertEqual(cmdhlp.get_key(FakeKeychain("kc"), self.env), ("kc", "keychain"))
        self.env["ANTHROPIC_API_KEY"] = ""
        self.assertEqual(cmdhlp.get_key(FakeKeychain("kc"), self.env), ("kc", "keychain"))
        self.env["ANTHROPIC_API_KEY"] = "envkey"
        self.assertEqual(cmdhlp.get_key(FakeKeychain("kc"), self.env), ("envkey", "env"))

    def test_read_via_security(self):
        """REQ-KEY-2"""
        sec = FakeSecurity()
        kc = cmdhlp.Keychain(run=sec, available=True)
        self.assertIsNone(kc.get())
        self.assertEqual(sec.calls[0][0], ["/usr/bin/security", "find-generic-password",
                                           "-s", "cmdhlp", "-a", "anthropic-api-key", "-w"])
        sec.stored = GOOD_KEY
        self.assertEqual(kc.get(), GOOD_KEY)

    def test_read_error(self):
        """REQ-KEY-2"""
        kc = cmdhlp.Keychain(run=FakeSecurity(read_error=True), available=True)
        with self.assertRaises(cmdhlp.CmdhlpError):
            kc.get()

    def test_write_key_not_in_argv(self):
        """REQ-KEY-3"""
        sec = FakeSecurity()
        kc = cmdhlp.Keychain(run=sec, available=True)
        kc.set(GOOD_KEY)
        self.assertEqual(sec.stored, GOOD_KEY)
        argv, stdin = sec.calls[0]
        self.assertEqual(argv, ["/usr/bin/security", "-i"])
        self.assertIn("add-generic-password -U", stdin)
        for argv, _ in sec.calls:
            self.assertFalse(any(GOOD_KEY in a for a in argv))

    def test_write_verified(self):
        """REQ-KEY-3"""
        sec = FakeSecurity(read_error=True)
        with self.assertRaises(cmdhlp.CmdhlpError):
            cmdhlp.Keychain(run=sec, available=True).set(GOOD_KEY)

    def test_key_format(self):
        """REQ-KEY-4"""
        kc = cmdhlp.Keychain(run=FakeSecurity(), available=True)
        for bad in ("short", GOOD_KEY + " -U", GOOD_KEY + '"', GOOD_KEY + "\nquit"):
            with self.assertRaises(cmdhlp.CmdhlpError):
                kc.set(bad)

    def test_delete(self):
        """REQ-SETUP-6"""
        sec = FakeSecurity()
        kc = cmdhlp.Keychain(run=sec, available=True)
        self.assertFalse(kc.delete())
        sec.stored = GOOD_KEY
        self.assertTrue(kc.delete())

    def test_not_macos(self):
        """REQ-KEY-6"""
        sec = FakeSecurity()
        kc = cmdhlp.Keychain(run=sec, available=False)
        self.assertIsNone(kc.get())
        self.assertEqual(sec.calls, [])


class TestSetup(Base):
    def test_setup_saves_key_and_model(self):
        """REQ-SETUP-1, REQ-SETUP-2, REQ-SETUP-3, REQ-SETUP-8, REQ-KEY-5"""
        self.urlopen = FakeUrlopen({"data": []})
        self.write_config({"other": 1})
        code, out, err = self.run_main(["--setup"], stdin_text="claude-sonnet-5-5\n", tty=True)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.keychain.key, GOOD_KEY)
        self.assertEqual(cmdhlp.load_config(self.env), {"other": 1, "model": "claude-sonnet-5-5"})
        self.assertEqual(out, "")
        self.assertNotIn(GOOD_KEY, err)
        req, _ = self.urlopen.requests[0]
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.full_url, "https://api.anthropic.com/v1/models?limit=100")

    def test_setup_keeps_model_on_enter(self):
        """REQ-SETUP-3"""
        self.urlopen = FakeUrlopen({"data": []})
        code, _, err = self.run_main(["--setup"], stdin_text="\n", tty=True)
        self.assertEqual(code, 0)
        self.assertIn(f"Model [{cmdhlp.DEFAULT_MODEL}] (number or ID, Enter to keep): ", err)
        self.assertEqual(cmdhlp.load_config(self.env), {})

    def test_setup_rejected_key_not_saved(self):
        """REQ-SETUP-2, REQ-API-2"""
        self.urlopen = FakeUrlopen(http_error(401, "invalid x-api-key"))
        code, _, err = self.run_main(["--setup"], tty=True)
        self.assertEqual(code, 1)
        self.assertIsNone(self.keychain.key)
        self.assertIn("invalid x-api-key", err)
        self.assertIn("cmdhlp --setup", err)

    def test_setup_bad_format(self):
        """REQ-KEY-4"""
        self.typed_key = "nope"
        code, _, _ = self.run_main(["--setup"], tty=True)
        self.assertEqual(code, 2)
        self.assertEqual(self.urlopen.requests, [])

    def test_setup_needs_tty(self):
        """REQ-SETUP-1"""
        code, _, err = self.run_main(["--setup"], tty=False)
        self.assertEqual(code, 2)
        self.assertIn("interactive terminal", err)

    def test_setup_not_macos(self):
        """REQ-SETUP-1, REQ-KEY-6"""
        self.keychain = FakeKeychain(available=False)
        code, _, err = self.run_main(["--setup"], tty=True)
        self.assertEqual(code, 2)
        self.assertIn("ANTHROPIC_API_KEY", err)

    def test_setup_env_warning(self):
        """REQ-SETUP-4"""
        self.urlopen = FakeUrlopen({"data": []})
        self.env["ANTHROPIC_API_KEY"] = "x" * 30
        _, _, err = self.run_main(["--setup"], stdin_text="\n", tty=True)
        self.assertIn("takes precedence", err)

    def test_no_key_non_tty(self):
        """REQ-SETUP-5"""
        code, out, err = self.run_main(["find", "png"])
        self.assertEqual(code, 2)
        self.assertIn("cmdhlp --setup", err)
        self.assertEqual(self.urlopen.requests, [])

    def test_no_key_tty_decline(self):
        """REQ-SETUP-5"""
        code, _, err = self.run_main(["find", "png"], stdin_text="n\n", tty=True)
        self.assertEqual(code, 2)
        self.assertIn("Set it up now? [Y/n]", err)
        self.assertIsNone(self.keychain.key)

    def test_no_key_tty_accept_runs_setup(self):
        """REQ-SETUP-5"""
        self.urlopen = FakeUrlopen({"data": []}, {"stop_reason": "end_turn", "content": [{"type": "text", "text": "ls"}]})
        self.run_main(["find", "png"], stdin_text="\n\n", tty=True)
        self.assertEqual(self.keychain.key, GOOD_KEY)

    def test_forget_key(self):
        """REQ-SETUP-6"""
        self.keychain.key = GOOD_KEY
        code, out, _ = self.run_main(["--forget-key"])
        self.assertEqual((code, self.keychain.key), (0, None))
        self.assertIn("Key deleted", out)
        code, out, _ = self.run_main(["--forget-key"])
        self.assertEqual(code, 0)
        self.assertIn("no key", out)

    def test_status(self):
        """REQ-SETUP-7, REQ-KEY-5"""
        code, out, _ = self.run_main(["--status"])
        self.assertEqual(code, 0)
        self.assertIn("not set", out)
        self.assertIn(cmdhlp.DEFAULT_MODEL, out)
        self.keychain.key = GOOD_KEY
        _, out, _ = self.run_main(["--status"])
        self.assertIn("keychain (sk-ant-…wxyz)", out)
        self.assertNotIn(GOOD_KEY, out)
        self.env["ANTHROPIC_API_KEY"] = GOOD_KEY
        _, out, _ = self.run_main(["--status"])
        self.assertIn("env (", out)


class TestApi(Base):
    def test_headers_and_timeout(self):
        """REQ-API-1"""
        self.urlopen = FakeUrlopen({"ok": True})
        self.assertEqual(cmdhlp.api_request("POST", "/v1/messages", GOOD_KEY, {"a": 1}, urlopen=self.urlopen),
                         {"ok": True})
        req, timeout = self.urlopen.requests[0]
        self.assertEqual(req.full_url, "https://api.anthropic.com/v1/messages")
        self.assertEqual(req.get_header("X-api-key"), GOOD_KEY)
        self.assertEqual(req.get_header("Anthropic-version"), "2026-10-21")
        self.assertEqual(req.get_header("Content-type"), "application/json")
        self.assertEqual(json.loads(req.data), {"a": 1})
        self.assertEqual(timeout, 60)

    def test_errors(self):
        """REQ-API-2, REQ-KEY-5"""
        cases = [
            (http_error(429, "rate limited"), "API error 429: rate limited"),
            (http_error(500), "API error 500: Err"),
            (http_error(403, "forbidden"), "cmdhlp --setup"),
            (urllib.error.URLError("no route"), "cannot reach the API: no route"),
            (TimeoutError(), "did not respond"),
        ]
        for exc, text in cases:
            with self.assertRaises(cmdhlp.CmdhlpError) as cm:
                cmdhlp.api_request("GET", "/v1/models", GOOD_KEY, urlopen=FakeUrlopen(exc))
            self.assertIn(text, str(cm.exception))
            self.assertNotIn(GOOD_KEY, str(cm.exception))
            self.assertEqual(cm.exception.code, 1)


def reply(text, stop_reason="end_turn"):
    return {"type": "message", "role": "assistant", "stop_reason": stop_reason,
            "content": [{"type": "text", "text": text}]}


class TestAsk(Base):
    def setUp(self):
        super().setUp()
        self.keychain.key = GOOD_KEY

    def test_request_body(self):
        """REQ-API-3, REQ-PRIV-2"""
        self.urlopen = FakeUrlopen(reply('find . -name "*.png"'))
        code, out, _ = self.run_main(["find", "files", "*.png"])
        self.assertEqual(code, 0)
        req, _ = self.urlopen.requests[0]
        self.assertEqual((req.get_method(), req.full_url), ("POST", "https://api.anthropic.com/v1/messages"))
        body = json.loads(req.data)
        self.assertEqual(set(body), {"model", "max_tokens", "system", "messages", "output_config"})
        self.assertEqual(body["output_config"], {"effort": "low"})
        self.assertEqual(body["max_tokens"], 1024)
        self.assertEqual(body["messages"], [{"role": "user", "content": "find files *.png"}])

    def test_output(self):
        """REQ-API-4"""
        self.urlopen = FakeUrlopen({"stop_reason": "end_turn", "content": [
            {"type": "thinking", "thinking": ""},
            {"type": "text", "text": "\n# a\nls -la\n"},
            {"type": "text", "text": "# b\nls -1\n\n"}]})
        _, out, _ = self.run_main(["list"])
        self.assertEqual(out, "# a\nls -la\n# b\nls -1\n")

    def test_strip_fences(self):
        """REQ-API-4"""
        self.assertEqual(cmdhlp.strip_fences("```bash\nls -la\n```"), "ls -la")
        self.assertEqual(cmdhlp.strip_fences("```\nls\n```\n"), "ls")
        self.assertEqual(cmdhlp.strip_fences("echo '```'"), "echo '```'")

    def test_refusal(self):
        """REQ-API-5"""
        self.urlopen = FakeUrlopen(reply("", "refusal"))
        code, out, err = self.run_main(["x"])
        self.assertEqual((code, out), (1, ""))
        self.assertIn("declined", err)

    def test_max_tokens(self):
        """REQ-API-6"""
        self.urlopen = FakeUrlopen(reply("ls", "max_tokens"))
        code, out, err = self.run_main(["x"])
        self.assertEqual((code, out), (0, "ls\n"))
        self.assertIn("cut off", err)

    def test_empty(self):
        """REQ-API-7"""
        self.urlopen = FakeUrlopen({"stop_reason": "end_turn", "content": []})
        code, out, _ = self.run_main(["x"])
        self.assertEqual((code, out), (1, ""))

    def test_api_error_exit(self):
        """REQ-API-2, REQ-KEY-5"""
        self.urlopen = FakeUrlopen(http_error(401, "invalid x-api-key"))
        code, out, err = self.run_main(["x"])
        self.assertEqual((code, out), (1, ""))
        self.assertTrue(err.startswith("cmdhlp: API key rejected (401)"))
        self.assertNotIn(GOOD_KEY, err)

    def test_setup_then_query(self):
        """REQ-SETUP-5: the original query runs after setup"""
        self.keychain.key = None
        self.urlopen = FakeUrlopen({"data": []}, reply("df -h"))
        code, out, _ = self.run_main(["disk", "usage"], stdin_text="y\n\n", tty=True)
        self.assertEqual((code, out), (0, "df -h\n"))

    def test_never_executes(self):
        """REQ-PRIV-1, REQ-PRIV-3"""
        self.urlopen = FakeUrlopen(reply("rm -rf /tmp/nothing"))
        with mock.patch("subprocess.run") as run, mock.patch("subprocess.Popen") as popen, \
                mock.patch("os.system") as system:
            self.run_main(["x"])
        run.assert_not_called()
        popen.assert_not_called()
        system.assert_not_called()


class TestHistory(Base):
    def setUp(self):
        super().setUp()
        self.keychain.key = GOOD_KEY

    def saved(self):
        with open(cmdhlp.history_path(self.env)) as f:
            return json.load(f)

    def sent_messages(self, i=-1):
        return json.loads(self.urlopen.requests[i][0].data)["messages"]

    def test_saved_after_answer(self):
        """REQ-HIST-1, REQ-HIST-7"""
        self.urlopen = FakeUrlopen(reply("ls"), reply("pwd"))
        self.run_main(["list"])
        self.run_main(["where", "am", "i"])
        data = self.saved()
        self.assertEqual(set(data), {"model", "messages"})
        self.assertEqual(data["model"], cmdhlp.DEFAULT_MODEL)
        self.assertEqual(data["messages"], [{"role": "user", "content": "where am i"},
                                            {"role": "assistant", "content": "pwd"}])
        with open(cmdhlp.history_path(self.env)) as f:
            raw = f.read()
        self.assertNotIn("zsh", raw)
        self.assertNotIn(GOOD_KEY, raw)

    def test_continue(self):
        """REQ-HIST-2"""
        self.urlopen = FakeUrlopen(reply("find . -name '*.png'"), reply("find . -name '*.png' -mtime +7"))
        self.run_main(["png", "files"])
        code, out, _ = self.run_main(["-c", "older", "than", "7", "days"])
        self.assertEqual(code, 0)
        self.assertEqual(self.sent_messages(), [
            {"role": "user", "content": "png files"},
            {"role": "assistant", "content": "find . -name '*.png'"},
            {"role": "user", "content": "older than 7 days"}])
        self.assertEqual(len(self.saved()["messages"]), 4)

    def test_trim_to_five_pairs(self):
        """REQ-HIST-2"""
        self.urlopen = FakeUrlopen(*[reply(f"a{i}") for i in range(7)])
        self.run_main(["q0"])
        for i in range(1, 7):
            self.run_main(["-c", f"q{i}"])
        msgs = self.saved()["messages"]
        self.assertEqual(len(msgs), 10)
        self.assertEqual(msgs[0], {"role": "user", "content": "q2"})
        self.assertEqual(msgs[-1], {"role": "assistant", "content": "a6"})

    def test_continue_without_history(self):
        """REQ-HIST-3"""
        os.makedirs(cmdhlp.cache_dir(self.env))
        with open(cmdhlp.history_path(self.env), "w") as f:
            f.write('{"messages": [{"role": "assistant", "content": "x"}]}')
        self.urlopen = FakeUrlopen(reply("ls"))
        code, _, err = self.run_main(["-c", "list"])
        self.assertEqual(code, 0)
        self.assertIn("no previous request", err)
        self.assertEqual(self.sent_messages(), [{"role": "user", "content": "list"}])

    def test_permissions(self):
        """REQ-HIST-4"""
        self.urlopen = FakeUrlopen(reply("ls"))
        self.run_main(["list"])
        self.assertEqual(os.stat(cmdhlp.cache_dir(self.env)).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(cmdhlp.history_path(self.env)).st_mode & 0o777, 0o600)
        self.assertEqual(os.listdir(cmdhlp.cache_dir(self.env)), ["last.json"])

    def test_unchanged_on_error_and_show_prompt(self):
        """REQ-HIST-5"""
        self.urlopen = FakeUrlopen(reply("ls"), http_error(500), reply("", "refusal"))
        self.run_main(["list"])
        before = self.saved()
        self.run_main(["-c", "more"])
        self.run_main(["-c", "more"])
        code, out, _ = self.run_main(["-c", "--show-prompt", "more"])
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out)["messages"]), 3)
        self.assertEqual(self.saved(), before)

    def test_clear(self):
        """REQ-HIST-6"""
        self.urlopen = FakeUrlopen(reply("ls"))
        self.run_main(["list"])
        code, out, _ = self.run_main(["--clear"])
        self.assertEqual(code, 0)
        self.assertIn("History deleted", out)
        self.assertFalse(os.path.exists(cmdhlp.history_path(self.env)))
        _, out, _ = self.run_main(["--clear"])
        self.assertIn("no history", out)


ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


class TestInstall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bin = os.path.join(self.tmp.name, "bin")
        self.link = os.path.join(self.bin, "cmdhlp")

    def install(self, *args):
        env = {"PATH": "/usr/bin:/bin", "HOME": self.tmp.name, "CMDHLP_BIN_DIR": self.bin}
        return subprocess.run([os.path.join(ROOT, "install.sh"), *args], env=env,
                              capture_output=True, text=True)

    def test_install_idempotent(self):
        """REQ-INSTALL-1"""
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(os.readlink(self.link), os.path.realpath(os.path.join(ROOT, "cmdhlp.py")))
        self.assertTrue(os.access(self.link, os.X_OK))
        self.assertIn("PATH", r.stdout)
        self.assertIn("rehash", r.stdout)
        r = self.install()
        self.assertEqual(r.returncode, 0)
        self.assertIn("Already installed", r.stdout)

    def test_no_overwrite(self):
        """REQ-INSTALL-1"""
        os.makedirs(self.bin)
        with open(self.link, "w") as f:
            f.write("mine")
        r = self.install()
        self.assertEqual(r.returncode, 1)
        with open(self.link) as f:
            self.assertEqual(f.read(), "mine")
        self.install("--uninstall")
        self.assertTrue(os.path.exists(self.link))

    def test_uninstall(self):
        """REQ-INSTALL-2"""
        self.install()
        r = self.install("--uninstall")
        self.assertEqual(r.returncode, 0)
        self.assertFalse(os.path.lexists(self.link))

    def test_runs_via_link(self):
        """REQ-INSTALL-1"""
        self.install()
        r = subprocess.run([self.link, "--show-prompt", "hi"], capture_output=True, text=True,
                           env={"PATH": os.environ["PATH"], "SHELL": "/bin/zsh",
                                "XDG_CONFIG_HOME": self.tmp.name, "XDG_CACHE_HOME": self.tmp.name})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["messages"][0]["content"], "hi")


class TestLanguage(unittest.TestCase):
    def test_english_only(self):
        """REQ-UI-1"""
        for name in ("cmdhlp.py", "install.sh", "README.md", "SPEC.md", "CLAUDE.md", "tests/test_cmdhlp.py"):
            with open(os.path.join(ROOT, name), encoding="utf-8") as f:
                for n, line in enumerate(f, 1):
                    self.assertIsNone(re.search("[\u0400-\u04FF]", line), f"{name}:{n}: {line.strip()}")


class TestDoc(unittest.TestCase):
    def test_license(self):
        """REQ-DOC-2"""
        with open(os.path.join(ROOT, "LICENSE")) as f:
            self.assertTrue(f.read().startswith("MIT License"))
        with open(os.path.join(ROOT, "README.md")) as f:
            self.assertIn("[MIT](LICENSE)", f.read())

    def test_readme(self):
        """REQ-DOC-1"""
        with open(os.path.join(ROOT, "README.md")) as f:
            text = f.read()
        for s in ("install.sh", "--setup", "noglob", "--continue", "--show-prompt", "--clear",
                  "--forget-key", "--status", "--select-model", "ANTHROPIC_API_KEY", "Privacy", "rehash"):
            self.assertIn(s, text)


WS = "wrkspc_01AbCdEf"


def ws_error():
    return http_error(400, "This API key is not scoped to a workspace, so this request must include the anthropic-workspace-id header with the ID of the workspace to use.")


MODELS = {"data": [
    {"type": "model", "id": "claude-opus-5-5", "display_name": "Claude Opus 5.5"},
    {"type": "model", "id": "claude-sonnet-5-5", "display_name": "Claude Sonnet 5.5"},
    {"type": "model", "id": "claude-haiku-5-5", "display_name": "Claude Haiku 5.5"},
    {"type": "model", "display_name": "broken entry"},
], "has_more": False}


class TestChooseModel(Base):
    def setup_with(self, answers, models=MODELS):
        self.urlopen = FakeUrlopen(models)
        return self.run_main(["--setup"], stdin_text=answers, tty=True)

    def test_list_shown_with_current_marked(self):
        """REQ-SETUP-3"""
        code, out, err = self.setup_with("\n")
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "")
        self.assertIn("Available models:", err)
        self.assertRegex(err, r"  1\) Claude Opus 5\.5 +claude-opus-5-5")
        self.assertRegex(err, r"\*  3\) Claude Haiku 5\.5 +claude-haiku-5-5")
        self.assertNotIn("broken entry", err)
        self.assertEqual(cmdhlp.load_config(self.env), {})

    def test_pick_by_number(self):
        """REQ-SETUP-3"""
        self.setup_with("2\n")
        self.assertEqual(cmdhlp.load_config(self.env)["model"], "claude-sonnet-5-5")

    def test_pick_by_id(self):
        """REQ-SETUP-3"""
        self.setup_with("claude-opus-5-5\n")
        self.assertEqual(cmdhlp.load_config(self.env)["model"], "claude-opus-5-5")

    def test_invalid_then_retry(self):
        """REQ-SETUP-3"""
        code, _, err = self.setup_with("9\nclaude-opus-9\n1\n")
        self.assertEqual(code, 0)
        self.assertEqual(err.count("Not in the list"), 2)
        self.assertEqual(cmdhlp.load_config(self.env)["model"], "claude-opus-5-5")

    def test_empty_list_accepts_any(self):
        """REQ-SETUP-3"""
        self.setup_with("my-model\n", models={"data": []})
        self.assertEqual(cmdhlp.load_config(self.env)["model"], "my-model")


class TestSelectModel(Base):
    def setUp(self):
        super().setUp()
        self.keychain.key = GOOD_KEY

    def select(self, answers, tty=True):
        return self.run_main(["--select-model"], stdin_text=answers, tty=tty)

    def test_pick_without_key_prompt(self):
        """REQ-MODEL-4"""
        self.urlopen = FakeUrlopen(MODELS)
        self.fake_getpass = mock.Mock(side_effect=AssertionError("key must not be asked"))
        code, out, err = self.select("2\n")
        self.assertEqual(code, 0, err)
        self.assertEqual(cmdhlp.load_config(self.env), {"model": "claude-sonnet-5-5"})
        self.assertNotIn("API key (input hidden)", err)
        self.assertEqual(out, "")
        req, _ = self.urlopen.requests[0]
        self.assertEqual(req.full_url, "https://api.anthropic.com/v1/models?limit=100")
        self.assertEqual(req.get_header("X-api-key"), GOOD_KEY)

    def test_uses_env_key_and_workspace(self):
        """REQ-MODEL-4, REQ-KEY-1, REQ-WS-1"""
        self.keychain.key = None
        self.env["ANTHROPIC_API_KEY"] = "envkey-" + "x" * 30
        self.write_config({"workspace_id": WS})
        self.urlopen = FakeUrlopen(MODELS)
        self.select("1\n")
        req, _ = self.urlopen.requests[0]
        self.assertEqual(req.get_header("X-api-key"), "envkey-" + "x" * 30)
        self.assertEqual(req.get_header("Anthropic-workspace-id"), WS)
        self.assertEqual(cmdhlp.load_config(self.env), {"workspace_id": WS, "model": "claude-opus-5-5"})

    def test_enter_keeps(self):
        """REQ-MODEL-4"""
        self.write_config({"model": "claude-opus-5-5"})
        self.urlopen = FakeUrlopen(MODELS)
        code, _, err = self.select("\n")
        self.assertEqual(code, 0)
        self.assertRegex(err, r"\*  1\) Claude Opus 5\.5")
        self.assertEqual(cmdhlp.load_config(self.env), {"model": "claude-opus-5-5"})

    def test_no_key(self):
        """REQ-MODEL-4"""
        self.keychain.key = None
        code, _, err = self.select("1\n")
        self.assertEqual(code, 2)
        self.assertIn("cmdhlp --setup", err)
        self.assertEqual(self.urlopen.requests, [])

    def test_needs_tty(self):
        """REQ-MODEL-4"""
        code, _, _ = self.select("1\n", tty=False)
        self.assertEqual(code, 2)
        self.assertEqual(self.urlopen.requests, [])

    def test_api_error(self):
        """REQ-MODEL-4"""
        self.write_config({"model": "m"})
        self.urlopen = FakeUrlopen(http_error(401, "invalid x-api-key"))
        code, _, err = self.select("1\n")
        self.assertEqual(code, 1)
        self.assertIn("API key rejected", err)
        self.assertEqual(cmdhlp.load_config(self.env), {"model": "m"})

    def test_env_model_warning(self):
        """REQ-MODEL-5"""
        self.env["CMDHLP_MODEL"] = "claude-haiku-5-5"
        self.urlopen = FakeUrlopen(MODELS)
        _, _, err = self.select("1\n")
        self.assertIn("CMDHLP_MODEL is set", err)


class TestWorkspace(Base):
    def test_setup_org_key_asks_workspace(self):
        """REQ-SETUP-9, REQ-WS-1"""
        self.urlopen = FakeUrlopen(ws_error(), MODELS)
        code, out, err = self.run_main(["--setup"], stdin_text=WS + "\n\n", tty=True)
        self.assertIn("claude-opus-5-5", err)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.keychain.key, GOOD_KEY)
        self.assertEqual(cmdhlp.load_config(self.env), {"workspace_id": WS})
        self.assertIn("whole organization", err)
        first, second = (r for r, _ in self.urlopen.requests)
        self.assertIsNone(first.get_header("Anthropic-workspace-id"))
        self.assertEqual(second.get_header("Anthropic-workspace-id"), WS)

    def test_setup_workspace_default_from_config(self):
        """REQ-SETUP-9"""
        self.write_config({"workspace_id": WS})
        self.urlopen = FakeUrlopen(ws_error(), {"data": []})
        code, _, err = self.run_main(["--setup"], stdin_text="\n\n", tty=True)
        self.assertEqual(code, 0, err)
        self.assertIn(f"Workspace ID [{WS}]", err)
        self.assertEqual(cmdhlp.load_config(self.env)["workspace_id"], WS)

    def test_setup_workspace_cancel(self):
        """REQ-SETUP-9"""
        self.urlopen = FakeUrlopen(ws_error())
        code, _, _ = self.run_main(["--setup"], stdin_text="\n", tty=True)
        self.assertEqual(code, 2)
        self.assertIsNone(self.keychain.key)

    def test_setup_workspace_bad_format(self):
        """REQ-WS-2"""
        self.urlopen = FakeUrlopen(ws_error())
        code, _, _ = self.run_main(["--setup"], stdin_text="nope\n", tty=True)
        self.assertEqual(code, 2)
        self.assertIsNone(self.keychain.key)
        self.assertEqual(len(self.urlopen.requests), 1)

    def test_setup_workspace_rejected(self):
        """REQ-SETUP-9"""
        self.urlopen = FakeUrlopen(ws_error(), http_error(403, "no access to workspace"))
        code, _, err = self.run_main(["--setup"], stdin_text=WS + "\n", tty=True)
        self.assertEqual(code, 1)
        self.assertIsNone(self.keychain.key)
        self.assertNotIn("workspace_id", cmdhlp.load_config(self.env))

    def test_setup_scoped_key_clears_workspace(self):
        """REQ-SETUP-10"""
        self.write_config({"workspace_id": WS, "model": "m"})
        self.urlopen = FakeUrlopen({"data": []})
        code, _, _ = self.run_main(["--setup"], stdin_text="\n", tty=True)
        self.assertEqual(code, 0)
        self.assertEqual(cmdhlp.load_config(self.env), {"model": "m"})

    def test_header_on_query(self):
        """REQ-WS-1, REQ-API-1"""
        self.keychain.key = GOOD_KEY
        self.write_config({"workspace_id": WS})
        self.urlopen = FakeUrlopen(reply("ls"), reply("ls"))
        self.run_main(["list"])
        self.assertEqual(self.urlopen.requests[0][0].get_header("Anthropic-workspace-id"), WS)
        self.env["CMDHLP_WORKSPACE_ID"] = "wrkspc_fromenv"
        self.run_main(["list"])
        self.assertEqual(self.urlopen.requests[1][0].get_header("Anthropic-workspace-id"), "wrkspc_fromenv")

    def test_no_header_without_workspace(self):
        """REQ-WS-1"""
        self.keychain.key = GOOD_KEY
        self.urlopen = FakeUrlopen(reply("ls"))
        self.run_main(["list"])
        self.assertIsNone(self.urlopen.requests[0][0].get_header("Anthropic-workspace-id"))

    def test_invalid_workspace(self):
        """REQ-WS-2"""
        self.keychain.key = GOOD_KEY
        self.env["CMDHLP_WORKSPACE_ID"] = "wrkspc_x\r\nX-Evil: 1"
        code, _, err = self.run_main(["list"])
        self.assertEqual(code, 2)
        self.assertIn("CMDHLP_WORKSPACE_ID", err)
        self.assertEqual(self.urlopen.requests, [])

    def test_hint_on_query(self):
        """REQ-WS-3"""
        self.keychain.key = GOOD_KEY
        self.urlopen = FakeUrlopen(ws_error())
        code, _, err = self.run_main(["list"])
        self.assertEqual(code, 1)
        self.assertIn("CMDHLP_WORKSPACE_ID", err)
        self.assertIn("cmdhlp --setup", err)

    def test_status(self):
        """REQ-WS-4"""
        _, out, _ = self.run_main(["--status"])
        self.assertNotIn("workspace", out)
        self.write_config({"workspace_id": WS})
        _, out, _ = self.run_main(["--status"])
        self.assertIn(f"workspace: {WS} (config.json)", out)


if __name__ == "__main__":
    unittest.main()

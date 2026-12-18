#!/usr/bin/env python3
"""cmdhlp: suggests shell commands via an LLM. Requirements: SPEC.md."""

import argparse
import getpass
import json
import os
import platform
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

DEFAULT_MODEL = "claude-haiku-5-5"
MAX_TOKENS = 1024

API_URL = "https://api.anthropic.com"
API_VERSION = "2026-10-21"
API_TIMEOUT = 60

SECURITY = "/usr/bin/security"
KC_SERVICE = "cmdhlp"
KC_ACCOUNT = "anthropic-api-key"
KC_NOT_FOUND = 44
KEY_RE = re.compile(r"^[A-Za-z0-9_-]{20,}$")
WORKSPACE_RE = re.compile(r"^wrkspc_[A-Za-z0-9]+$")
HISTORY_PAIRS = 5
MODELS_PATH = "/v1/models?limit=100"


class CmdhlpError(Exception):
    def __init__(self, message, code=1, status=None, api_message=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.api_message = api_message

    def needs_workspace(self):
        """REQ-SETUP-9, REQ-WS-3: org-wide key, anthropic-workspace-id is required."""
        return self.status == 400 and "anthropic-workspace-id" in (self.api_message or "")


# --- paths and config (REQ-MODEL) ------------------------------------------

def config_dir(env):
    """REQ-MODEL-3"""
    base = env.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "cmdhlp")


def cache_dir(env):
    """REQ-MODEL-3"""
    base = env.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "cmdhlp")


def load_config(env):
    """REQ-MODEL-2: a missing or broken config yields an empty dict."""
    try:
        with open(os.path.join(config_dir(env), "config.json"), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(env, updates):
    """REQ-SETUP-3: updates the given fields and keeps the rest."""
    data = load_config(env)
    data.update(updates)
    data = {k: v for k, v in data.items() if v is not None}  # None removes the field
    os.makedirs(config_dir(env), exist_ok=True)
    with open(os.path.join(config_dir(env), "config.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def resolve_model(cli_model, env):
    """REQ-MODEL-1"""
    return (cli_model or env.get("CMDHLP_MODEL")
            or load_config(env).get("model") or DEFAULT_MODEL)


def resolve_workspace(env):
    """REQ-WS-1, REQ-WS-2: (id, source) or (None, None)."""
    for value, source in ((env.get("CMDHLP_WORKSPACE_ID"), "CMDHLP_WORKSPACE_ID"),
                          (load_config(env).get("workspace_id"), "config.json")):
        if value:
            if not isinstance(value, str) or not WORKSPACE_RE.match(value):
                raise CmdhlpError(f"invalid Workspace ID in {source} (expected wrkspc_...)", 2)
            return value, source
    return None, None


# --- history (REQ-HIST) -------------------------------------------------------

def history_path(env):
    return os.path.join(cache_dir(env), "last.json")


def load_history(env):
    """REQ-HIST-3: None if there is no history or it is broken."""
    try:
        with open(history_path(env), encoding="utf-8") as f:
            messages = json.load(f)["messages"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    roles = ["user", "assistant"] * (len(messages) // 2)
    if not messages or [m.get("role") if isinstance(m, dict) else None for m in messages] != roles \
            or not all(isinstance(m.get("content"), str) for m in messages):
        return None
    return messages


def save_history(env, messages, model):
    """REQ-HIST-1, 2, 4, 7"""
    d = cache_dir(env)
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    path = history_path(env)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"model": model, "messages": messages[-2 * HISTORY_PAIRS:]}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def clear_history(env):
    """REQ-HIST-6"""
    try:
        os.remove(history_path(env))
        return True
    except FileNotFoundError:
        return False


# --- Keychain (REQ-KEY) --------------------------------------------------------

class Keychain:
    """REQ-KEY-2, REQ-KEY-3, REQ-KEY-6: macOS Keychain via /usr/bin/security."""

    def __init__(self, run=subprocess.run, available=None):
        self.run = run
        self.available = sys.platform == "darwin" if available is None else available

    def _security(self, *args, input=None):
        return self.run([SECURITY, *args], input=input, capture_output=True, text=True)

    def get(self):
        if not self.available:
            return None
        r = self._security("find-generic-password", "-s", KC_SERVICE, "-a", KC_ACCOUNT, "-w")
        if r.returncode == KC_NOT_FOUND:
            return None
        if r.returncode != 0:
            raise CmdhlpError(f"Keychain: failed to read the key (exit code {r.returncode})")
        return r.stdout.strip() or None

    def set(self, key):
        if not KEY_RE.match(key):  # REQ-KEY-4; also prevents injection into the security -i command
            raise CmdhlpError("the key has an invalid format", 2)
        cmd = (f'add-generic-password -U -s {KC_SERVICE} -a {KC_ACCOUNT} '
               f'-l "cmdhlp: Anthropic API key" -w {key}\n')
        self._security("-i", input=cmd)
        if self.get() != key:
            raise CmdhlpError("failed to save the key to Keychain")

    def delete(self):
        r = self._security("delete-generic-password", "-s", KC_SERVICE, "-a", KC_ACCOUNT)
        if r.returncode == KC_NOT_FOUND:
            return False
        if r.returncode != 0:
            raise CmdhlpError(f"Keychain: failed to delete the key (exit code {r.returncode})")
        return True


def get_key(keychain, env):
    """REQ-KEY-1: returns (key, source) or (None, None)."""
    if env.get("ANTHROPIC_API_KEY"):
        return env["ANTHROPIC_API_KEY"], "env"
    key = keychain.get()
    return (key, "keychain") if key else (None, None)


def mask_key(key):
    """REQ-SETUP-7, REQ-KEY-5"""
    return f"{key[:7]}…{key[-4:]}" if len(key) > 16 else "****"


# --- HTTP (REQ-API) ------------------------------------------------------------

def _api_error_message(err):
    try:
        return json.loads(err.read().decode("utf-8"))["error"]["message"]
    except Exception:
        return err.reason or "no details"
    finally:
        err.close()


def api_request(method, path, key, body=None, urlopen=urllib.request.urlopen, workspace=None):
    """REQ-API-1, REQ-API-2, REQ-WS-1, REQ-WS-3"""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {
        "x-api-key": key,
        "anthropic-version": API_VERSION,
        "content-type": "application/json",
    }
    if workspace:
        headers["anthropic-workspace-id"] = workspace
    req = urllib.request.Request(API_URL + path, data=data, method=method, headers=headers)
    try:
        with urlopen(req, timeout=API_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        msg = _api_error_message(e)
        if e.code in (401, 403):
            raise CmdhlpError(f"API key rejected ({e.code}): {msg}. To set up the key: cmdhlp --setup")
        err = CmdhlpError(f"API error {e.code}: {msg}", status=e.code, api_message=msg)
        if err.needs_workspace():
            err.args = (f"{err}\nThis key covers the whole organization: set a workspace "
                        "with `cmdhlp --setup` or CMDHLP_WORKSPACE_ID",)
        raise err
    except urllib.error.URLError as e:
        raise CmdhlpError(f"cannot reach the API: {e.reason}")
    except TimeoutError:
        raise CmdhlpError("the API did not respond in time")
    except ValueError:
        raise CmdhlpError("invalid API response")


# --- input (REQ-INPUT) -------------------------------------------------------

def read_query(words, stdin, stderr):
    """REQ-INPUT-1..4"""
    if words:
        query = " ".join(words)
    elif not stdin.isatty():
        query = stdin.read()
    else:
        stderr.write("cmdhlp> ")
        stderr.flush()
        query = stdin.readline()
    query = query.strip()
    if not query:
        raise CmdhlpError("empty query", 2)
    return query


# --- context and prompt (REQ-CTX, REQ-PROMPT) --------------------------------

def _os_description():
    system = platform.system()
    if system == "Darwin":
        return f"macOS {platform.mac_ver()[0]}".strip()
    if system == "Linux":
        try:
            name = platform.freedesktop_os_release().get("PRETTY_NAME")
            if name:
                return f"Linux ({name})"
        except OSError:
            pass
    return f"{system} {platform.release()}".strip()


def system_context(env):
    """REQ-CTX-1..3: only OS, architecture and shell name, without running processes."""
    shell = os.path.basename(env.get("SHELL", "").rstrip("/")) or "unknown"
    return {"os": _os_description(), "arch": platform.machine() or "unknown", "shell": shell}


SYSTEM_PROMPT = """You are a command-line assistant. The user describes a task; you reply with shell command(s) ready to copy and paste into their terminal.

Environment:
- OS: {os}
- CPU architecture: {arch}
- Shell: {shell}

Rules:
- Output only commands. No explanations, no prose, no Markdown, no code fences.
- Give one command by default. Only when there are meaningfully different approaches, give up to 3 variants, each preceded by a one-line comment starting with "# ".
- Write comments in the same language as the user's request.
- Use syntax and tools that work on this OS and shell (for example, BSD utilities on macOS, not GNU-only flags).
- If a command is destructive or irreversible, add a "# " comment warning about it.
- If the request is ambiguous, choose the most likely interpretation. If it cannot be done with a shell command, reply with a single "# " comment saying so."""


def build_system_prompt(ctx):
    """REQ-PROMPT-1, REQ-PROMPT-2"""
    return SYSTEM_PROMPT.format(**ctx)


def build_request(query, history, ctx, model):
    """REQ-PRIV-2: the request holds only the system prompt, history and the query."""
    return {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "system": build_system_prompt(ctx),
        "messages": list(history) + [{"role": "user", "content": query}],
        "output_config": {"effort": "low"},  # REQ-API-3
    }


def strip_fences(text):
    """REQ-API-4: strip a ```...``` Markdown fence if the model added one."""
    lines = text.strip().splitlines()
    if len(lines) >= 2 and lines[0].startswith("```") and lines[-1].strip() == "```":
        lines = lines[1:-1]
    return "\n".join(lines).strip()


def ask_llm(body, key, urlopen, stderr, workspace=None):
    """REQ-API-3..7. Returns the answer text."""
    resp = api_request("POST", "/v1/messages", key, body, urlopen=urlopen, workspace=workspace)
    if resp.get("stop_reason") == "refusal":
        raise CmdhlpError("the model declined to answer this request")
    text = "".join(b.get("text", "") for b in resp.get("content") or [] if b.get("type") == "text")
    text = strip_fences(text)
    if not text:
        raise CmdhlpError("the model returned an empty answer")
    if resp.get("stop_reason") == "max_tokens":
        stderr.write("cmdhlp: the answer was cut off at the length limit\n")
    return text


# --- CLI -----------------------------------------------------------------------

def parse_args(argv):
    p = argparse.ArgumentParser(
        prog="cmdhlp",
        description="Suggest a shell command for a task described in plain words. Put flags before the query.",
    )
    p.add_argument("-c", "--continue", dest="cont", action="store_true",
                   help="continue the previous request (refine the answer)")
    p.add_argument("-m", "--model", help=f"model (default {DEFAULT_MODEL})")
    p.add_argument("--show-prompt", action="store_true",
                   help="print the LLM request and exit without sending it")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--setup", action="store_true", help="save the API key to Keychain and choose a model")
    g.add_argument("--select-model", action="store_true",
                   help="choose the default model from the list available to your key")
    g.add_argument("--status", action="store_true", help="show where the key comes from and which model is used")
    g.add_argument("--forget-key", action="store_true", help="delete the API key from Keychain")
    g.add_argument("--clear", action="store_true", help="delete the saved history")
    # REQ-INPUT-5: everything from the first positional word is the query
    p.add_argument("query", nargs=argparse.REMAINDER, help="task description")
    return p.parse_args(argv)


@dataclass
class IO:
    stdin: Any
    stdout: Any
    stderr: Any
    env: Any
    keychain: Keychain = field(default_factory=Keychain)
    urlopen: Callable = urllib.request.urlopen
    getpass: Callable = getpass.getpass

    def ask(self, prompt):
        """REQ-SETUP-8: dialogs go to stderr."""
        self.stderr.write(prompt)
        self.stderr.flush()
        return self.stdin.readline().strip()


def setup(io):
    """REQ-SETUP-1..4, 8. Returns the saved key."""
    if not io.keychain.available:
        raise CmdhlpError("Keychain is available only on macOS; set the key in ANTHROPIC_API_KEY", 2)
    if not io.stdin.isatty():
        raise CmdhlpError("--setup needs an interactive terminal", 2)
    io.stderr.write("Create an API key in Claude Console: Settings -> API keys.\n")
    key = io.getpass("Anthropic API key (input hidden): ", stream=io.stderr).strip()
    if not KEY_RE.match(key):  # REQ-KEY-4
        raise CmdhlpError("the key has an invalid format", 2)
    io.stderr.write("Checking the key...\n")
    workspace, models = check_key(io, key)
    io.keychain.set(key)
    save_config(io.env, {"workspace_id": workspace})  # REQ-SETUP-9, REQ-SETUP-10
    io.stderr.write("Key saved to Keychain.\n")
    if workspace:
        io.stderr.write(f"Workspace ID saved: {workspace}\n")
    if io.env.get("ANTHROPIC_API_KEY"):  # REQ-SETUP-4
        io.stderr.write("Note: ANTHROPIC_API_KEY is set and takes precedence over the Keychain key.\n")
    save_model(io, choose_model(io, models))
    return key


def save_model(io, model):
    """REQ-SETUP-3, REQ-MODEL-4, REQ-MODEL-5"""
    if not model:
        return
    save_config(io.env, {"model": model})
    io.stderr.write(f"Model saved: {model}\n")
    if io.env.get("CMDHLP_MODEL"):
        io.stderr.write("Note: CMDHLP_MODEL is set and takes precedence over the saved model.\n")


def select_model(io):
    """REQ-MODEL-4: change the default model using the stored key."""
    if not io.stdin.isatty():
        raise CmdhlpError("--select-model needs an interactive terminal", 2)
    key, _ = get_key(io.keychain, io.env)
    if not key:
        raise CmdhlpError("API key is not set: run `cmdhlp --setup` or set ANTHROPIC_API_KEY", 2)
    workspace, _ = resolve_workspace(io.env)
    models = list_models(api_request("GET", MODELS_PATH, key, urlopen=io.urlopen, workspace=workspace))
    save_model(io, choose_model(io, models))
    return 0


def choose_model(io, models):
    """REQ-SETUP-3: pick a model by number or ID; None keeps the current one."""
    current = resolve_model(None, io.env)
    ids = [m["id"] for m in models]
    if models:
        io.stderr.write("Available models:\n")
        width = max(len(m.get("display_name") or "") for m in models)
        for n, m in enumerate(models, 1):
            mark = "*" if m["id"] == current else " "
            io.stderr.write(f" {mark}{n:>3}) {(m.get('display_name') or ''):<{width}}  {m['id']}\n")
    while True:
        answer = io.ask(f"Model [{current}] (number or ID, Enter to keep): ")
        if not answer:
            return None
        if not ids:
            return answer
        if answer.isdigit() and 1 <= int(answer) <= len(ids):
            return ids[int(answer) - 1]
        if answer in ids:
            return answer
        io.stderr.write(f"Not in the list: {answer}\n")


def check_key(io, key):
    """REQ-SETUP-2, REQ-SETUP-9. Returns (Workspace ID or None, list of models)."""
    try:
        return None, list_models(api_request("GET", MODELS_PATH, key, urlopen=io.urlopen))
    except CmdhlpError as e:
        if not e.needs_workspace():
            raise
    current = load_config(io.env).get("workspace_id") or ""
    io.stderr.write(
        "This key covers the whole organization, so requests need a workspace ID.\n"
        "Simpler and safer: create a key inside one workspace (Claude Console -> Workspaces).\n"
        "Or enter the Workspace ID (wrkspc_..., shown in the workspace settings in Console).\n")
    workspace = io.ask(f"Workspace ID [{current}]: " if current else "Workspace ID: ") or current
    if not workspace:
        raise CmdhlpError("no Workspace ID given; the key was not saved", 2)
    if not WORKSPACE_RE.match(workspace):  # REQ-WS-2
        raise CmdhlpError("invalid Workspace ID (expected wrkspc_...); the key was not saved", 2)
    io.stderr.write("Checking the key with this workspace...\n")
    resp = api_request("GET", MODELS_PATH, key, urlopen=io.urlopen, workspace=workspace)
    return workspace, list_models(resp)


def list_models(resp):
    """REQ-SETUP-3: models from a /v1/models response; malformed entries are skipped."""
    data = resp.get("data") if isinstance(resp, dict) else None
    return [m for m in data or [] if isinstance(m, dict) and isinstance(m.get("id"), str)]


def ensure_key(io):
    """REQ-KEY-1, REQ-SETUP-5"""
    key, _ = get_key(io.keychain, io.env)
    if key:
        return key
    hint = "run `cmdhlp --setup` or set ANTHROPIC_API_KEY"
    if not (io.stdin.isatty() and io.stderr.isatty()):
        raise CmdhlpError(f"API key is not set: {hint}", 2)
    answer = io.ask("API key is not set. Set it up now? [Y/n] ").lower()
    if answer not in ("", "y", "yes"):
        raise CmdhlpError(f"API key is not set: {hint}", 2)
    return setup(io)


def status(io, cli_model):
    """REQ-SETUP-7"""
    key, source = get_key(io.keychain, io.env)
    io.stdout.write(f"key:       {f'{source} ({mask_key(key)})' if key else 'not set'}\n")
    io.stdout.write(f"model:     {resolve_model(cli_model, io.env)}\n")
    workspace, ws_source = resolve_workspace(io.env)  # REQ-WS-4
    if workspace:
        io.stdout.write(f"workspace: {workspace} ({ws_source})\n")
    return 0


def run(args, io):
    if args.setup:
        setup(io)
        return 0
    if args.select_model:
        return select_model(io)
    if args.status:
        return status(io, args.model)
    if args.forget_key:  # REQ-SETUP-6
        if not io.keychain.available:
            raise CmdhlpError("Keychain is available only on macOS", 2)
        removed = io.keychain.delete()
        io.stdout.write("Key deleted from Keychain.\n" if removed else "There was no key in Keychain.\n")
        return 0
    if args.clear:  # REQ-HIST-6
        io.stdout.write("History deleted.\n" if clear_history(io.env) else "There was no history.\n")
        return 0
    query = read_query(args.query, io.stdin, io.stderr)
    model = resolve_model(args.model, io.env)
    history = []
    if args.cont:  # REQ-HIST-2, REQ-HIST-3
        history = load_history(io.env)
        if history is None:
            io.stderr.write("cmdhlp: no previous request; running as a new one\n")
            history = []
    body = build_request(query, history, system_context(io.env), model)
    if args.show_prompt:  # REQ-PROMPT-3
        io.stdout.write(json.dumps(body, ensure_ascii=False, indent=2) + "\n")
        return 0
    key = ensure_key(io)
    workspace, _ = resolve_workspace(io.env)
    answer = ask_llm(body, key, io.urlopen, io.stderr, workspace)
    io.stdout.write(answer + "\n")
    save_history(io.env, body["messages"] + [{"role": "assistant", "content": answer}], model)
    return 0


def main(argv=None, stdin=None, stdout=None, stderr=None, env=None, **deps):
    io = IO(stdin=stdin or sys.stdin, stdout=stdout or sys.stdout, stderr=stderr or sys.stderr,
            env=os.environ if env is None else env, **deps)
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        return run(args, io)
    except CmdhlpError as e:
        io.stderr.write(f"cmdhlp: {e}\n")
        return e.code
    except (KeyboardInterrupt, EOFError):
        io.stderr.write("\n")
        return 130


if __name__ == "__main__":
    sys.exit(main())

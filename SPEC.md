# cmdhlp — specification

`cmdhlp` is a command-line utility for local use: it takes a task described in natural language and prints a ready-to-paste shell command obtained from an LLM (Anthropic Claude API).

```
$ cmdhlp find files with name '*.png'
find . -name "*.png"
```

The keywords MUST / SHOULD / MAY are used as defined in RFC 2119.

## Query input (INPUT)

- **REQ-INPUT-1** MUST: positional arguments are joined with single spaces to form the query.
- **REQ-INPUT-2** MUST: with no positional arguments and a non-TTY stdin, the query is read from stdin in full, with surrounding whitespace trimmed.
- **REQ-INPUT-3** MUST: with no positional arguments and a TTY stdin, the utility prints the prompt `cmdhlp> ` to stderr and reads one line.
- **REQ-INPUT-4** MUST: an empty query prints a message to stderr and exits with code 2.
- **REQ-INPUT-5** MUST: the utility's flags go before the query; everything from the first positional word on is the query, including words starting with `-`.

## System context (CTX)

- **REQ-CTX-1** MUST: the context contains only: OS name and version, CPU architecture, shell name (basename of `$SHELL`, `unknown` if the variable is not set).
- **REQ-CTX-2** MUST NOT: the context does not include the current directory, user name, host name, other environment variables, contents of user files, or shell history.
- **REQ-CTX-3** MUST: the context is collected without running external processes (the `platform` module and the `SHELL` variable; on Linux reading `/etc/os-release` is allowed).

## System prompt (PROMPT)

- **REQ-PROMPT-1** MUST: the system prompt tells the model to: output only commands ready to paste into a terminal, with no explanatory text and no Markdown; give one command by default; when approaches differ meaningfully, give up to 3 variants, each preceded by a one-line `# ` comment; write comments in the language of the query; respect the OS and shell (for example, BSD utilities on macOS); add a warning `# ` comment to destructive commands.
- **REQ-PROMPT-2** MUST: the system prompt includes the context from REQ-CTX-1.
- **REQ-PROMPT-3** MUST: `--show-prompt` prints the API request body as JSON to stdout and exits with code 0, without network access and without reading the API key.

## Model (MODEL)

- **REQ-MODEL-1** MUST: the model is chosen by priority: `-m/--model` flag → `CMDHLP_MODEL` variable → `model` field in `~/.config/cmdhlp/config.json` → `claude-haiku-5-5`.
- **REQ-MODEL-2** MUST: a missing or broken `config.json` is not an error; the next source is used.
- **REQ-MODEL-3** MUST: `XDG_CONFIG_HOME` (instead of `~/.config`) and `XDG_CACHE_HOME` (instead of `~/.cache`) are honored.
- **REQ-MODEL-4** MUST: `cmdhlp --select-model` changes the model without asking for the key: it takes the key per REQ-KEY-1 and the Workspace ID per REQ-WS-1, requests `GET /v1/models?limit=100` and offers the choice as in REQ-SETUP-3. It requires a TTY stdin (otherwise code 2). Without a key: an error suggesting `cmdhlp --setup`, code 2. An API error: code 1, the config is not changed. Empty input: code 0, nothing changes.
- **REQ-MODEL-5** SHOULD: if `CMDHLP_MODEL` is set when a model is saved (setup or `--select-model`), a warning says the variable takes precedence over `config.json`.

## API key (KEY)

- **REQ-KEY-1** MUST: the key is looked up in order: non-empty `ANTHROPIC_API_KEY` variable → macOS Keychain (generic password, service `cmdhlp`, account `anthropic-api-key`) → no key.
- **REQ-KEY-2** MUST: Keychain is accessed only through `/usr/bin/security`. Read: `find-generic-password -s cmdhlp -a anthropic-api-key -w`; exit code 44 (not found) means "no key", any other non-zero code is an error.
- **REQ-KEY-3** MUST: writing goes through `security -i` with an `add-generic-password -U …` command on stdin, so the key never appears in any process's arguments. After writing, the key is read back and compared; a mismatch is an error.
- **REQ-KEY-4** MUST: only keys matching `^[A-Za-z0-9_-]{20,}$` are accepted.
- **REQ-KEY-5** MUST NOT: the key is never printed to stdout/stderr (including `--show-prompt`, `--status` and error messages) and never written to files by the utility.
- **REQ-KEY-6** MUST: outside macOS Keychain is unavailable; the only key source is `ANTHROPIC_API_KEY`.

## Setup (SETUP)

- **REQ-SETUP-1** MUST: `cmdhlp --setup` requires a TTY stdin (otherwise an error, code 2) and outside macOS fails with a hint about `ANTHROPIC_API_KEY` (code 2). The key is typed without echo (`getpass`).
- **REQ-SETUP-2** MUST: before saving, the key is checked with `GET /v1/models?limit=100` (the same response provides the model list for REQ-SETUP-3); on any error the key is not saved, code 1.
- **REQ-SETUP-3** MUST: after saving the key, setup prints a numbered list of the models available to the key (name and ID, in API response order; the current model marked with `*`) and asks `Model [<current>] (number or ID, Enter to keep): `. A number or an ID from the list selects the model; empty input changes nothing; any other input prints a message and asks again. If the list is empty, any ID is accepted. The chosen model is written to the `model` field of `config.json` (other fields are kept).
- **REQ-SETUP-4** SHOULD: if `ANTHROPIC_API_KEY` is set, setup warns that the variable takes precedence over Keychain.
- **REQ-SETUP-5** MUST: on a regular query without a key: if stdin and stderr are TTYs, the utility asks `Set it up now? [Y/n]`; consent runs setup and then the original query, refusal exits with code 2. Without a TTY: an error suggesting `cmdhlp --setup` / `ANTHROPIC_API_KEY`, code 2.
- **REQ-SETUP-6** MUST: `cmdhlp --forget-key` deletes the key from Keychain and reports whether it was there; code 0.
- **REQ-SETUP-7** MUST: `cmdhlp --status` prints the key source (`env`, `keychain` or `not set`) with a mask (first 7 and last 4 characters) and the current model; code 0.
- **REQ-SETUP-8** MUST: all setup dialogs write to stderr; stdout is reserved for the result.
- **REQ-SETUP-9** MUST: if the key check (REQ-SETUP-2) returns 400 demanding the `anthropic-workspace-id` header (the key covers the whole organization), setup explains this, recommends a key scoped to one workspace, and asks `Workspace ID [<current>]: `. Empty input with no current value cancels without saving (code 2). The key is then checked again with that header; on success the key is saved to Keychain and the ID to the `workspace_id` field of `config.json`.
- **REQ-SETUP-10** MUST: if the key passed the check without the header, the `workspace_id` field is removed from `config.json`.

## Workspace (WS)

- **REQ-WS-1** MUST: the workspace ID is taken by priority: `CMDHLP_WORKSPACE_ID` variable → `workspace_id` field in `config.json` → none. If there is an ID, every API request carries the `anthropic-workspace-id` header.
- **REQ-WS-2** MUST: only IDs matching `^wrkspc_[A-Za-z0-9]+$` are accepted; otherwise an error naming the source, code 2, without calling the API.
- **REQ-WS-3** MUST: if the API demands `anthropic-workspace-id` on a regular query, the error message suggests `cmdhlp --setup` or `CMDHLP_WORKSPACE_ID`.
- **REQ-WS-4** MUST: `--status` shows the workspace and its source, if one is set.

## API access (API)

- **REQ-API-1** MUST: requests go to `https://api.anthropic.com` with the headers `x-api-key`, `anthropic-version: 2026-10-21`, `content-type: application/json` and, if set, `anthropic-workspace-id` (REQ-WS-1); timeout 60 s.
- **REQ-API-2** MUST: API and network errors produce one clear message in stderr (for 401/403 with a hint about `cmdhlp --setup`), code 1; the error text is taken from the response's `error.message` when present.
- **REQ-API-3** MUST: the query is sent as `POST /v1/messages` with the fields `model`, `max_tokens` (1024), `system`, `messages` and `output_config: {"effort": "low"}` (short, fast answer). The fields `temperature`/`top_p`/`top_k` and `thinking` are not sent.
- **REQ-API-4** MUST: stdout gets the concatenated text blocks of the response, trimmed, with a trailing newline; if the model still wrapped the answer in a Markdown code block, the fence lines are removed.
- **REQ-API-5** MUST: on `stop_reason: "refusal"` stdout is empty, stderr gets a message that the model declined, code 1.
- **REQ-API-6** MUST: on `stop_reason: "max_tokens"` the received text is printed, stderr gets a warning that the answer was cut off, code 0.
- **REQ-API-7** MUST: a response without text is an error, code 1.

## History and continuation (HIST)

- **REQ-HIST-1** MUST: after a successful answer (code 0) the exchange is saved to `~/.cache/cmdhlp/last.json` as `{"model": …, "messages": [...]}`. Without `-c` the file holds only the latest query/answer pair.
- **REQ-HIST-2** MUST: with `-c/--continue` the saved messages are sent, followed by the new query; after the answer the history is the previous messages plus the new pair, trimmed to the last 5 pairs.
- **REQ-HIST-3** MUST: `-c` without history (no file or a broken one) prints a warning to stderr and runs the query as a new one.
- **REQ-HIST-4** MUST: the history directory is created with mode 0700 and the file with 0600; writing is atomic (temporary file + rename).
- **REQ-HIST-5** MUST: the history does not change on an error, a model refusal or `--show-prompt` (with `-c`, `--show-prompt` shows the history in the request body).
- **REQ-HIST-6** MUST: `cmdhlp --clear` deletes the history file; code 0.
- **REQ-HIST-7** MUST: the history stores only queries, model answers and the model name, without the system context or the key.

## Interface language (UI)

- **REQ-UI-1** MUST: all text in the repository (`cmdhlp.py`, `install.sh`, `README.md`, `SPEC.md`, `CLAUDE.md`, `tests/`) is in English: messages, input prompts, `--help`, code comments and docstrings, documentation.

## Install and documentation (INSTALL, DOC)

- **REQ-INSTALL-1** MUST: `./install.sh` makes `cmdhlp.py` executable and creates the symlink `~/.local/bin/cmdhlp` (the directory can be overridden with `CMDHLP_BIN_DIR`) to the absolute path of `cmdhlp.py`. Running it again changes nothing. An existing foreign file or symlink is not overwritten (code 1). If the directory is not in `PATH`, a hint is printed; at the end there is a hint about `rehash` for zsh completion.
- **REQ-INSTALL-2** MUST: `./install.sh --uninstall` removes the symlink only if it points to this `cmdhlp.py`.
- **REQ-DOC-1** MUST: `README.md` describes installation, key setup, usage and flags, quoting/`noglob` for zsh, and exactly what is sent to the API.
- **REQ-DOC-2** MUST: the repository is licensed under MIT: a `LICENSE` file with the MIT text, and `README.md` names the license.

## Privacy and security (PRIV)

- **REQ-PRIV-1** MUST NOT: the utility never runs the suggested commands, it only prints them.
- **REQ-PRIV-2** MUST: the LLM receives only the system prompt (with the REQ-CTX context) and the user's queries with the model's previous answers.
- **REQ-PRIV-3** MUST: the only external process the utility runs is `/usr/bin/security` (REQ-KEY-2/3), and the only network destination is the API (REQ-API-1).

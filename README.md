# cmdhlp

A command-line helper: describe a task in plain words and get a ready-to-paste shell command from Claude.

```
$ cmdhlp find files with name '*.png'
find . -name "*.png"

$ cmdhlp -c only older than 7 days
find . -name "*.png" -mtime +7
```

Requirements: macOS, Python 3 (no third-party packages), an Anthropic API key. The behavior is specified in [SPEC.md](SPEC.md).

## Install

```sh
./install.sh          # symlink ~/.local/bin/cmdhlp -> cmdhlp.py
rehash                # zsh: let tab completion find the new command
cmdhlp --setup        # key to Keychain + model choice
```

Uninstall: `./install.sh --uninstall` and `cmdhlp --forget-key`.

### zsh and `*`, `?`

zsh expands `*.png` before the command runs and fails with `no matches found` when nothing matches. Either quote the query or add this to `~/.zshrc`:

```sh
alias cmdhlp='noglob cmdhlp'
```

## API key

- Create a key in Claude Console (Settings → API keys).
- `cmdhlp --setup` checks the key against the API and stores it in the login Keychain (service `cmdhlp`, account `anthropic-api-key`). The key is typed without echo and never appears in process arguments or shell history.
- `ANTHROPIC_API_KEY`, when set, takes precedence over Keychain.
- A key that covers the whole organization needs a workspace ID (`wrkspc_…`): `--setup` asks for it and stores it in `~/.config/cmdhlp/config.json`; for a single run you can set `CMDHLP_WORKSPACE_ID`. A key created inside one workspace needs no ID, which is simpler.
- `cmdhlp --status` shows where the key comes from (masked), the model and the workspace.
- On the first run without a key in a terminal, cmdhlp offers to run the setup.

## Usage

```
cmdhlp [flags] query…
echo "query" | cmdhlp
cmdhlp                      # asks for the query interactively
```

Flags go **before** the query: everything from the first query word on is the query (`cmdhlp ls -la` asks about `ls -la`).

| Flag | What it does |
|---|---|
| `-c`, `--continue` | continue the previous request (up to the last 5 exchanges) |
| `-m`, `--model M` | model for this run only |
| `--show-prompt` | print the API request JSON without sending it |
| `--setup` | store the key and choose a model |
| `--select-model` | choose the default model from the list (uses the stored key) |
| `--status` | key source, model and workspace |
| `--forget-key` | delete the key from Keychain |
| `--clear` | delete the history |

Model: `-m` → `CMDHLP_MODEL` → `~/.config/cmdhlp/config.json` → `claude-haiku-5-5`.

## Privacy

- Only your query, previous queries and answers (with `-c`) and a system prompt with the OS, CPU architecture and shell name are sent to the API. The current directory, user name, files and shell history are not sent; check with `--show-prompt`.
- cmdhlp never runs the suggested commands, it only prints them. The only external program it runs is `/usr/bin/security`, to access Keychain.
- The last exchange is kept in `~/.cache/cmdhlp/last.json` (mode 0600); delete it with `cmdhlp --clear`.

## Development

```sh
python3 -m unittest -v
```

The process is described in [CLAUDE.md](CLAUDE.md): spec first, then tests and code, all in one commit.

## License

[MIT](LICENSE)

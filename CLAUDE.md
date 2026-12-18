# cmdhlp — working rules

The project follows spec-driven development.

- `SPEC.md` is the source of truth. Every requirement has an ID (`REQ-<AREA>-<N>`) and a MUST/SHOULD statement.
- Order of any change: edit `SPEC.md` → tests for new/changed requirements → code → `python3 -m unittest -v`.
- Code and tests reference requirement IDs (docstring or a `# REQ-...` comment).
- No code without a requirement in the spec. If code and spec disagree, fix one of them in the same commit.
- One commit = spec change + code + tests together. The commit message lists the affected REQ IDs.
- IDs of removed requirements are not reused: mark them "(removed)".

Technical constraints:

- Python 3, standard library only.
- All text in the repository (sources, tests, `README.md`, `SPEC.md`, this file) is in English (REQ-UI-1).
- Automated tests never touch the network, the real Keychain or the home directory: HTTP, `security` and paths are faked.

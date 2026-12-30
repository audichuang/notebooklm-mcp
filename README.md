# notebooklm-mcp

Thin self-built MCP server over `notebooklm-py>=0.8.7,<0.9` for NotebookLM automation: notebooks, sources, zh_Hant-first audio overview, source-grounded chat, deterministic episodic podcast seasons, per-episode attachments, and RSS publishing.

## Requirements

- Python 3.12 only. (The `inspect.signature` bug that 3.14 used to trigger was fixed upstream in
  `notebooklm-py` 0.8.2; 3.13+ is still unverified on our side, so the `<3.13` cap stays.)
- `uv`
- Doppler CLI with project `notebooklm`, config `dev`, and `NOTEBOOKLM_AUTH_JSON`

## Development install

```bash
uv venv --python 3.12
uv sync
uv run pytest -q
```

## Tool install

```bash
uv tool install --python 3.12 --force --reinstall "git+https://github.com/audichuang/notebooklm-mcp.git@latest"
```

`latest` is a moving pointer to the newest `vMAJOR.MINOR.PATCH` release (CI
updates it when a version tag is pushed). Roll back with an immutable
`@vX.Y.Z`. Do not install `@master`.
Keep `--reinstall`: with `--force` alone uv keeps the dependency versions already in
the tool venv, so the package upgrades while its dependencies stay stale.

The install exposes `nblm-mcp` and `notebooklm-cover` on PATH.

> **The server command is `nblm-mcp`, not `notebooklm-mcp`.** Since 0.8.0 the
> `notebooklm-py` dependency ships its own `notebooklm-mcp` console script, and in a
> shared tool venv the last writer wins — a fresh `uv tool install` gave upstream's
> (which then crashes on a missing `fastmcp`) 3 times out of 3. Renaming ours is the
> only way the installed command is deterministically correct.

## Run the MCP server

```bash
nblm-mcp --via doppler run -p notebooklm -c prd --
```

In stdio mode only a ~2 MiB waiter stays resident while idle. The full server (and Doppler, via the
`--via` prefix) starts on the first tool call and is stopped after 10 idle minutes.

HTTP mode, loopback only:

```bash
doppler run -p notebooklm -c prd -- nblm-mcp --transport streamable-http --host 127.0.0.1 --port 8484
```

⚠️ `streamable-http` / `sse` carry **no authentication** — never bind a non-loopback host
(`0.0.0.0` or a LAN IP); the server now refuses that startup by default. Existing remote
deployments must explicitly accept the risk with `--allow-insecure-remote`; anything on the
same network segment could then drive the account.

## Auth refresh

On a GUI machine:

```bash
uv sync --extra login
uv run playwright install chromium
uv run notebooklm login
bash scripts/sync-auth.sh
```

測試帳號先建立獨立 profile，再登入並同步到 `stg`：

```bash
uv run notebooklm profile create test
uv run notebooklm -p test login
bash scripts/sync-auth.sh --profile test --config stg
```

Headless machines consume the synced Doppler secret and do not run `notebooklm login`.
The MCP server disables NotebookLM SDK cookie keepalive/RotateCookies when
`NOTEBOOKLM_AUTH_JSON` is present, because that inline secret is read-only and
shared across machines.

## Local smoke

```bash
timeout 60 doppler run -p notebooklm -c prd -- \
  ~/.local/share/uv/tools/notebooklm-mcp/bin/python -P -m notebooklm_mcp.server < /dev/null
```

Expected: no traceback and no auth error. Stdio may exit when stdin closes. (`nblm-mcp` itself does not
touch credentials until a tool is called, so it cannot be used for this check.)

## Cover CLI

Generate a show cover:

```bash
notebooklm-cover --show --output cover.jpg --show-name Audicast --tagline "NotebookLM podcast" --byline audichuang
```

Generate per-episode covers from `series_manifest.json` and write absolute `cover_path` values back into the manifest:

```bash
notebooklm-cover --manifest series_manifest.json --show-name "節目名" --tag "~/.claude/" --byline audichuang --output-dir covers
```

## Tests

```bash
uv run pytest -q
```

Tests are offline and use mock clients.

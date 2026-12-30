# NotebookLM MCP Setup

Install the tagged MCP package on each machine first:

```bash
uv tool install --python 3.12 --force --reinstall "git+https://github.com/audichuang/notebooklm-mcp.git@latest"
```

`latest` is a moving pointer to the newest `vMAJOR.MINOR.PATCH` release. Roll
back with `@vX.Y.Z`. Keep `--reinstall`: `--force` alone keeps the dependency
versions already in the tool venv. If the metadata version is still stale,
`uv cache clean notebooklm-mcp` and run the install again.

Register the MCP server with Claude Code using stdio transport and Doppler auth injection.
NOTE: on Claude CLI 2.1.201 the `claude mcp add … -- …` form treats everything after `--` as a
prompt and does NOT register — use `add-json`:

```bash
claude mcp add-json notebooklm -s local \
  '{"command":"nblm-mcp","args":["--via","doppler","run","-p","notebooklm","-c","dev","--"],"timeout":10800000}'
```

Project `.mcp.json` entries should use the same zero-path command:

```json
{
  "mcpServers": {
    "notebooklm": {
      "command": "nblm-mcp",
      "args": ["--via", "doppler", "run", "-p", "notebooklm", "-c", "dev", "--"],
      "timeout": 10800000
    }
  }
}
```

`timeout`(毫秒)是這個 server 每次工具呼叫的上限,也是 idle 中止的下限:不送進度的 stdio 呼叫
在 Claude Code 預設 30 分鐘就被中止,而 `podcast_series` 一次連跑多集。別改用 `MCP_TOOL_TIMEOUT`,
它會作用在所有 server,設短反而把預設約 28 小時的硬上限縮短(Claude Code 2.1.325 實測)。

只註冊在會用到的專案(`-s local` 或該專案的 `.mcp.json`),不要用 user scope:每個 session 都會起一組。

`nblm-mcp` 平常只留約 2 MiB 的等待程序;第一次呼叫工具才用 `--via` 的前綴啟動完整 server(要登入 pool
裡每個帳號,約多等數秒),閒置 10 分鐘後回收。舊寫法 `doppler run … -- nblm-mcp --transport stdio` 仍可用,
但 doppler 自己會常駐,閒置多約 13 MiB。認證錯誤因此在**第一次呼叫工具時**才出現,不是連線時。

Each VM runs its own local MCP server process. Doppler injects the same
`NOTEBOOKLM_AUTH_JSON` value into each process, and the MCP server disables SDK
RotateCookies/keepalive for that inline read-only auth source.

For HTTP transport:

```bash
doppler run -p notebooklm -c prd -- \
  nblm-mcp --transport streamable-http --host 127.0.0.1 --port 8484
```

HTTP/SSE transport 本身沒有認證，server 預設拒絕綁定非 loopback host。只有在前方已有
可信任的認證與網路邊界時，才明確加上 `--allow-insecure-remote`；不要直接把服務暴露到公網。

When auth expires, refresh on a GUI machine and sync the storage state back to Doppler:

```bash
uv run notebooklm login
bash scripts/sync-auth.sh --config prd
```

Live server boot smoke test:

```bash
timeout 60 doppler run -p notebooklm -c prd -- \
  ~/.local/share/uv/tools/notebooklm-mcp/bin/python -P -m notebooklm_mcp.server < /dev/null
```

Expected: no traceback or auth error. Depending on stdin behavior, the command may exit cleanly or be stopped by `timeout`.

"""ZZ-TEST 清理:MCP 沒有刪 notebook / artifact 的工具,走 SDK。

在工作區目錄、doppler -c stg 底下跑(<repo> = 這輪受測的 repo 或 worktree):
  doppler run -p notebooklm -c stg -- uv run --project <repo> --no-sync python -P \
      tools/nblm-admin.py delete-notebook <notebook_id> [--slot N]
  ... tools/nblm-admin.py delete-artifact <notebook_id> <artifact_id> [--slot N]
--slot 預設 1(NOTEBOOKLM_AUTH_JSON);N>=2 讀 NOTEBOOKLM_AUTH_JSON_<N>。要用 notebook 的 owner 槽位。
只動標題含 "ZZ-TEST" 的 notebook。
"""

import argparse
import asyncio
import os
import tempfile

from notebooklm import NotebookLMClient

from notebooklm_mcp import app


async def main(args: argparse.Namespace) -> None:
    env = "NOTEBOOKLM_AUTH_JSON" if args.slot == 1 else f"NOTEBOOKLM_AUTH_JSON_{args.slot}"
    # 套 server 同一組 env 覆寫(關 keepalive poke 等),免得本 process 重鑄共用 cookie。
    for k, v in app._INLINE_AUTH_ENV_OVERRIDES.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "s.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write(os.environ[env])
        os.chmod(path, 0o600)
        async with NotebookLMClient.from_storage(
            path=path, allow_headless=False, backend="web"
        ) as c:
            title = (await c.notebooks.get(args.notebook_id)).title or ""
            if "ZZ-TEST" not in title:
                raise SystemExit(f"拒絕:notebook 標題不含 ZZ-TEST:{title!r}")
            if args.cmd == "delete-notebook":
                await c.notebooks.delete(args.notebook_id)
                ids = [n.id for n in await c.notebooks.list()]
                print(
                    {
                        "deleted": args.notebook_id,
                        "title": title,
                        "still_listed": args.notebook_id in ids,
                    }
                )
            else:
                await c.artifacts.delete(args.notebook_id, args.artifact_id)
                ids = [a.id for a in await c.artifacts.list(args.notebook_id)]
                print({"deleted": args.artifact_id, "still_listed": args.artifact_id in ids})


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    nb = sub.add_parser("delete-notebook")
    nb.add_argument("notebook_id")
    art = sub.add_parser("delete-artifact")
    art.add_argument("notebook_id")
    art.add_argument("artifact_id")
    for p in (nb, art):
        p.add_argument("--slot", type=int, default=1)
    asyncio.run(main(ap.parse_args()))

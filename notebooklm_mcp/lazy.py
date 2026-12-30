"""`nblm-mcp` 的 stdio 入口:閒置時只留這個 stdlib-only 小程序,用到工具才啟動真正的 server。

host 會替**每個** session 起一個 stdio server,多數從頭到尾沒呼叫過工具;完整 server 光啟動就要
載入 mcp / pydantic / notebooklm-py 並登入 pool 裡每個帳號。所以這裡只做三件事:

- 握手與各種 list 由一次性的子程序(真的 FastMCP app、不跑 lifespan、不需憑證)回答後記住。
- 其他請求才啟動後端;重放一次 initialize,之後逐行原樣轉送。
- 沒有進行中請求且閒置 `IDLE_SECONDS` 就關掉後端的 stdin。**一定走 EOF、不送 signal**:
  SIGTERM 不會展開 lifespan,會把憑證目錄留在 $TMPDIR(見 app.py)。
- 連後端都沒有時,Python 直譯器本身(約 9 MiB)也不留:`doze` 把自己 exec 成只等 stdin 可讀的 perl
  (約 1.6 MiB),有輸入再 exec 回來。同一個 PID、同一組 pipe,host 看不出差別。

**讀取刻意是單執行緒 + os.read**:exec 會丟掉所有已讀進記憶體的資料,用執行緒或 buffered reader 讀
stdin,就可能有一行請求剛好被讀走、隨 exec 消失。

後端中途死掉**絕不自動重送**(遠端可能已受理,ADR-0001),只回報錯誤。
本模組不得 import 套件內其他模組或第三方套件,否則省下的記憶體會悄悄長回來。
"""

import json
import os
import select
import subprocess
import sys

# 不可小於 runtime._COOLDOWN_SECONDS:冷卻表只活在後端記憶體,提早回收 = 馬上重試剛被拒的帳號。
IDLE_SECONDS = 600.0
# 握手是一小串連續請求,等它靜下來再換身,免得來回 exec。
DOZE_SECONDS = 5.0
_PERL = "/usr/bin/perl"
_WAIT_THEN_EXEC = "vec(my $r,0,1)=1; select($r,undef,undef,undef); exec {$ARGV[0]} @ARGV; die $!"
_RESUME_ENV = "NBLM_LAZY_INITIALIZE"

# -P:別讓 host 的 cwd 進 sys.path(在 repo 目錄下會載到 repo 副本而不是實裝版)。
BACKEND = [sys.executable, "-P", "-m", "notebooklm_mcp.server"]
_CATALOG = [
    sys.executable,
    "-P",
    "-c",
    "from notebooklm_mcp.app import serve_catalog; serve_catalog()",
]
_LISTS = ("tools/list", "prompts/list", "resources/list", "resources/templates/list")
_HANDSHAKE_ID = "nblm-lazy-initialize"
_INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}


def _encode(message):
    return json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"


def _popen(command):
    return subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)


def doze(initialize):
    """把本 process 換成等 stdin 的 perl;醒來重跑 `main`。成功就不返回,失敗(沒有 perl)才返回。"""
    resume = [sys.executable, "-P", "-m", "notebooklm_mcp.lazy", *sys.argv[1:]]
    env = {**os.environ, _RESUME_ENV: json.dumps(initialize)}
    try:
        os.execve(_PERL, [_PERL, "-e", _WAIT_THEN_EXEC, *resume], env)
    except OSError:
        return


class Relay:
    def __init__(self, command, stdin, stdout, idle=IDLE_SECONDS, doze=None, initialize=None):
        self.command, self.stdin, self.stdout, self.idle = command, stdin, stdout, idle
        self.doze, self.initialize = doze, initialize
        self.catalog = {}
        self.backend = None
        self.ready = False
        self.pending = set()
        self.partial = {}  # 讀取中的來源(stdin 或後端 process)→ 還沒湊成一行的尾巴

    def _reply(self, request_id, **body):
        self._emit(_encode({"jsonrpc": "2.0", "id": request_id, **body}))

    def _fail(self, request_id, message):
        self._reply(request_id, error={"code": -32603, "message": message})

    def _emit(self, line):
        self.stdout.write(line)
        self.stdout.flush()

    def _load_catalog(self, initialize):
        self.initialize = initialize
        requests = [{**initialize, "id": "initialize"}, _INITIALIZED]
        requests += [{"jsonrpc": "2.0", "id": method, "method": method} for method in _LISTS]
        with _popen(_CATALOG) as process:
            process.stdin.write(b"".join(map(_encode, requests)))
            process.stdin.flush()
            # 收齊才關 stdin:server 一讀到 EOF 就取消還在處理的請求。
            while len(self.catalog) < len(_LISTS) + 1 and (line := process.stdout.readline()):
                message = json.loads(line)
                body = {key: message[key] for key in ("result", "error") if key in message}
                self.catalog[message["id"]] = body

    def _start(self):
        self.backend = _popen(self.command)
        self.ready = False
        self.partial[self.backend] = b""
        self._send(_encode({**self.initialize, "id": _HANDSHAKE_ID}) + _encode(_INITIALIZED))

    def _send(self, data):
        try:
            self.backend.stdin.write(data)
            self.backend.stdin.flush()
        except OSError:
            pass  # 後端剛死:它的 stdout EOF 會走 _backend_exited,由那裡回報 pending

    def _stop(self):
        backend, self.backend = self.backend, None
        try:
            backend.stdin.close()
        except OSError:
            pass
        return backend

    def handle_client(self, message, line=None):
        method, request_id = message.get("method"), message.get("id")
        if method == "initialize":
            self._load_catalog(message)
        if method in _LISTS and not self.catalog:  # 剛從 doze 醒來
            self._load_catalog(self.initialize)
        if method in self.catalog:
            self._reply(request_id, **self.catalog[method])
            return
        if method == "ping":
            self._reply(request_id, result={})
            return
        is_request = method is not None and request_id is not None
        if self.backend is None:
            if not is_request:
                return
            try:
                self._start()
            except OSError as exc:
                self.backend = None
                self._fail(request_id, f"NotebookLM 後端啟動失敗,這次呼叫沒有送出:{exc}")
                return
        elif method == "notifications/initialized":
            return
        if is_request:
            self.pending.add(request_id)
        self._send(line or _encode(message))

    def _handle_backend(self, message, line):
        if "method" not in message:
            if message.get("id") == _HANDSHAKE_ID:
                self.ready = True
                return
            self.pending.discard(message.get("id"))
        self._emit(line)

    def _backend_exited(self, code):
        self._stop()
        if self.ready:
            reason = (
                f"NotebookLM 後端中途結束(exit {code}),這次呼叫的結果不明:"
                "遠端可能已受理,先查現況再決定要不要重送。"
            )
        else:
            reason = (
                f"NotebookLM 後端啟動失敗(exit {code}),這次呼叫沒有送出。"
                "原因在 MCP server 的 stderr log(常見:憑證過期、Doppler 沒登入);修好後直接重呼即可。"
            )
        for request_id in self.pending:
            self._fail(request_id, reason)
        self.pending.clear()

    def _timeout(self):
        if self.pending:
            return None
        if self.backend is not None:
            return self.idle
        # 舊後端還沒收屍就 exec,它會變成 zombie;等它的 EOF。
        dozable = (
            self.doze and self.initialize and list(self.partial.items()) == [(self.stdin, b"")]
        )
        return DOZE_SECONDS if dozable else None

    def _on_idle(self):
        if self.backend is not None:
            self._stop()
            return
        self.doze(self.initialize)
        self.doze = None  # 換不了身就維持現狀,別每 5 秒再試

    def _dispatch(self, source, line):
        try:
            message = json.loads(line)
        except ValueError:
            message = None
        if not isinstance(message, dict):
            print("nblm-mcp: 略過一行不是 JSON-RPC 的輸入", file=sys.stderr)
        elif source is self.stdin:
            self.handle_client(message, line)
        elif source is self.backend:
            self._handle_backend(message, line)

    def _read(self, source):
        """讀一次;False = client 已關閉 stdin。"""
        stream = source if source is self.stdin else source.stdout
        chunk = os.read(stream.fileno(), 1 << 16)
        if chunk:
            *lines, self.partial[source] = (self.partial[source] + chunk).split(b"\n")
            for line in lines:
                self._dispatch(source, line + b"\n")
            return True
        del self.partial[source]
        stream.close()
        if source is self.stdin:
            return False
        code = source.wait()
        if source is self.backend:
            self._backend_exited(code)
        return True

    def run(self):
        self.partial[self.stdin] = b""
        try:
            while True:
                streams = {s if s is self.stdin else s.stdout: s for s in self.partial}
                readable, _, _ = select.select(list(streams), [], [], self._timeout())
                if not readable:
                    self._on_idle()
                for stream in readable:
                    if not self._read(streams[stream]):
                        return
        finally:
            if self.backend is not None:
                backend = self._stop()
                try:
                    backend.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass  # 已收到 EOF,會自己收尾;別為了等它卡住 host 關閉
                backend.stdout.close()


def main():
    args = sys.argv[1:]
    prefix = []
    if "--via" in args:
        split = args.index("--via")
        args, prefix = args[:split], args[split + 1 :]
    if args not in ([], ["--transport", "stdio"], ["--transport=stdio"]):
        from .app import main as full_server

        full_server()
        return
    # pop:別漏給後端。有值 = 從 doze 醒來,握手早就做過了。
    initialize = json.loads(os.environ.pop(_RESUME_ENV, "null"))
    Relay(
        prefix + BACKEND, sys.stdin.buffer, sys.stdout.buffer, doze=doze, initialize=initialize
    ).run()


if __name__ == "__main__":
    main()

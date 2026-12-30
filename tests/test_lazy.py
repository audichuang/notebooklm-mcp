"""`nblm-mcp` 的 stdio 門面:閒置時不載入 SDK、不碰憑證,用到工具才啟動後端(見 lazy.py)。"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time

import pytest

from notebooklm_mcp import app, lazy

# 假後端:每次啟動往 log 寫一行 start,stdin EOF 後寫 exit。
_BACKEND = """
import json, os, sys, time
log = open(sys.argv[1], "a", buffering=1)
print("start", file=log)
if len(sys.argv) > 2 and sys.argv[2] == "refuse":
    sys.exit(3)
if len(sys.argv) > 2 and sys.argv[2] == "die-in-handshake":
    time.sleep(0.5)
    print("early" if b"tools/call" in os.read(0, 1 << 20) else "held", file=log)
    sys.exit(3)
mode = sys.argv[2] if len(sys.argv) > 2 else ""
for line in iter(sys.stdin.readline, ""):
    m = json.loads(line)
    if mode == "ask" and m.get("method") == "initialize":
        print('{"jsonrpc": "2.0", "id": "srv1", "method": "ping"}', flush=True)
        assert json.loads(sys.stdin.readline())["id"] == "srv1"
    if "id" not in m:
        print(m["method"], file=log)
        continue
    if m["method"] == "tools/call":
        name = m["params"]["name"]
        if name == "die":
            os._exit(4)
        if name == "slow":
            time.sleep(1.2)
    result = {"pid": os.getpid()}
    if m.get("params", {}).get("name") == "big":
        result["pad"] = "x" * (1 << 20)
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": result}), flush=True)
if mode == "linger":
    os.close(1)
    time.sleep(12)
print("exit", file=log)
"""


class Client:
    def __init__(self, tmp_path, *extra, idle=60.0):
        script = tmp_path / "backend.py"
        script.write_text(_BACKEND)
        self.log = tmp_path / "log"
        self.log.touch()
        in_r, self._in = os.pipe()
        out_r, out_w = os.pipe()
        self._messages: queue.Queue = queue.Queue()
        self.reading = threading.Event()
        self.reading.set()
        # 寫入放背景:門面卡死時要在 receive() 逾時失敗,不是連測試一起卡住
        self._outgoing: queue.Queue = queue.Queue()
        self._writer = threading.Thread(target=self._write, daemon=True)
        self._writer.start()
        self._out = os.fdopen(out_w, "wb")
        relay = lazy.Relay(
            [sys.executable, str(script), str(self.log), *extra],
            os.fdopen(in_r, "rb"),
            self._out,
            idle=idle,
        )
        self.thread = threading.Thread(target=relay.run, daemon=True)
        self.thread.start()
        self._reader = threading.Thread(target=self._read, args=(out_r,), daemon=True)
        self._reader.start()

    def _write(self):
        with os.fdopen(self._in, "wb", buffering=0) as stream:
            while data := self._outgoing.get():
                while data:
                    data = data[stream.write(data) :]

    def _read(self, fd):
        with os.fdopen(fd, "rb") as stream:
            while True:
                if not stream.peek(1):  # 等到有資料再看 host 是不是「還沒開始讀」
                    return
                self.reading.wait()
                if not (line := stream.readline()):
                    return
                self._messages.put(json.loads(line))

    def send(self, method, id=None, **params):
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if id is not None:
            message["id"] = id
        self._outgoing.put(json.dumps(message).encode() + b"\n")

    def receive(self):
        return self._messages.get(timeout=20)

    def request(self, method, id, **params):
        self.send(method, id, **params)
        reply = self.receive()
        assert reply["id"] == id
        return reply

    def initialize(self):
        reply = self.request(
            "initialize",
            0,
            protocolVersion="2025-06-18",
            capabilities={},
            clientInfo={"name": "t", "version": "0"},
        )
        self.send("notifications/initialized")
        return reply

    def events(self):
        return self.log.read_text().split()

    def wait_for(self, event, count=1):
        deadline = time.monotonic() + 20
        while self.events().count(event) < count:
            assert time.monotonic() < deadline, self.events()
            time.sleep(0.02)

    def close(self):
        self._outgoing.put(b"")
        self._writer.join(20)
        self.thread.join(20)
        assert not self.thread.is_alive()
        self._out.close()
        self._reader.join(20)


async def test_handshake_and_tool_list_are_the_real_ones_without_starting_the_backend(tmp_path):
    client = Client(tmp_path)
    handshake = client.initialize()["result"]
    tools = client.request("tools/list", 1)["result"]["tools"]
    assert client.request("ping", 2)["result"] == {}
    client.close()

    assert handshake["instructions"] == app.mcp.instructions
    assert handshake["protocolVersion"] == "2025-06-18"
    expected = await app.mcp.list_tools()
    assert tools == [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in expected]
    assert client.events() == []


def test_first_call_starts_one_backend_and_later_calls_reuse_it(tmp_path):
    client = Client(tmp_path)
    client.initialize()
    first = client.request("tools/call", 1, name="x")
    second = client.request("tools/call", 2, name="x")
    client.close()

    assert first["result"]["pid"] == second["result"]["pid"]
    # 後端自己的 initialize 回應不能漏給 client;關閉走 stdin EOF(唯一會清掉憑證目錄的路)。
    assert client.events() == ["start", "notifications/initialized", "exit"]


def test_idle_backend_is_reclaimed_and_the_next_call_starts_a_new_one(tmp_path):
    client = Client(tmp_path, idle=0.3)
    client.initialize()
    first = client.request("tools/call", 1, name="x")
    client.wait_for("exit")
    second = client.request("tools/call", 2, name="x")
    client.close()

    assert first["result"]["pid"] != second["result"]["pid"]


def test_a_call_longer_than_the_idle_window_is_not_interrupted(tmp_path):
    client = Client(tmp_path, idle=0.3)
    client.initialize()
    assert "result" in client.request("tools/call", 1, name="slow")
    client.close()
    assert client.events().count("start") == 1


def test_backend_dying_mid_call_reports_unknown_outcome_and_does_not_resend(tmp_path):
    client = Client(tmp_path)
    client.initialize()
    client.request("tools/call", 1, name="x")
    reply = client.request("tools/call", 2, name="die")
    assert "結果不明" in reply["error"]["message"]
    assert client.events().count("start") == 1
    assert "result" in client.request("tools/call", 3, name="x")
    client.close()


def test_backend_that_cannot_start_says_the_call_was_not_sent(tmp_path):
    client = Client(tmp_path, "refuse")
    client.initialize()
    reply = client.request("tools/call", 1, name="x")
    client.close()
    assert "沒有送出" in reply["error"]["message"]


def test_calls_wait_for_the_handshake_so_not_sent_is_true(tmp_path):
    client = Client(tmp_path, "die-in-handshake")
    client.initialize()
    reply = client.request("tools/call", 1, name="x")
    client.close()
    assert "沒有送出" in reply["error"]["message"]
    assert client.events() == ["start", "held"]


def test_large_messages_in_both_directions_do_not_deadlock(tmp_path):
    client = Client(tmp_path)
    client.initialize()
    client.request("tools/call", 1, name="x")
    for id in range(2, 8):
        client.send("tools/call", id, name="big", text="y" * 500_000)
    assert [client.receive()["id"] for _ in range(2, 8)] == list(range(2, 8))
    client.close()


def test_host_leaving_mid_response_still_lets_the_backend_clean_up(tmp_path):
    client = Client(tmp_path)
    client.initialize()
    client.request("tools/call", 1, name="x")
    client.send("tools/call", 2, name="big")
    client.close()
    assert client.events()[-1] == "exit"


def test_host_id_equal_to_the_internal_handshake_id_is_answered(tmp_path):
    client = Client(tmp_path)
    client.initialize()
    assert "result" in client.request("tools/call", lazy._HANDSHAKE_ID, name="x")
    client.close()


@pytest.mark.parametrize("output", ["", '{"jsonrpc": "2.0", "id": "init'])
def test_broken_catalog_only_fails_that_request(tmp_path, monkeypatch, output):
    client = Client(tmp_path)
    good = lazy._CATALOG
    monkeypatch.setattr(lazy, "_CATALOG", [sys.executable, "-c", f"print({output!r}, end='')"])
    reply = client.request("initialize", 0, protocolVersion="2025-06-18", capabilities={})
    assert "載入失敗" in reply["error"]["message"]
    assert client.events() == []
    monkeypatch.setattr(lazy, "_CATALOG", good)
    client.initialize()
    assert "result" in client.request("tools/call", 1, name="x")
    client.close()


def test_missing_launcher_executable_is_reported_not_raised(tmp_path):
    relay = lazy.Relay([str(tmp_path / "nope")], None, None)
    relay.handle_client({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {}})
    assert "沒有送出" in json.loads(relay.replies)["error"]["message"]


def test_host_that_writes_everything_before_reading_is_not_deadlocked(tmp_path):
    client = Client(tmp_path)
    client.initialize()
    client.reading.clear()
    client.send("tools/call", 1, name="big")
    client.send("tools/call", 2, name="big", text="y" * 500_000)
    client.send("tools/call", 3, name="big", text="y" * 500_000)
    client._outgoing.put(b"")  # 寫完就關 stdin,一個字都還沒讀
    client._writer.join(20)
    assert not client._writer.is_alive()
    client.wait_for("exit")
    client.reading.set()
    client.thread.join(20)
    client._out.close()
    client._reader.join(20)


# 刻意丟下還沒結束的後端,Popen 的 ResourceWarning 是預期的
@pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning")
def test_backend_that_closes_stdout_but_lingers_does_not_hold_up_shutdown(tmp_path):
    client = Client(tmp_path, "linger")
    client.initialize()
    client.request("tools/call", 1, name="x")
    started = time.monotonic()
    client.close()
    assert time.monotonic() - started < 8


def test_host_answers_reach_a_backend_that_asks_during_the_handshake(tmp_path):
    client = Client(tmp_path, "ask")
    client.initialize()
    client.send("tools/call", 1, name="x")
    assert client.receive()["id"] == "srv1"
    client._outgoing.put(b'{"jsonrpc":"2.0","id":"srv1","result":{}}\n')
    assert client.receive()["id"] == 1
    client.close()


def test_catalog_notifications_are_skipped(tmp_path, monkeypatch):
    note = 'print(\'{"jsonrpc": "2.0", "method": "notifications/message"}\', flush=True);'
    monkeypatch.setattr(lazy, "_CATALOG", [*lazy._CATALOG[:-1], note + lazy._CATALOG[-1]])
    client = Client(tmp_path)
    assert "result" in client.initialize()
    client.close()


def test_facade_does_not_import_the_sdk():
    heavy = "{'mcp', 'pydantic', 'notebooklm', 'httpx', 'asyncio', 'importlib.metadata'}"
    code = f"import sys, notebooklm_mcp.lazy; print(sorted({heavy} & set(sys.modules)))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_via_prefixes_the_backend_command(monkeypatch):
    seen = {}

    class Fake:
        def __init__(self, command, *_, **__):
            seen["command"] = command

        def run(self):
            pass

    monkeypatch.setattr(lazy, "Relay", Fake)
    monkeypatch.setattr(sys, "argv", ["nblm-mcp", "--via", "doppler", "run", "-c", "prd", "--"])
    lazy.main()
    assert seen["command"] == ["doppler", "run", "-c", "prd", "--", *lazy.BACKEND]
    monkeypatch.setattr(sys, "argv", ["nblm-mcp", "--transport", "stdio"])
    lazy.main()
    assert seen["command"] == lazy.BACKEND


@pytest.mark.parametrize("args", [["--help"], ["--transport", "sse"], ["--bogus"]])
def test_everything_but_plain_stdio_goes_to_the_full_server(monkeypatch, args):
    called = []
    monkeypatch.setattr(app, "main", lambda: called.append(True))
    monkeypatch.setattr(sys, "argv", ["nblm-mcp", *args])
    lazy.main()
    assert called == [True]


def test_unused_facade_becomes_a_tiny_waiter_and_wakes_on_the_same_pid(tmp_path):
    """真的 exec:沒在用時連 Python 都不留,醒來後不漏訊息、不必重新握手。"""
    script = tmp_path / "backend.py"
    script.write_text(_BACKEND)
    log = tmp_path / "log"
    code = "import notebooklm_mcp.lazy as z; z.DOZE_SECONDS = 0.2; z.main()"
    command = [sys.executable, "-c", code, "--via", sys.executable, str(script), str(log)]

    def is_dozing(pid):
        ps = subprocess.run(["ps", "-o", "args=", "-p", str(pid)], capture_output=True, text=True)
        return "perl" in ps.stdout.split(" -e ")[0]

    def wait_for_doze(pid):
        deadline = time.monotonic() + 20
        while not is_dozing(pid):
            assert time.monotonic() < deadline
            time.sleep(0.05)

    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:

        def request(id, method, **params):
            message = {"jsonrpc": "2.0", "id": id, "method": method, "params": params}
            process.stdin.write(json.dumps(message).encode() + b"\n")
            process.stdin.flush()
            reply = json.loads(process.stdout.readline())
            assert reply["id"] == id
            return reply["result"]

        info = {"name": "t", "version": "0"}
        request(0, "initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo=info)
        tools = request(1, "tools/list")
        wait_for_doze(process.pid)
        assert request(2, "tools/list") == tools  # 醒來的 process 沒有清單,要重建得一樣
        assert not log.exists()
        # 一次寫入兩行:exec 前後都不能掉任何一行
        call = {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "x"}}
        wait_for_doze(process.pid)
        process.stdin.write(b'{"jsonrpc":"2.0","id":3,"method":"ping"}\n')
        process.stdin.write(json.dumps(call).encode() + b"\n")
        process.stdin.flush()
        assert json.loads(process.stdout.readline())["id"] == 3
        assert "pid" in json.loads(process.stdout.readline())["result"]
        process.stdin.close()
        assert process.wait(20) == 0
    assert log.read_text().split() == ["start", "notifications/initialized", "exit"]


def test_without_perl_the_facade_just_keeps_running(monkeypatch):
    monkeypatch.setattr(lazy, "_PERL", "/nonexistent/perl")
    assert lazy.doze({"id": 0}) is None

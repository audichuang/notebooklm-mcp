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
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        print(m["method"], file=log)
        continue
    if m["method"] == "tools/call":
        name = m["params"]["name"]
        if name == "die":
            os._exit(4)
        if name == "slow":
            time.sleep(1.2)
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"pid": os.getpid()}}), flush=True)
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

    def _read(self, fd):
        with os.fdopen(fd, "rb") as stream:
            for line in stream:
                self._messages.put(json.loads(line))

    def send(self, method, id=None, **params):
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if id is not None:
            message["id"] = id
        os.write(self._in, json.dumps(message).encode() + b"\n")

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
        os.close(self._in)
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


def test_missing_launcher_executable_is_reported_not_raised(tmp_path):
    out_r, out_w = os.pipe()
    with os.fdopen(out_r, "rb") as reader, os.fdopen(out_w, "wb") as writer:
        relay = lazy.Relay([str(tmp_path / "nope")], None, writer)
        relay.handle_client({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {}})
        assert "沒有送出" in json.loads(reader.readline())["error"]["message"]


def test_facade_does_not_import_the_sdk():
    heavy = "{'mcp', 'pydantic', 'notebooklm', 'httpx', 'asyncio', 'importlib.metadata'}"
    code = f"import sys, notebooklm_mcp.lazy; print(sorted({heavy} & set(sys.modules)))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_via_prefixes_the_backend_command(monkeypatch):
    seen = {}

    class Fake:
        def __init__(self, command, *_):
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

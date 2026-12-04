"""多帳號 client pool(ADR-0010)。

家庭方案下有多個付費帳號,配額可以合起來用。Doppler 用同一個 config 注入
`NOTEBOOKLM_AUTH_JSON` + `_2`/`_3`…,lifespan 各建一個長駐 client。

**`get_client()` 的語意刻意不變**(「當前作用中的 client」),所以 46 個呼叫點
一行都不用改;pool 在 `runtime.py` 之上是隱形的。
"""

import json
import logging
import stat
from pathlib import Path

import pytest
from notebooklm._browser.headless_reauth import NOTEBOOKLM_HEADLESS_REAUTH_ENV
from notebooklm.auth import (
    NOTEBOOKLM_DISABLE_KEEPALIVE_POKE_ENV,
    NOTEBOOKLM_REFRESH_CMD_ENV,
    NOTEBOOKLM_REFRESH_CMD_MIDSESSION_ENV,
)
from notebooklm.exceptions import AuthError

from notebooklm_mcp import app, runtime


class _FakeClientCM:
    """一個槽位一個獨立物件 —— 「這通 RPC 打給哪個 client」才觀測得到。

    pool 測試長期以來每個槽位塞的是**同一個** fake,所以那一維在測試裡根本不存在
    (env 對不對看得到,實際發給誰看不到)。
    """

    def __init__(self, cred=None, path=None):
        self.cred = cred
        self.path = path
        self.closed = False
        self.email = None  # None ⇒ _account_label 退回 "#N"
        self.email_exc = None

    async def get_account_email(self):
        if self.email_exc is not None:
            raise self.email_exc
        return self.email

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True
        return False


@pytest.fixture(autouse=True)
def _clean_runtime():
    yield
    runtime.set_client(None)


def _cred(tag: str) -> str:
    """能通過 SDK cookie 驗證的最小 storage_state。

    多帳號路徑落檔前會用 SDK 自己的 `extract_cookies_from_storage` 驗一次
    (見 `app._write_credential_file`),所以測試憑證不能再是 `{"cookies":[1]}`。
    """
    return json.dumps(
        {
            "cookies": [
                {"name": n, "value": tag, "domain": ".google.com", "path": "/"}
                for n in ("SID", "__Secure-1PSIDTS", "OSID")
            ]
        }
    )


def _blank_psidts_cred() -> str:
    """必要 cookie 都「在」,但 `__Secure-1PSIDTS` 的值是空字串。

    真實 0.8.1 的 sanitizer 會在解析階段把空值 row 整列丟掉,所以缺 key 與空值對
    `extract_cookies_from_storage` 而言都是同一種 raise。這裡仍保留本地非空值檢查作
    backstop,擋繞過 sanitizer 的呼叫端與上游未來改回放行空值的情況;真正擋住過期或
    scope 錯 PSIDTS 觸發 heal 的承重牆是 rotation flock。
    """
    return json.dumps(
        {
            "cookies": [
                {"name": "SID", "value": "x", "domain": ".google.com", "path": "/"},
                {"name": "__Secure-1PSIDTS", "value": "", "domain": ".google.com", "path": "/"},
                {"name": "APISID", "value": "a", "domain": ".google.com", "path": "/"},
                {"name": "SAPISID", "value": "s", "domain": ".google.com", "path": "/"},
            ]
        }
    )


def _expired_psidts_cred() -> str:
    """必要 cookie 都非空,但 PSIDTS 的固定 expiry 已經在過去。"""
    return json.dumps(
        {
            "cookies": [
                {"name": "SID", "value": "x", "domain": ".google.com", "path": "/"},
                {
                    "name": "__Secure-1PSIDTS",
                    "value": "t",
                    "domain": ".google.com",
                    "path": "/",
                    "expires": 1,
                },
                {"name": "APISID", "value": "a", "domain": ".google.com", "path": "/"},
                {"name": "SAPISID", "value": "s", "domain": ".google.com", "path": "/"},
            ]
        }
    )


def _expired_unique_psidts_cred() -> str:
    """建立一份 PSIDTS 值可辨識的過期憑證,避免 warning 測試誤判短字串。"""
    storage_state = json.loads(_expired_psidts_cred())
    for cookie in storage_state["cookies"]:
        if cookie["name"] == "__Secure-1PSIDTS":
            cookie["value"] = "unique-secret-psidts-marker-should-not-leak"
    return json.dumps(storage_state)


def test_blank_value_is_rejected_even_if_upstream_stops_doing_it(monkeypatch):
    """本地非空值檢查目前零覆蓋——註解掉它,全套照樣可能全綠,因為真實 0.8.1 的
    sanitizer 已經在 `extract_cookies_from_storage` 那一關把空值攔下來。這條測試
    monkeypatch 掉上游函式、繞過 sanitizer,直接打中本地分支,鎖住它是 backstop
    這件事本身：上游哪天把預設行為改回「放行空值」,這裡不能跟著失守。
    """
    from notebooklm_mcp import _cookies

    monkeypatch.setattr(
        _cookies,
        "extract_cookies_from_storage",
        lambda _storage_state: {"SID": "", "__Secure-1PSIDTS": "t"},
    )
    with pytest.raises(ValueError, match=r"必要 cookie 缺少或值是空的:\['SID'\]"):
        _cookies.assert_usable_storage_state({"cookies": []})


def _strict_loader_accepts(cred: str, path: Path) -> bool:
    """SDK 真正開檔時走的那顆驗證器(recovery 的上游,不含 recovery 本身)。"""
    from notebooklm._auth.cookies import _build_httpx_cookies_from_storage_strict

    path.write_text(cred, encoding="utf-8")
    try:
        _build_httpx_cookies_from_storage_strict(path)
    except ValueError:
        return False
    return True


def _precheck_accepts(cred: str, path: Path) -> bool:
    """我們在落檔前那顆預驗證(`_write_credential_file` 的前半段)。"""
    try:
        app._write_credential_file(cred, path, 1)
    except RuntimeError:
        return False
    return True


def _fake_from_storage(built, emails=None):
    """`NotebookLMClient.from_storage` 的替身,記下每個 client 是用哪份憑證建的。

    多帳號走 `path=`(讀檔),單帳號走 env —— 兩條都折算成「憑證字串」,測試因此
    不必知道實作走了哪一條,只在意「這個 client 是誰」。
    """

    def fake(*args, path=None, **kwargs):
        assert kwargs.get("keepalive") is None
        cred = (
            Path(path).read_text(encoding="utf-8")
            if path
            else app.os.environ["NOTEBOOKLM_AUTH_JSON"]
        )
        client = _FakeClientCM(cred=cred, path=Path(path) if path else None)
        if emails is not None:
            client.email = emails[len(built)]
        built.append(client)
        return client

    return fake


def _fake_from_storage_no_env(built):
    """非 inline 模式的替身:既沒有 path 也沒有 env,client 只是存在。"""

    def fake(*args, **kwargs):
        built.append(_FakeClientCM())
        return built[-1]

    return fake


# --- runtime 的 pool 語意 ---------------------------------------------------


def test_single_client_keeps_legacy_semantics():
    c = _FakeClientCM()
    runtime.set_client(c)
    assert runtime.get_client() is c
    # 只有一個帳號時輪替沒有對象:回 None,呼叫端據此知道「不用再試了」。
    assert runtime.rotate_client() is None
    assert runtime.account_count() == 1


def test_set_client_none_clears_the_pool():
    runtime.set_client(_FakeClientCM())
    runtime.set_client(None)
    with pytest.raises(RuntimeError):
        runtime.get_client()
    assert runtime.account_count() == 0
    assert runtime.rotate_client() is None


def test_rotate_cycles_through_every_account_then_returns_none():
    a, b, c = _FakeClientCM("a"), _FakeClientCM("b"), _FakeClientCM("c")
    runtime.set_clients([("a@x", a), ("b@x", b), ("c@x", c)])

    assert runtime.get_client() is a
    assert runtime.active_account() == "a@x"

    assert runtime.rotate_client() == "b@x"
    assert runtime.get_client() is b
    assert runtime.rotate_client() == "c@x"
    assert runtime.get_client() is c

    # 繞完一圈就停:回 None 而不是回到 a。呼叫端(failover)要能分辨
    # 「還有沒試過的帳號」與「全部都拒絕了」——無限輪替會變成永遠重試。
    assert runtime.rotate_client() is None
    assert runtime.get_client() is c


def test_rotation_resets_when_the_pool_is_reinstalled():
    runtime.set_clients([("a@x", _FakeClientCM()), ("b@x", _FakeClientCM())])
    runtime.rotate_client()
    runtime.set_clients([("a@x", _FakeClientCM()), ("b@x", _FakeClientCM())])
    assert runtime.active_account() == "a@x"


def test_snapshot_takes_the_label_and_client_from_the_same_slot():
    """記帳點要的是「這兩個值屬於同一個槽位」,不是「各自都是最新的」。

    MCP 是並行的:`active_account()` 與 `get_client()` 分兩次讀,中間夾著 await,
    另一個工具呼叫在那個縫裡 rotate,manifest 就會記 A 而實際由 B 送出 ——
    ADR-0010 §Transparency 唯一的稽核憑據當場失真,而且事後查不出來
    (兩個帳號都成功,只是掛錯名)。
    """
    a, b = _FakeClientCM("a"), _FakeClientCM("b")
    runtime.set_clients([("a@x", a), ("b@x", b)])

    label, client = runtime.snapshot()
    assert (label, client) == ("a@x", a)

    # 拿到之後才 rotate:呼叫端手上的 client 不受影響,記下的 label 仍然對應它。
    runtime.rotate_client()
    assert client is a
    assert runtime.snapshot() == ("b@x", b)


def test_snapshot_without_a_pool_raises_like_get_client():
    runtime.set_client(None)
    with pytest.raises(RuntimeError):
        runtime.snapshot()


# --- lifespan 的憑證掃描 ----------------------------------------------------


async def test_lifespan_builds_one_client_per_credential(monkeypatch):
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", _cred("1"))
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_2", _cred("2"))
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_3", _cred("3"))
    built = []
    monkeypatch.setattr(app.NotebookLMClient, "from_storage", _fake_from_storage(built))

    async with app._lifespan(app.mcp):
        assert runtime.account_count() == 3
        assert runtime.get_client() is built[0]

    # 每份憑證都真的被拿去建過 client。
    assert [c.cred for c in built] == [_cred("1"), _cred("2"), _cred("3")]


async def test_each_pooled_client_carries_its_own_credential_file(monkeypatch):
    """身分跟著 client 走,**不是**跟著 process 全域 env 走(v0.8.0 驗收 F-1)。

    SDK 的媒體下載在下載當下重讀身分:`_storage_path is None` 時才回頭讀
    `NOTEBOOKLM_AUTH_JSON`,有 path 就用 client 自己那一份
    (`_artifact/downloads.py` 的 `self._cookie_loader(self._storage_path)`)。

    舊修法是「set_clients / rotate_client 同步 env」。那在**並行**的 MCP 下不成立:
    一個全域槽沒辦法同時是兩個值 —— EP05 正在 finalize(client 已 pin 住)時
    EP06 撞配額 rotate,EP05 的下載就以別人的身分發出,而症狀十幾分鐘後才浮現。
    所以身分改成建構時注入,env 從此**完全不動**。

    憑證因此會落檔(此前刻意不落檔)。代價受控:0700 目錄 + 0600 檔案,
    lifespan 結束就整個刪掉。
    """
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", _cred("1"))
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_2", _cred("2"))
    built = []
    monkeypatch.setattr(app.NotebookLMClient, "from_storage", _fake_from_storage(built))

    async with app._lifespan(app.mcp):
        paths = [c.path for c in built]
        assert all(p is not None for p in paths), "每個槽位都要有自己的憑證檔"
        assert len(set(paths)) == 2, "兩個槽位不能共用同一個檔"
        for path, tag in zip(paths, ("1", "2"), strict=True):
            assert path.read_text(encoding="utf-8") == _cred(tag)
            assert stat.S_IMODE(path.stat().st_mode) == 0o600, "憑證檔不能讓 umask 決定權限"
            assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700

        # env 從頭到尾都是呼叫端給的那一份 —— 它不再是身分,也不再是暫存槽。
        assert app.os.environ["NOTEBOOKLM_AUTH_JSON"] == _cred("1")
        runtime.rotate_client()
        assert app.os.environ["NOTEBOOKLM_AUTH_JSON"] == _cred("1")

    # 關掉之後憑證不留在磁碟上。
    assert not paths[0].exists()
    assert not paths[0].parent.exists()


async def test_lifespan_without_extra_credentials_is_a_single_account(monkeypatch):
    """單帳號路徑刻意不變:沒有輪替就沒有 race,不必平白多一份憑證副本。"""
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", _cred("1"))
    monkeypatch.delenv("NOTEBOOKLM_AUTH_JSON_2", raising=False)
    built = []
    monkeypatch.setattr(app.NotebookLMClient, "from_storage", _fake_from_storage(built))

    async with app._lifespan(app.mcp):
        assert runtime.account_count() == 1
        assert runtime.rotate_client() is None
    assert [c.cred for c in built] == [_cred("1")]
    assert built[0].path is None, "單帳號仍走 env,不落檔"


async def test_gap_in_the_numbering_fails_loud(monkeypatch):
    """`_2` 缺號但 `_4` 存在 —— 打錯字的形狀。

    靜默跳過會讓一個付費帳號永遠不進 pool,而症狀只是「配額比預期早用完」,
    幾乎不可能回頭查到是 Doppler 打錯一個字。啟動時就爆掉。
    """
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", _cred("1"))
    monkeypatch.delenv("NOTEBOOKLM_AUTH_JSON_2", raising=False)
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_4", _cred("4"))
    built = []
    monkeypatch.setattr(app.NotebookLMClient, "from_storage", _fake_from_storage(built))

    with pytest.raises(RuntimeError, match="NOTEBOOKLM_AUTH_JSON_4"):
        async with app._lifespan(app.mcp):
            pass
    assert built == [], "驗證先於任何 client 建立"


async def test_missing_base_credential_with_extras_fails_loud(monkeypatch):
    """base 槽位缺席、`_2` 卻在 —— 最糟的失敗形狀,因為它**看起來好好的**。

    舊版在這裡 `return []`,而 lifespan 又用「base 在不在」判斷 inline_auth,於是
    整個 inline 模式一起被判成 False:`NOTEBOOKLM_DISABLE_KEEPALIVE_POKE` 沒設
    (冷啟動那顆 RotateCookies poke 會作廢 3 VM 共用的 cookie)、
    `NOTEBOOKLM_HEADLESS_REAUTH` 保持生效、pool 等於關掉,而在有本機 storage_state
    的登入機上還會**啟動成功**、用舊身分跑完一整季。
    """
    monkeypatch.delenv("NOTEBOOKLM_AUTH_JSON", raising=False)
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_2", _cred("2"))
    built = []
    monkeypatch.setattr(app.NotebookLMClient, "from_storage", _fake_from_storage(built))

    with pytest.raises(RuntimeError, match="NOTEBOOKLM_AUTH_JSON_2"):
        async with app._lifespan(app.mcp):
            pass
    assert built == []


async def test_no_credentials_at_all_is_still_the_local_storage_path(monkeypatch):
    """完全沒有 inline 憑證 = 登入機讀本機 storage_state,行為刻意不變。"""
    monkeypatch.delenv("NOTEBOOKLM_AUTH_JSON", raising=False)
    monkeypatch.delenv("NOTEBOOKLM_AUTH_JSON_2", raising=False)
    monkeypatch.setenv("NOTEBOOKLM_HEADLESS_REAUTH", "1")
    built = []
    monkeypatch.setattr(app.NotebookLMClient, "from_storage", _fake_from_storage_no_env(built))

    async with app._lifespan(app.mcp):
        assert runtime.account_count() == 1
        # 非 inline 模式不壓 env override(登入機重鑄 cookie 寫得回檔案,是對的行為)。
        assert app.os.environ["NOTEBOOKLM_HEADLESS_REAUTH"] == "1"


async def test_non_inline_path_pins_backend_to_web_even_if_env_says_otherwise(
    monkeypatch,
):
    """非 inline(登入機讀本機 storage_state)路徑也要顯式釘住 `backend="web"`。

    `_INLINE_AUTH_ENV_OVERRIDES` 只在 inline 模式清掉 `NOTEBOOKLM_BACKEND`
    (app.py 開頭的註解自己講的理由與 inline 無關:0.8.2 起 `from_storage()` 沒傳
    `backend=` 就讀這個 env,`"android"` 會換成 master-token + gRPC 傳輸層,而我們的
    憑證是 cookie snapshot,兩者不相容)——但非 inline 分支的
    `from_storage(allow_headless=False)` 從沒傳過 `backend=`,shell 裡設了這個 env
    就會被讀到。SDK docstring:explicit 勝過 env,兩個呼叫點都該顯式傳
    `backend="web"`,不能只靠刪 env 這條路。
    """
    monkeypatch.delenv("NOTEBOOKLM_AUTH_JSON", raising=False)
    monkeypatch.delenv("NOTEBOOKLM_AUTH_JSON_2", raising=False)
    monkeypatch.setenv("NOTEBOOKLM_BACKEND", "android")
    captured: dict = {}

    def fake(*args, **kwargs):
        captured.update(kwargs)
        return _FakeClientCM()

    monkeypatch.setattr(app.NotebookLMClient, "from_storage", fake)

    async with app._lifespan(app.mcp):
        pass

    assert captured.get("backend") == "web"


async def test_inline_auth_suppresses_the_refresh_command(monkeypatch):
    """`NOTEBOOKLM_REFRESH_CMD` 在 inline(Doppler)模式必須被壓掉。

    設了它之後,SDK 的 token fetch 一撞認證錯誤就跑那支指令、然後呼叫**帶 recovery
    的** loader(`_auth/refresh.py:667` 的 `build_httpx_cookies_from_storage`)——
    等於在本 process 內重鑄一次 cookie,跟 keepalive poke / L3 headless re-auth 同一類
    災難,而且新 cookie 寫不回 Doppler。生產目前沒設,但 `docs/superpowers/specs/`
    的設計文件把它列為「Doppler 過期自癒」方案:誰照著做就打開這條路,所以顯式關掉,
    別讓紀律取決於別人的環境。退出後要**原樣還原**(不能順手吃掉使用者的設定)。
    """
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", _cred("1"))
    monkeypatch.delenv("NOTEBOOKLM_AUTH_JSON_2", raising=False)
    monkeypatch.setenv("NOTEBOOKLM_REFRESH_CMD", "doppler-relogin")
    built = []
    monkeypatch.setattr(app.NotebookLMClient, "from_storage", _fake_from_storage(built))

    async with app._lifespan(app.mcp):
        assert "NOTEBOOKLM_REFRESH_CMD" not in app.os.environ
    assert app.os.environ["NOTEBOOKLM_REFRESH_CMD"] == "doppler-relogin"


@pytest.mark.parametrize(
    "name",
    [
        NOTEBOOKLM_DISABLE_KEEPALIVE_POKE_ENV,
        NOTEBOOKLM_HEADLESS_REAUTH_ENV,
        NOTEBOOKLM_REFRESH_CMD_ENV,
        NOTEBOOKLM_REFRESH_CMD_MIDSESSION_ENV,
        app._BACKEND_ENV,
    ],
)
async def test_inline_auth_overrides_are_applied_and_restored(monkeypatch, name):
    """每個 inline override 都要真的進出 lifespan,不是只在 mapping 裡存在。"""
    sentinel = "pre-existing-value"
    override = app._INLINE_AUTH_ENV_OVERRIDES[name]
    assert override != sentinel

    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", _cred("1"))
    monkeypatch.delenv("NOTEBOOKLM_AUTH_JSON_2", raising=False)
    monkeypatch.setenv(name, sentinel)
    built = []
    monkeypatch.setattr(app.NotebookLMClient, "from_storage", _fake_from_storage(built))

    async with app._lifespan(app.mcp):
        if override is None:
            assert name not in app.os.environ
        else:
            assert app.os.environ[name] == override

    assert app.os.environ[name] == sentinel


def test_inline_auth_suppresses_mid_session_refresh_command():
    """綁上游公開常數,避免測試只拿 app 自己的字面 key 做同義反覆。"""
    assert set(app._INLINE_AUTH_ENV_OVERRIDES) >= {
        NOTEBOOKLM_REFRESH_CMD_ENV,
        NOTEBOOKLM_REFRESH_CMD_MIDSESSION_ENV,
        NOTEBOOKLM_DISABLE_KEEPALIVE_POKE_ENV,
        NOTEBOOKLM_HEADLESS_REAUTH_ENV,
    }
    assert app._INLINE_AUTH_ENV_OVERRIDES[NOTEBOOKLM_REFRESH_CMD_MIDSESSION_ENV] is None


async def test_from_storage_disables_headless_reauth_explicitly(monkeypatch):
    calls = []

    def fake(*args, **kwargs):
        calls.append(kwargs)
        return _FakeClientCM()

    monkeypatch.setattr(app.NotebookLMClient, "from_storage", fake)
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", _cred("1"))
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_2", _cred("2"))

    async with app._lifespan(app.mcp):
        pass
    assert len(calls) == 2
    assert all(call.get("allow_headless") is False for call in calls)
    assert all("path" in call for call in calls)

    calls.clear()
    monkeypatch.delenv("NOTEBOOKLM_AUTH_JSON_2")
    async with app._lifespan(app.mcp):
        pass
    # backend="web" 顯式釘住(R3-P3-2):shell 裡若有 NOTEBOOKLM_BACKEND=android,
    # 這條分支從沒傳過 backend= 就會被那個 env 讀走——見
    # test_non_inline_path_pins_backend_to_web_even_if_env_says_otherwise。
    assert calls == [{"allow_headless": False, "backend": "web"}]


async def test_empty_base_credential_fails_loud(monkeypatch):
    """空字串檢查原本只做在 `_2` 以後,第 1 槽沒做 —— 教科書級的補一半。"""
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", "   ")
    monkeypatch.delenv("NOTEBOOKLM_AUTH_JSON_2", raising=False)
    built = []
    monkeypatch.setattr(app.NotebookLMClient, "from_storage", _fake_from_storage(built))

    with pytest.raises(RuntimeError, match="NOTEBOOKLM_AUTH_JSON 是空的"):
        async with app._lifespan(app.mcp):
            pass
    assert built == []


async def test_empty_extra_credential_fails_loud(monkeypatch):
    """空字串是「Doppler 有這個 key 但值沒設好」,不是「沒有這個帳號」。"""
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", _cred("1"))
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_2", "   ")
    built = []
    monkeypatch.setattr(app.NotebookLMClient, "from_storage", _fake_from_storage(built))

    with pytest.raises(RuntimeError, match="NOTEBOOKLM_AUTH_JSON_2 是空的"):
        async with app._lifespan(app.mcp):
            pass
    assert built == []


async def test_duplicate_accounts_fail_loud(monkeypatch):
    """兩個槽位輪到同一個帳號 —— 配額沒有變多,而 failover 會寫一筆謊報的 rotation。

    ADR-0010 自己點名的 `dev_alt` 陷阱(Doppler branch config 繼承 root 未覆寫的
    `_2`/`_3`)此前沒有任何機器檢查:`rotate_client()` 照樣回報「換到第二格」,
    manifest 照樣寫 `a@x → a@x`,而配額當然照樣是滿的 —— 看起來像 pool 壞掉。
    """
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", _cred("1"))
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_2", _cred("2"))
    built = []
    monkeypatch.setattr(
        app.NotebookLMClient,
        "from_storage",
        _fake_from_storage(built, emails=["dup@x.com", "dup@x.com"]),
    )

    with pytest.raises(RuntimeError, match="dup@x.com"):
        async with app._lifespan(app.mcp):
            pass
    assert all(c.closed for c in built), "擋下來也要把已經建好的 client 關掉"
    # 這是 client 建好之後才 raise 的唯一路徑(死槽位改成跳過之後),失敗路徑的憑證
    # 目錄清理由這裡守。
    assert not built[0].path.parent.exists()


async def test_distinct_accounts_are_accepted(monkeypatch):
    """突變防護:重複檢查不能把正常的兩個帳號也擋掉。"""
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", _cred("1"))
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_2", _cred("2"))
    built = []
    monkeypatch.setattr(
        app.NotebookLMClient,
        "from_storage",
        _fake_from_storage(built, emails=["a@x.com", "b@x.com"]),
    )

    async with app._lifespan(app.mcp):
        assert runtime.all_accounts() == ["a@x.com", "b@x.com"]


async def test_label_lookup_failure_says_why(monkeypatch, caplog):
    """`get_account_email()` 是啟動時唯一的真 RPC;失敗時**不 raise,但要留下原因**。

    退回 `#N` 是對的(一個死憑證讓整台 server 起不來更糟),但原本連 log 都沒有
    —— 而 `tools_basic._pool_peers` 之後看到 `#N` 會 raise「請手動分享或重啟
    server」,訊息裡說不出真正壞在哪,因為根因在這裡被吃掉了。
    """
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", _cred("1"))
    monkeypatch.delenv("NOTEBOOKLM_AUTH_JSON_2", raising=False)

    def failing(*args, **kwargs):
        client = _FakeClientCM(cred="x")
        client.email_exc = RuntimeError("cookie 已失效")
        return client

    monkeypatch.setattr(app.NotebookLMClient, "from_storage", failing)
    with caplog.at_level(logging.WARNING, logger=app.logger.name):
        async with app._lifespan(app.mcp):
            assert runtime.all_accounts() == ["#1"], "不 raise —— 一個死憑證不該讓 server 起不來"
    assert "cookie 已失效" in caplog.text, "但退回 #N 的真正原因必須留在 log 裡"


async def test_empty_account_label_warns_before_fallback(caplog):
    client = _FakeClientCM()

    with caplog.at_level(logging.WARNING, logger=app.logger.name):
        assert await app._account_label(client, 2) == "#2"

    assert "取不到 email" in caplog.text
    assert "#2" in caplog.text


def test_precheck_agrees_with_the_sdk_strict_loader(tmp_path):
    """`good` / `blank-psidts` / `binding-without-psidts` 上,預驗證與 SDK strict loader 判定一致。

    真實 0.8.1 的 sanitizer 會把空值 row 整列丟掉,所以缺 key 與空值對上游而言都是
    同一種 raise;本地非空值檢查是 backstop。現在擋住 heal 的承重牆是
    `app._lifespan` 持有每個 pool 檔案的 rotation flock,
    `assert_usable_storage_state` 缺不缺交給上游、只補驗收下的值非空。這些 case 的
    等價前提仍由這條迴圈守著。

    expired-psidts 沒塞進同一個迴圈,因為 strict loader 使用 NAME_ONLY、明說 never
    fires a heal,不檢查過期;它的生產路徑差異由
    `test_precheck_rejects_expired_psidts_that_would_trigger_heal` 獨立守住。
    """
    # 0.8.7 起 SID + 完整 secondary binding(這裡是 OSID)不需要 PSIDTS(上游 #2534);
    # 瀏覽器登入不一定在 .google.com 留 PSIDTS,我們若仍拒收就是 SDK 能用、server 起不來。
    binding_only = _binding_without_psidts_cred()
    cases = {
        "good": (_cred("1"), True),
        "blank-psidts": (_blank_psidts_cred(), False),
        "binding-without-psidts": (binding_only, True),
    }
    for tag, (cred, accepted) in cases.items():
        assert _strict_loader_accepts(cred, tmp_path / f"{tag}-strict.json") is accepted, (
            f"{tag}:SDK strict loader 的判定變了 —— 預驗證的等價前提要重新推導"
        )
        assert _precheck_accepts(cred, tmp_path / f"{tag}-precheck.json") is accepted, (
            f"{tag}:預驗證與 strict loader 分岔了 —— L2 recovery 那條路又打開了"
        )


def test_precheck_warns_but_accepts_expired_psidts_that_would_trigger_heal(tmp_path, caplog):
    """routability 只代表能否 refresh,不代表這份憑證能否使用。"""
    from notebooklm_mcp import _cookies

    cred = _expired_unique_psidts_cred()
    assert _cookies.would_trigger_inline_heal(json.loads(cred)) is True

    path = tmp_path / "expired-precheck.json"
    with caplog.at_level(logging.WARNING, logger=app.logger.name):
        assert app._write_credential_file(cred, path, 1) == path

    assert path.read_text(encoding="utf-8") == cred
    assert "NOTEBOOKLM_AUTH_JSON" in caplog.text
    assert "unique-secret-psidts-marker-should-not-leak" not in caplog.text


def _binding_without_psidts_cred() -> str:
    """SID + OSID、沒有 PSIDTS:0.8.7 起預驗證放行(#2534),但上游仍會想 RotateCookies 鑄一顆。"""
    return json.dumps(
        {
            "cookies": [
                {"name": n, "value": "b", "domain": ".google.com", "path": "/"}
                for n in ("SID", "OSID")
            ]
        }
    )


@pytest.mark.parametrize("make_cred", [_expired_psidts_cred, _binding_without_psidts_cred])
async def test_pool_rotation_flock_blocks_inline_heal(monkeypatch, tmp_path, make_cred):
    """pool 持有 rotation flock 時,生產 loader 不應進入真正的 rotation POST。"""
    from notebooklm._auth import psidts_recovery
    from notebooklm._auth.cookies import build_httpx_cookies_from_storage

    cred = make_cred()
    rotation_calls = []
    monkeypatch.setattr(
        psidts_recovery,
        "_attempt_rotation",
        lambda path, entries: rotation_calls.append(path) or False,
    )

    unlocked_path = tmp_path / "unlocked.json"
    unlocked_path.write_text(cred, encoding="utf-8")
    assert build_httpx_cookies_from_storage(unlocked_path) is not None
    assert rotation_calls == [unlocked_path]

    rotation_calls.clear()
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", cred)
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_2", cred)
    built = []
    monkeypatch.setattr(app.NotebookLMClient, "from_storage", _fake_from_storage(built))

    async with app._lifespan(app.mcp):
        slot_path = built[0].path
        assert slot_path is not None
        assert build_httpx_cookies_from_storage(slot_path) is not None

    assert rotation_calls == []


async def test_pool_rotation_flock_blocks_heal_even_when_os_flock_is_unavailable(
    monkeypatch,
):
    """OS flock 回 UNAVAILABLE 時,in-process 鎖仍須擋住同 process 的 heal。

    `_file_lock_try_exclusive` 對 UNAVAILABLE 刻意 fail-open,所以 True 本身不代表
    OS 層真的持有鎖；這裡的承重牆是 `StorageLockManager._acquire_once` 一開始搶下
    的 per-path `threading.Lock`,而且整個 `with` block 期間都持有。app 的 outer
    context 若已持有同一 path,SDK 的 inner context 會在碰 OS 層前得到 CONTENDED,
    `_attempt_rotation` 因而不會被呼叫。這條測試紅了代表 in-process 鎖的語義變了;
    OS lock infra 不可用時就會漏 heal,應改成直接讀 `keepalive._file_lock` 的
    `LockState`,只有 HELD 才算數。雙槽位版本的對照由
    `test_pool_rotation_flock_blocks_each_slot_independently` 守住。
    """
    from notebooklm._auth import psidts_recovery, storage_lock
    from notebooklm._auth.cookies import build_httpx_cookies_from_storage

    monkeypatch.setattr(
        storage_lock._PlatformLockGateway,
        "acquire",
        lambda self, fd, *, blocking, operation: storage_lock.LockState.UNAVAILABLE,
    )
    rotation_calls = []
    monkeypatch.setattr(
        psidts_recovery,
        "_attempt_rotation",
        lambda path, entries: rotation_calls.append(path) or False,
    )
    cred = _expired_psidts_cred()
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", cred)
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_2", cred)
    built = []
    monkeypatch.setattr(app.NotebookLMClient, "from_storage", _fake_from_storage(built))

    async with app._lifespan(app.mcp):
        slot_path = built[0].path
        assert slot_path is not None
        assert build_httpx_cookies_from_storage(slot_path) is not None

    assert rotation_calls == []


async def test_pool_rotation_flock_blocks_each_slot_independently(monkeypatch, tmp_path):
    """每個槽位各自擋自己的 heal,不同 lock path 是設計而不是缺陷。

    pool 的兩份憑證檔各有自己的 rotation lock,因為這裡與每個 process 的生產語義
    一樣,目標是讓每個載入憑證的執行個體不在本 process 內 rotate,不是跨槽位或跨
    process 協調 rotation 本身。結束 lifespan 後的對照組只鎖其中一份獨立憑證;
    未鎖那份必須呼叫 `_attempt_rotation`,證明 pool 內兩次都是被各自的鎖擋下,不是
    過期 PSIDTS 根本不會觸發 heal。

    **這條紅了不代表 in-process 鎖出事**(那句話是從上面那條測試複製過來的,實測是錯的:
    把上游 `_inprocess_lock_for` 改成每次回新鎖之後,這條仍然綠——真 flock 在同一個
    process 的兩個 open file description 之間照樣衝突)。它紅的三種可能是:
    ①`_lifespan` 不再持有每個槽位的鎖;②槽位的 lock path 塌成同一個(那會讓槽位互相
    擋到);③OS flock 不再跨 OFD 衝突。
    UNAVAILABLE(OS lock infra 不可用時 fail-open)那條承重牆由
    `test_pool_rotation_flock_blocks_heal_even_when_os_flock_is_unavailable` 單獨守住。
    """
    from notebooklm._auth import keepalive, psidts_recovery
    from notebooklm._auth.cookies import build_httpx_cookies_from_storage

    rotation_calls = []
    monkeypatch.setattr(
        psidts_recovery,
        "_attempt_rotation",
        lambda path, entries: rotation_calls.append(path) or False,
    )
    cred = _expired_psidts_cred()
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", cred)
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_2", cred)
    built = []
    monkeypatch.setattr(app.NotebookLMClient, "from_storage", _fake_from_storage(built))

    async with app._lifespan(app.mcp):
        paths = [client.path for client in built]
        assert paths[0] is not None and paths[1] is not None
        assert paths[0] != paths[1]
        for path in paths:
            assert build_httpx_cookies_from_storage(path) is not None
        assert rotation_calls == []

    rotation_calls.clear()
    locked_path = tmp_path / "locked.json"
    unlocked_path = tmp_path / "unlocked.json"
    locked_path.write_text(cred, encoding="utf-8")
    unlocked_path.write_text(cred, encoding="utf-8")
    lock_path = psidts_recovery._rotation_lock_path(locked_path)
    assert lock_path is not None
    with keepalive._file_lock_try_exclusive(lock_path) as acquired:
        assert acquired
        for path in (locked_path, unlocked_path):
            assert build_httpx_cookies_from_storage(path) is not None

    assert rotation_calls == [unlocked_path]


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param(
            json.dumps({"cookies": [{"name": "SID", "value": "x", "domain": ".google.com"}]}),
            id="cookie-absent",
        ),
        pytest.param(_blank_psidts_cred(), id="cookie-present-but-blank"),
    ],
)
async def test_malformed_credential_fails_before_any_client_is_built(monkeypatch, broken):
    """必要 cookie **缺席或值是空的** ⇒ 落檔前就 raise,而不是交給 SDK 去「治好」。

    給了 storage path 之後,SDK 的 L2 inline PSIDTS recovery 會重新武裝
    (`_auth/psidts_recovery._resolve_recovery_path`:env 模式回 None 而拒絕,
    有 path 就接受),而它**不受 `NOTEBOOKLM_DISABLE_KEEPALIVE_POKE` 管**,會在本
    process 內發一次 RotateCookies —— 正是 AGENTS.md 禁止的「在本 process 內重鑄
    cookie」。它唯一的入口是 strict loader 丟 ValueError 那條 except,所以在這裡先
    用**同樣的條件**驗過,那條路就到不了。

    兩個 id 是兩半:此前只鎖了 `cookie-absent`,而真正漏掉的是
    `cookie-present-but-blank`(舊預驗證不看 value,整條 recovery 照樣打得開)。
    共通的不變式只有一條 —— 缺憑證是啟動時的大聲失敗,不會被靜默吸收
    (ADR-0010 §Transparency)。
    """
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", _cred("1"))
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_2", broken)
    built = []
    monkeypatch.setattr(app.NotebookLMClient, "from_storage", _fake_from_storage(built))

    with pytest.raises(RuntimeError, match="NOTEBOOKLM_AUTH_JSON_2 不是可用的 storage_state"):
        async with app._lifespan(app.mcp):
            pass


async def test_every_client_is_closed_on_normal_shutdown(monkeypatch):
    """正常關閉時 N 個 client 都要被關掉。

    這件事此前完全沒鎖:在 `set_clients` 前插一行 `stack.pop_all()`(= 所有 client
    永不關閉)整套測試照樣全綠。失敗路徑有測試、成功路徑沒有 —— 又一個補一半。
    """
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", _cred("1"))
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_2", _cred("2"))
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_3", _cred("3"))
    built = []
    monkeypatch.setattr(app.NotebookLMClient, "from_storage", _fake_from_storage(built))

    async with app._lifespan(app.mcp):
        assert [c.closed for c in built] == [False, False, False]
    assert [c.closed for c in built] == [True, True, True]
    assert not built[0].path.parent.exists(), "憑證目錄也要跟著收掉"


def _from_storage_failing_for(dead: set[str], built, error=None):
    """`from_storage` 替身:憑證字串在 `dead` 裡的槽位建不出 client(模擬 cookie 已死)。

    預設丟 0.8.4 的形狀(ValueError);0.8.5 起已登出改丟 `AuthError`
    (RPCError 子類,**不是** ValueError),由 `error` 注入。"""

    def fake(*args, path=None, **kwargs):
        cred = Path(path).read_text(encoding="utf-8")
        if cred in dead:
            raise error or ValueError(f"CSRF token not found ({cred[-40:]!r})")
        client = _FakeClientCM(cred=cred, path=Path(path))
        built.append(client)
        return client

    return fake


# The pinned SDK (>=0.8.5) raises AuthError for a signed-out slot; keep the old ValueError
# shape too, since the skip policy must not depend on which exception family upstream picks.
@pytest.mark.parametrize(
    ("error", "marker"),
    [
        (None, "CSRF token not found"),
        (AuthError("Authentication expired or invalid."), "Authentication expired"),
    ],
    ids=["value-error-0.8.4", "auth-error-0.8.5"],
)
async def test_a_dead_slot_is_skipped_instead_of_taking_the_server_down(
    monkeypatch, caplog, error, marker
):
    """一個槽位的 cookie 死了,其他槽位照常服役 —— 不是整台 server 起不來。

    v0.9.30 實際事故:prd 第 3 槽 `CSRF token not found`,於是**所有機器**上的 MCP
    啟動即崩,即使另外 4 個付費帳號都好好的。這違反本檔其他地方(`_account_label`、
    `_reject_duplicate_accounts`、routability 降級)都已立下的「一個死憑證不該讓整台
    server 起不來」。v0.9.14 FINDING-B 修的是「說不出哪一槽」—— 那個要求保留:跳過時的
    warning 必須指名槽位與原因,而且 `auth_check(all_slots=True)` 要看得到它(另一條測試)。
    """
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", _cred("1"))
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_2", _cred("2"))
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_3", _cred("3"))
    built = []
    monkeypatch.setattr(
        app.NotebookLMClient,
        "from_storage",
        _from_storage_failing_for({_cred("2")}, built, error),
    )

    with caplog.at_level(logging.WARNING, logger=app.logger.name):
        async with app._lifespan(app.mcp):
            assert runtime.account_count() == 2
            assert [c.cred for c in built] == [_cred("1"), _cred("3")]
            rows = runtime.slot_diagnostics()
            assert [r["slot"] for r in rows] == [1, 2, 3]
            assert marker in rows[1]["startup_error"]
            assert "startup_error" not in rows[0] and "startup_error" not in rows[2]
            # production 的 Slot.number 本身(auth_check 的 slot 欄來源)也要是 1/2/3。
            assert [(s.number, s.dead) for s in runtime.slots_in_order()] == [
                (1, False),
                (2, True),
                (3, False),
            ]
    warning = "\n".join(r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING)
    assert "NOTEBOOKLM_AUTH_JSON_2" in warning and marker in warning
    # 跳過的槽位不會留下半開的 client;活著的兩個正常關閉、憑證目錄收掉。
    assert [c.closed for c in built] == [True, True]
    assert not built[0].path.parent.exists()


def test_startup_error_keeps_credential_query_params_out_of_the_diagnostic():
    """跳過原因會經 `auth_check` 進到 MCP client 的 context,不能帶登入轉址 URL 的 query。"""
    exc = ValueError(
        "Redirected to https://accounts.google.com/ServiceLogin?osidt=secret&continue=x#frag\n"
        "second line with more detail"
    )
    reason = app._redact_startup_error(exc)
    assert "osidt=secret" not in reason and "#frag" not in reason
    assert "https://accounts.google.com/ServiceLogin" in reason
    assert "second line" not in reason


async def test_pool_raises_only_when_every_slot_is_dead_and_still_tears_down(monkeypatch):
    """全部槽位都建不出 client 才 raise —— 沒有任何帳號可用時,啟動成功只是假象。

    訊息要列出**每一個**死掉的槽位(FINDING-B 的要求延伸到整批),原因留在訊息裡。
    失敗路徑照舊要收乾淨:憑證目錄刪掉、env 還原。
    """
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", _cred("1"))
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_2", _cred("2"))
    built = []
    monkeypatch.setattr(
        app.NotebookLMClient,
        "from_storage",
        _from_storage_failing_for({_cred("1"), _cred("2")}, built),
    )
    seen_dirs = []
    real_mkdtemp = app.tempfile.mkdtemp
    monkeypatch.setattr(
        app.tempfile,
        "mkdtemp",
        lambda **kw: seen_dirs.append(real_mkdtemp(**kw)) or seen_dirs[-1],
    )

    with pytest.raises(RuntimeError) as excinfo:
        async with app._lifespan(app.mcp):
            pass
    message = str(excinfo.value)
    assert "NOTEBOOKLM_AUTH_JSON " in message or "NOTEBOOKLM_AUTH_JSON:" in message
    assert "NOTEBOOKLM_AUTH_JSON_2" in message and "CSRF token not found" in message
    assert built == []
    assert seen_dirs and not Path(seen_dirs[0]).exists()
    assert app.os.environ["NOTEBOOKLM_AUTH_JSON"] == _cred("1")


def _youtube_scope_psidts_cred() -> str:
    """prd 槽位 1 的真實形狀:PSIDTS **沒有過期**,但 scope 在 `.youtube.com`。

    這份憑證不 routable(refresh 做不到)卻一直在服役 —— 整組 heal 訊息就是為了讓人
    分得出這種情況與「憑證要死了」,所以測試資料要照真實那一種造。
    """
    storage_state = json.loads(_expired_psidts_cred())
    for cookie in storage_state["cookies"]:
        if cookie["name"] == "__Secure-1PSIDTS":
            cookie["domain"] = ".youtube.com"
            cookie["expires"] = -1  # session cookie = 不會過期
            cookie["value"] = "unique-secret-psidts-marker-should-not-leak"
    return json.dumps(storage_state)


def test_heal_reason_splits_the_or_that_got_misread():
    """啟動 warning 原本把兩個原因寫在同一個「或」裡,而 prd 槽位 1 命中的一直是
    scope 那一支 —— 有人據此判定「憑證從某天起在過期、登入要死了」,對過 Doppler
    與真 RPC 之後診斷不成立。分類器就是為了讓那句話不能再被這樣讀。

    **每一列都是對上游實際行為量出來的**(見 `_cookies.describe_inline_heal_reason`
    的表),特別是「一筆過期 + 一筆未過期」:上游採保守規則整組不 routable,所以
    yield=0,歸類到 expired 而不是 scope 問題。
    """
    from notebooklm_mcp import _cookies

    def state(*cookies):
        return {"cookies": list(cookies)}

    def psidts(domain=".google.com", expires=-1):
        return {
            "name": "__Secure-1PSIDTS",
            "value": "t",
            "domain": domain,
            "path": "/",
            "expires": expires,
        }

    assert _cookies.describe_inline_heal_reason(state(psidts())) == ""
    assert _cookies.describe_inline_heal_reason(state(psidts(".youtube.com"))) == "wrong_scope"
    assert _cookies.describe_inline_heal_reason(state(psidts(expires=1))) == "expired"
    assert _cookies.describe_inline_heal_reason(state(psidts(expires=1), psidts())) == "expired"
    assert _cookies.describe_inline_heal_reason(state()) == "missing"

    # domain 是 wrong_scope 唯一可操作的證據,而它不是秘密(值才是)。
    assert _cookies.psidts_domains(state(psidts(".youtube.com"))) == [".youtube.com"]


def test_wrong_scope_credential_is_warned_but_still_accepted(tmp_path, caplog):
    """prd 槽位 1 的形狀:不 routable,但**照樣落檔、照樣服役**。

    v0.9.14 已經推翻過「不 routable 就拒收」,這條守著那個決定不被新訊息偷偷改掉:
    分類器只換措辭,接受條件一個字都沒動。
    """
    from notebooklm_mcp import _cookies

    cred = _youtube_scope_psidts_cred()
    assert _cookies.would_trigger_inline_heal(json.loads(cred)) is True
    assert _cookies.describe_inline_heal_reason(json.loads(cred)) == "wrong_scope"

    path = tmp_path / "youtube-scope.json"
    with caplog.at_level(logging.WARNING, logger=app.logger.name):
        assert app._write_credential_file(cred, path, 1) == path
    assert path.read_text(encoding="utf-8") == cred

    # 訊息要能回答「哪一槽、哪一種、要不要緊、怎麼修」四件事。
    assert "NOTEBOOKLM_AUTH_JSON" in caplog.text
    assert ".youtube.com" in caplog.text
    # 「要不要緊」只能講到量得到的地方為止:refresh 做不到 ≠ 不能用,而可用性要另外量。
    # ⚠️ 這裡曾經斷言「沒有過期 / 仍在服役」—— 兩句都超出 routability 量得到的範圍
    # (混合情境下「沒有過期」根本是假的),已隨訊息一起改掉,別再加回來。
    assert "routability 證明不了可用性" in caplog.text
    assert "auth_check" in caplog.text
    # 這一份是單筆、未過期、只有 scope 錯,所以不該出現「另有 N 筆」那句。
    assert "另有" not in caplog.text
    # 漏了 --config prd 會寫進正式環境不讀的 config,所以指令必須可以直接照抄。
    assert "--config prd" in caplog.text
    # cookie 值永遠不進 log。
    assert "unique-secret-psidts-marker-should-not-leak" not in caplog.text


def test_heal_reason_is_message_only_and_never_gates():
    """分類器不參與任何接受判斷 —— 三種原因的憑證,`assert_usable_storage_state`
    的結果必須與 routable 那一份完全一樣(都通過)。

    這條紅了代表有人把 `describe_inline_heal_reason` 接到了 gate 上,
    也就是 `docs/gotchas-pool.md` §一③ 那條紅線又被踩了一次。
    """
    from notebooklm_mcp import _cookies

    for tag, cred in (
        ("routable", _expired_psidts_cred().replace('"expires": 1', '"expires": -1')),
        ("expired", _expired_psidts_cred()),
        ("wrong_scope", _youtube_scope_psidts_cred()),
    ):
        state = json.loads(cred)
        cookies = _cookies.assert_usable_storage_state(state)
        assert cookies["__Secure-1PSIDTS"], f"{tag}:接受條件被分類器影響了"


async def test_startup_diagnostic_never_breaks_startup(monkeypatch, caplog):
    """診斷算不出來時降級成「沒量」,**不能**讓 server 起不來。

    `_slot_diagnostic` 的唯一產出是一則給 `auth_check(all_slots=True)` 看的診斷。
    拿「看得到儀表」去換「引擎發不動」是划不來的交易 —— 這條把那個取捨釘住:
    分類器整支炸掉,pool 照樣裝好,只是那一槽的 refreshable 變成 None(未知)。
    """
    from notebooklm_mcp import app as app_module

    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON", _cred("1"))
    monkeypatch.setenv("NOTEBOOKLM_AUTH_JSON_2", _cred("2"))
    monkeypatch.setattr(
        app.NotebookLMClient,
        "from_storage",
        _fake_from_storage([], emails=["a@x.com", "b@x.com"]),
    )
    monkeypatch.setattr(
        app_module,
        "describe_inline_heal_reason",
        lambda _state: (_ for _ in ()).throw(RuntimeError("上游換形狀了")),
    )

    with caplog.at_level(logging.DEBUG, logger=app.logger.name):
        async with app._lifespan(app.mcp):
            assert runtime.account_count() == 2  # 啟動沒有被診斷拖垮
            rows = runtime.slot_diagnostics()

    assert [row["refreshable"] for row in rows] == [None, None]  # 誠實回「沒量」
    assert [row["env"] for row in rows] == [
        "NOTEBOOKLM_AUTH_JSON",
        "NOTEBOOKLM_AUTH_JSON_2",
    ]


def test_mixed_identity_wrong_scope_does_not_claim_nothing_expired():
    """混合情境:一筆過期的 `.google.com` + 一筆未過期但 scope 錯的 `.youtube.com`。

    分類會落在 `wrong_scope`(有候選、但路不到),而**第一版的訊息在這裡是假的** ——
    它寫「cookie 本身沒有過期,這個槽位仍在服役」,兩句都超出量到的範圍:確實有一筆
    過期了,而 routability 從來就證明不了槽位可不可用。在一個專門修「訊息宣稱過頭」的
    改動裡寫出過頭的訊息,所以這條把它釘死。
    """
    import time

    from notebooklm_mcp import _cookies

    now = time.time()
    state = {
        "cookies": [
            {
                "name": "__Secure-1PSIDTS",
                "value": "a",
                "domain": ".google.com",
                "path": "/",
                "expires": now - 10,
                "httpOnly": True,
                "secure": True,
            },
            {
                "name": "__Secure-1PSIDTS",
                "value": "b",
                "domain": ".youtube.com",
                "path": "/",
                "expires": -1,
                "httpOnly": True,
                "secure": True,
            },
        ]
    }

    assert _cookies.describe_inline_heal_reason(state) == "wrong_scope"
    detail = _cookies.heal_warning_detail(state)

    # 只能講候選的 scope,不能把過期那一筆也算進「候選在哪」。
    assert ".youtube.com" in detail
    # 被前置篩選丟掉的那一筆要講出來,而且不替它定性成「一定是過期」。
    assert "另有 1 筆連候選都進不了" in detail
    # 兩句被推翻的宣稱不可以再出現。
    assert "沒有過期" not in detail
    assert "仍在服役" not in detail
    # 可用性一律指向真 RPC。
    assert "auth_check" in detail and "證明不了可用性" in detail

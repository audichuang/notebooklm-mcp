"""Thin MCP server over notebooklm-py."""


def __getattr__(name: str) -> str:
    # 單一版本來源 = pyproject(裝好後的套件 metadata)。硬編字串已 stale 過
    # (0.2.7 掛到 0.2.9),靠人記得同步 bump 不可靠——直接查 metadata 根治。
    # 用到才查:importlib.metadata 會拖進 email / zipfile,而 lazy.py 的常駐程序不需要它。
    if name != "__version__":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("notebooklm-mcp")
    except PackageNotFoundError:  # 未安裝、直接 import 原始碼樹的邊角情況
        return "0.0.0.dev0"

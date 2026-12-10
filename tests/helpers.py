"""跨测试文件共享的纯 Python helper(不含夹具;夹具在各自的 conftest.py)。

本文件提供暂存目录断言和极简 HTTP 客户端，供只读观看服务与同源任务 API 共用。
"""

import http.client
import json
import pathlib
import subprocess
import time
from typing import NamedTuple

#: 暂存目录名,与 core.library.writer 的 STAGING_DIR 同义。
STAGING_DIR = ".staging"


def make_games_root(root: pathlib.Path, game: str = "tskx") -> pathlib.Path:
    """建立只含游戏元数据的最小注册目录。

    内置游戏移除后，主机测试需要一个已安装游戏的注册项来覆盖 ``/stats.json``、
    ``/api/games`` 与库路径；这里只写 ``game.json``，不提供模块或页面。

    Args:
        root: 放置 ``games`` 目录的父目录。
        game: 游戏 id。

    Returns:
        pathlib.Path: 注册目录。

    复杂度:
        时间与空间均为 O(1)。
    """
    games_root = root / "games"
    game_dir = games_root / game
    game_dir.mkdir(parents=True, exist_ok=True)
    (game_dir / "game.json").write_text(
        json.dumps({"schema": 1, "name": "测试游戏"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (games_root / "index.json").write_text(
        json.dumps({"schema": 1, "games": []}), encoding="utf-8"
    )
    return games_root


def list_staging(library_root: pathlib.Path) -> list[pathlib.Path]:
    """列出库根下暂存区里的**全部**条目(文件与空目录都算)。

    取消/失败用例要断言「没有留下半截代际」,而只数文件会漏掉空目录,
    故这里返回目录本身及其下所有条目。

    Args:
        library_root: 库根目录。

    Returns:
        list[pathlib.Path]: 暂存区下的条目;暂存区不存在时返回空列表。

    复杂度:
        时间 O(暂存区条目数),空间同阶。
    """
    staging = library_root / STAGING_DIR
    if not staging.exists():
        return []
    found = [staging]
    found.extend(staging.rglob("*"))
    return sorted(found)


# --- 极简 HTTP 客户端(只读服务 / 同源任务 API 共用)-----------------------------
#
# 设计要点:
# - ``target`` 可以是 **int 端口**或服务对象(``LibraryHost``),统一取 ``.port``;
# - :func:`get` **省略** ``token`` 即不带令牌(用于测「受保护读取被拒」),
#   要发合法受保护请求请显式传 ``token=...``;
# - :func:`post` 省略 ``origin`` / ``token`` 时用 target 自身的(即合法请求),
#   要测拒绝请显式传错值,或用 :func:`raw`;
# - :func:`raw` / :func:`raw_get` 完全控制请求,**不设任何默认头**
#   (``Host`` 仍由 ``http.client`` 补齐;要伪造 Host 用 ``raw_get(..., host_header=...)``)。


class Response(NamedTuple):
    """一次 HTTP 响应的最小快照。

    Attributes:
        status: HTTP 状态码。
        headers: 响应头(键为服务端实际发送的大小写)。
        body: 响应正文字节。
    """

    status: int
    headers: dict[str, str]
    body: bytes


def _target_port(target) -> int:
    """取出目标端口。

    Args:
        target: int 端口,或带 ``.port`` 属性的对象(服务 / 端点)。

    Returns:
        int: 监听端口。

    Raises:
        TypeError: 无法取出整数端口。

    复杂度:
        时间/空间 O(1)。
    """
    port = getattr(target, "port", target)
    # bool 是 int 的子类,端口不可能是 True/False,显式排除以免掩盖调用错误。
    if isinstance(port, bool) or not isinstance(port, int):
        raise TypeError(f"无法从 {target!r} 取得端口")
    return port


def _request(target, method: str, path: str, body=None, headers=None, timeout: float = 10.0) -> Response:
    """发一次请求并读回完整响应(连接用完即关,不依赖 keep-alive)。

    Args:
        target: 见模块内注释(int 端口或带 ``.port`` 的对象)。
        method: HTTP 方法(原样发送)。
        path: 请求路径(含查询串)。
        body: 请求体;``None`` 表示无体。
        headers: 完整请求头字典;``None`` 视为空。
        timeout: 单次请求超时(秒)。

    Returns:
        Response: 状态、响应头与正文。

    Raises:
        OSError: 连接失败或超时。

    复杂度:
        时间 O(响应大小),空间同阶。
    """
    connection = http.client.HTTPConnection("127.0.0.1", _target_port(target), timeout=timeout)
    try:
        connection.request(method, path, body=body, headers=dict(headers or {}))
        response = connection.getresponse()
        payload = response.read()
        return Response(
            response.status, dict(response.getheaders()), payload
        )
    finally:
        connection.close()


def get(target, path: str, token=None) -> Response:
    """GET 一个路径。

    Args:
        target: 见模块内注释。
        path: 请求路径。
        token: 兼容参数,已无服务消费;传入也不影响请求。

    Returns:
        Response: 状态、响应头与正文。
    """
    headers = {} if token is None else {"X-DSV-Token": token}
    return _request(target, "GET", path, headers=headers)


def post(target, path: str, body, *, origin=None, token=None) -> Response:
    """POST 一个 JSON 体(默认按「合法请求」发:用 target 自身的来源与令牌)。

    Args:
        target: 见模块内注释(需带 ``.origin`` / ``.token`` 才能省参数)。
        path: 请求路径。
        body: ``bytes`` → 原样;``str`` → UTF-8 编码;其余 → ``json.dumps``。
        origin: ``Origin`` 头;``None`` 表示用 target 自身的来源。
        token: 兼容参数,已无服务消费。

    Returns:
        Response: 状态、响应头与正文。
    """
    if isinstance(body, bytes):
        payload = body
    elif isinstance(body, str):
        payload = body.encode("utf-8")
    else:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    origin_value = origin if origin is not None else getattr(target, "origin", None)
    if origin_value:
        headers["Origin"] = origin_value
    token_value = token if token is not None else getattr(target, "token", None)
    if token_value:
        headers["X-DSV-Token"] = token_value
    return _request(target, "POST", path, body=payload, headers=headers)


def raw(target, method: str, path: str, body: bytes = b"", headers=None) -> Response:
    """完全控制的请求:**不设任何默认头**(用于测 Host / Origin / 令牌边界)。

    Args:
        target: 见模块内注释。
        method: HTTP 方法(原样发送)。
        path: 请求路径。
        body: 请求体字节(默认空)。
        headers: 完整请求头字典;``None`` 视为空。

    Returns:
        Response: 状态、响应头与正文。
    """
    return _request(target, method, path, body=body, headers=headers)


def raw_get(target, path: str, host_header=None) -> Response:
    """GET,可伪造 ``Host`` 头(测 Host 校验用)。

    Args:
        target: 见模块内注释。
        path: 请求路径。
        host_header: ``Host`` 头值;``None`` 表示交给 ``http.client`` 补默认值。

    Returns:
        Response: 状态、响应头与正文。
    """
    headers = {} if host_header is None else {"Host": host_header}
    return _request(target, "GET", path, headers=headers)


def status(target, task_id: str) -> dict:
    """读取任务状态(带 target 自身令牌的 GET + JSON 解析)。

    Args:
        target: 见模块内注释(需带 ``.token``)。
        task_id: 任务 id。

    Returns:
        dict: ``GET /api/tasks/<id>`` 的 JSON 文档。

    Raises:
        json.JSONDecodeError: 响应不是 JSON。
    """
    response = get(target, f"/api/tasks/{task_id}", token=getattr(target, "token", None))
    return json.loads(response.body)


def assert_child_exited(proc: subprocess.Popen, timeout: float = 5.0) -> None:
    """断言子进程已退出。

    只用 ``Popen.wait`` / ``poll``:**不用** ``os.kill(pid, 0)`` —— 在 Windows 上
    后者会真的终止进程(历史坑,见 AGENTS.md 的进程纪律)。

    Args:
        proc: 已 spawn 的子进程。
        timeout: 等待上限(秒)。

    Raises:
        AssertionError: 超时仍未退出。

    复杂度:
        时间 O(等待时间),空间 O(1)。
    """
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise AssertionError(f"子进程 {proc.pid} 在 {timeout}s 内未退出") from exc


def wait_until(pred, timeout: float = 10.0, interval: float = 0.05) -> None:
    """轮询直到 ``pred()`` 为真;超时抛 ``AssertionError``。

    Args:
        pred: 无参谓词(返回真值即结束等待)。
        timeout: 等待上限(秒)。
        interval: 轮询间隔(秒)。

    Raises:
        AssertionError: 超时仍未满足。

    复杂度:
        时间 O(超时时间 / 间隔),空间 O(1)。
    """
    deadline = time.monotonic() + timeout
    while True:
        if pred():
            return
        if time.monotonic() >= deadline:
            raise AssertionError(f"等待 {timeout}s 后条件仍未满足: {pred!r}")
        time.sleep(interval)

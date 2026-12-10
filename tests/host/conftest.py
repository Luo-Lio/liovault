"""观看服务测试夹具:四个**已启动**的 :class:`~host.server.LibraryHost`。

场景:

1. :func:`host` —— 正常库(``tmp_library_with_g0001``,已激活 g0001);
2. :func:`host_empty` —— 空库(``tmp_library``,没有 ``manifest.json``);
3. :func:`host_bad_schema` —— 库的 ``manifest.json`` 写 ``schema=2``(不兼容);
4. :func:`host_missing_game_meta` —— 临时 games 目录里 ``tskx/game.json`` 缺失。

四个夹具都保证 ``yield`` 之后 ``stop()``(即使用例失败),不留孤儿服务。
"""

import contextlib
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from host.server import LibraryHost
from tests.conftest import download_doc
from tests.helpers import make_games_root


@pytest.fixture(autouse=True)
def _isolated_host_data(tmp_path, monkeypatch):
    """把设置与任务日志指到临时目录(读不到真实端口、不污染用户数据)。

    launch() 会读设置文件的端口决定绑定;真实机器上那份可能指向正在运行的
    服务端口,测试必须隔离。同时禁用任务日志写入(断言走内存快照)。
    """
    from host import launcher as launcher_module
    from host.settings import Settings

    monkeypatch.setattr(launcher_module, "load_settings", lambda: Settings(port=0))
    monkeypatch.setattr(launcher_module, "save_settings", lambda s: tmp_path / "settings.json")
    monkeypatch.setattr(launcher_module, "settings_path", lambda: tmp_path / "settings.json")
    monkeypatch.setattr(launcher_module, "TaskJournal", lambda: _NullJournal())
    monkeypatch.setattr(launcher_module, "load_journal", lambda path=None: [])


class _NullJournal:
    """吞掉写入的空任务日志(测试不落盘)。"""

    def append(self, wire):
        """忽略一条快照。

        Args:
            wire: ``to_wire`` 快照(未使用)。

        Returns:
            None
        """
        return None


def _test_games_root(tmp_path: Path, game: str = "tskx") -> Path:
    """建立只含游戏元数据的最小注册目录。

    内置游戏移除后，host 测试需要一个已安装游戏的注册项来覆盖 `/stats.json`、
    `/api/games` 与库路径；这里只写 ``game.json``，不提供模块或页面。

    Args:
        tmp_path: pytest 临时目录。
        game: 游戏 id。

    Returns:
        Path: 注册目录。
    """
    return make_games_root(tmp_path, game)


@contextlib.contextmanager
def _running(
    library_root: Path, viewer_root: Path, games_root: Path
) -> Iterator[LibraryHost]:
    """启动一个 LibraryHost 并在退出时停止它。

    Args:
        library_root: 库根目录(只读)。
        viewer_root: 观看层静态文件根。
        games_root: 游戏注册目录。

    Yields:
        LibraryHost: 已启动(``.port`` 可用)的服务实例。

    复杂度:
        时间/空间 O(1)(仅启动/停止一个线程与套接字)。
    """
    server = LibraryHost(library_root, viewer_root, games_root=games_root)
    server.start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture
def host(
    tmp_library_with_g0001: Path, tmp_path: Path, repo_root: Path
) -> Iterator[LibraryHost]:
    """正常库上的只读服务(库根含已激活的 ``g0001``)。

    Args:
        tmp_library_with_g0001: 已激活 g0001 的库根。
        tmp_path: pytest 临时目录(放只含 ``game.json`` 的注册目录)。
        repo_root: 仓库根(观看层静态文件)。

    Yields:
        LibraryHost: 已启动的服务。
    """
    with _running(
        tmp_library_with_g0001, repo_root / "viewer", _test_games_root(tmp_path)
    ) as server:
        yield server


@pytest.fixture
def host_empty(
    tmp_library: Path, tmp_path: Path, repo_root: Path
) -> Iterator[LibraryHost]:
    """空库上的只读服务(没有 ``manifest.json``;必须正常服务,不能 500)。

    Args:
        tmp_library: 空库根。
        tmp_path: pytest 临时目录。
        repo_root: 仓库根。

    Yields:
        LibraryHost: 已启动的服务。
    """
    with _running(
        tmp_library, repo_root / "viewer", _test_games_root(tmp_path)
    ) as server:
        yield server


@pytest.fixture
def host_bad_schema(
    tmp_library: Path, tmp_path: Path, repo_root: Path
) -> Iterator[LibraryHost]:
    """库格式不兼容(``schema=2``)的只读服务:必须报 ``libraryError``,不当成空库。

    Args:
        tmp_library: 空库根(本夹具写入一份 ``schema=2`` 的 ``manifest.json``)。
        tmp_path: pytest 临时目录。
        repo_root: 仓库根。

    Yields:
        LibraryHost: 已启动的服务。
    """
    (tmp_library / "manifest.json").write_text(
        json.dumps(
            {
                "schema": 2,
                "tool_version": "0.0.1",
                "generated_at": "2026-01-01T00:00:00Z",
                "games": [],
            }
        ),
        encoding="utf-8",
    )
    with _running(
        tmp_library, repo_root / "viewer", _test_games_root(tmp_path)
    ) as server:
        yield server


@pytest.fixture
def host_missing_game_meta(
    tmp_library: Path, tmp_path: Path, repo_root: Path
) -> Iterator[LibraryHost]:
    """games 目录里 ``tskx/`` 存在但缺 ``game.json``:该游戏必须带 ``gameError`` 出现。

    Args:
        tmp_library: 空库根(只测注册文档,不测安装指针)。
        tmp_path: pytest 临时目录(用来放临时 games 目录)。
        repo_root: 仓库根。

    Yields:
        LibraryHost: 已启动的服务。
    """
    games_root = tmp_path / "games"
    # 只建目录、不写 game.json:注册文档必须仍列出 tskx,并带上 gameError。
    (games_root / "tskx").mkdir(parents=True)
    with _running(tmp_library, repo_root / "viewer", games_root) as server:
        yield server


@pytest.fixture
def host_bad_page(tmp_library: Path, tmp_path: Path, repo_root: Path) -> Iterator[LibraryHost]:
    """``game.json`` 的 ``page`` 非法:该游戏必须带 ``pageError`` 出现、``page`` 省略。

    Args:
        tmp_library: 空库根(只测注册文档,不测安装指针)。
        tmp_path: pytest 临时目录(用来放临时 games 目录)。
        repo_root: 仓库根。

    Yields:
        LibraryHost: 已启动的服务。
    """
    games_root = tmp_path / "games"
    game_dir = games_root / "tskx"
    game_dir.mkdir(parents=True)
    # name 合法、page 里的颜色非法:游戏本身仍可用,坏掉的只是游戏页展示声明。
    (game_dir / "game.json").write_text(
        json.dumps({"schema": 1, "id": "tskx", "name": "星騎士",
                    "page": {"theme": {"accent": "紫色"}}}, ensure_ascii=False),
        encoding="utf-8",
    )
    with _running(tmp_library, repo_root / "viewer", games_root) as server:
        yield server


@pytest.fixture
def launch_deps(tmp_path, cache_root) -> dict:
    """构造 launch 的采集依赖:最小下载清单 + 真实 bundle 缓存(单进程)。

    Args:
        tmp_path: 最小索引所在临时目录。
        cache_root: 真实 bundle 缓存根,只有采集用例要求缓存命中。

    Returns:
        dict: cache_dir/index_path,直接展开给 launch。
    """
    index_path = tmp_path / "launch.download.json"
    index_path.write_text(json.dumps(download_doc()), encoding="utf-8")
    return {"cache_dir": cache_root / "bundle", "index_path": index_path}


@pytest.fixture
def hostile_server(repo_root: Path) -> Iterator[SimpleNamespace]:
    """另一端口上的「外部站点」(提供 ``tests/fixtures/hostile.html``)。

    跨源写入用例需要一个**真实存在但来源不同**的 Origin;本夹具用一个独立
    端口的 HTTP 服务提供那份页面,``yield`` 后关闭(不留孤儿服务)。

    Args:
        repo_root: 仓库根(页面文件在 ``tests/fixtures/`` 下)。

    Yields:
        SimpleNamespace: ``origin``(``http://127.0.0.1:<port>``)与 ``port``。
    """
    page = (repo_root / "tests" / "fixtures" / "hostile.html").read_bytes()

    class _Handler(BaseHTTPRequestHandler):
        """只回一份固定页面的最小处理器(外部站点的替身)。"""

        def do_GET(self) -> None:
            """任何路径都返回同一份页面(不含敏感数据,无需路由)。

            Returns:
                None
            """
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, format: str, *args) -> None:
            """吞掉访问日志(测试输出保持干净)。

            Args:
                format: 日志格式串(未使用)。
                *args: 日志参数(未使用)。

            Returns:
                None
            """
            return None

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    httpd.daemon_threads = True
    port = int(httpd.server_address[1])
    thread = threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.05},
        name="hostile-site", daemon=True,
    )
    thread.start()
    try:
        yield SimpleNamespace(origin=f"http://127.0.0.1:{port}", port=port)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5.0)

"""主服务任务 API 用例:payload 校验、任务生命周期、校验端点与安全矩阵。

任务 API 由主服务内嵌提供:写端点拒跨站信号,请求体上限 64 KiB。
"""

import json
from types import SimpleNamespace

import pytest

from collector import wizard as wizard_module
from collector.pipeline import Cancelled, Scope
from collector.tasks import TaskManager
from collector.wizard import discover_game_ids, make_runner, validate_payload
from host.server import LibraryHost
from tests.fake_plugins import MODULES
from tests.helpers import get, post, raw, raw_get


def _stub_runner(payload: dict, on_progress, should_cancel) -> str:
    """立即返回假代际 id 的 runner(不写盘、不联网)。"""
    return "g0042"


@pytest.fixture
def api_host(tmp_path, repo_root) -> LibraryHost:
    """装配任务子系统的主服务(``verify_fn`` 未配置;写盘用例的安全网)。"""
    host = LibraryHost(
        tmp_path, repo_root / "viewer", games_root=repo_root / "games",
        tasks=TaskManager(_stub_runner), allowed_games={"tskx"},
    )
    host.start()
    try:
        yield host
    finally:
        host.stop()


@pytest.fixture
def api_host_with_library(api_host, tmp_library_with_g0001) -> LibraryHost:
    """同一服务,``verify_fn`` 指向真库校验(校验返回报告用例用)。"""
    from core.library.manifest import read_manifest
    from core.library.verify import verify_generation

    def verify(game: str):
        """校验该游戏当前激活代际(与 dsv verify 同口径)。"""
        current = read_manifest(tmp_library_with_g0001)
        item = next((g for g in current.games if g.id == game), None) if current else None
        if item is None:
            from core.library.verify import VerifyReport
            return VerifyReport(ok=False, checked=0, failures=["未找到当前代际"], warnings=[])
        return verify_generation(tmp_library_with_g0001, game, item.generation)

    api_host.verify_fn = verify
    return api_host


def _own_origin(target) -> str:
    """按端口拼本服务来源(同源正例用)。"""
    return f"http://127.0.0.1:{target.port if hasattr(target, 'port') else target}"


def test_payload_validation_rejects_unknown_keys_and_bad_types(api_host):
    """未知键、类型不符、越界、缺 game 一律 400(不静默用缺省值兜底)。"""
    for bad in (
        {"game": "tskx", "nope": 1},
        {"game": 1},
        {"limit": "many"},
        {"game": "tskx", "limit": -2},
        {},
    ):
        assert post(api_host, "/api/tasks", bad).status == 400


def test_unregistered_game_is_rejected_not_silently_accepted(api_host):
    """未注册游戏 → 400(fail-closed:allowed_games 为空集时任何游戏都拒)。"""
    assert post(api_host, "/api/tasks", {"game": "not-a-game"}).status == 400


def test_verify_endpoint_returns_report(api_host_with_library):
    """``/api/verify`` 返回 ``{"ok","failures"}`` 两字段报告。"""
    body = json.loads(post(api_host_with_library, "/api/verify", {"game": "tskx"}).body)
    assert set(body) == {"ok", "failures"} and body["ok"] is True


def test_verify_without_verify_fn_is_503_not_fake_success(api_host):
    """``verify_fn`` 未配置 → 503(不假装成功)。"""
    assert post(api_host, "/api/verify", {"game": "tskx"}).status == 503


def test_task_status_uses_lowercase_wire(api_host):
    """任务状态线上形状是**小写字符串**。"""
    tid = json.loads(
        post(api_host, "/api/tasks", {"game": "tskx", "groups": ["BGM_A001"]}).body
    )["id"]
    assert json.loads(get(api_host, f"/api/tasks/{tid}").body)["state"] in {
        "pending", "running", "done", "failed", "cancelled",
    }


def test_validate_payload_applies_defaults_and_boundaries():
    """缺省值与边界:``limit`` 取 -1 / 0 / 大值合法;其余越界一律 ``ValueError``。"""
    assert validate_payload({"game": "tskx"}, {"tskx"}) == {
        "game": "tskx",
        "action": "",
        "groups": [],
        "sections": [],
        "kinds": [],
        "prefixes": [],
        "alternatives": [],
        "limit": 1,
        "quality": "HighQuality",
        "layer": "general",
        "allow_version_change": False,
        "overlay": False,
    }
    assert validate_payload({"game": "tskx", "overlay": True}, {"tskx"})["overlay"] is True
    for limit in (-1, 0, 10**9):
        assert validate_payload({"game": "tskx", "limit": limit}, {"tskx"})["limit"] == limit
    assert validate_payload(
        {"game": "tskx", "kinds": ["story", "story"]}, {"tskx"}
    )["kinds"] == ["story", "story"]
    for bad in (
        {"game": "tskx", "limit": True},
        {"game": "tskx", "limit": -2},
        {"game": "tskx", "quality": "Best"},
        {"game": "tskx", "layer": ""},
        {"game": "tskx", "groups": [""]},
        {"game": "tskx", "groups": "a"},
        {"game": "tskx", "sections": [1]},
        {"game": "tskx", "kinds": None},
        {"game": "tskx", "kinds": "story"},
        {"game": "tskx", "kinds": [1]},
        {"game": "tskx", "kinds": [""]},
        {"game": "tskx", "prefixes": None},
        {"game": "tskx", "prefixes": "Assets/AssetBundles/"},
        {"game": "tskx", "prefixes": [1]},
        {"game": "tskx", "prefixes": [""]},
        {"game": "tskx", "prefixes": ["AssetBundles/Stills/"]},
        {"game": "tskx", "prefixes": ["assets/AssetBundles/"]},
        {"game": "tskx", "prefixes": ["Assets"]},
        {"game": "tskx", "alternatives": None},
        {"game": "tskx", "alternatives": "x"},
        {"game": "tskx", "alternatives": [1]},
        {"game": "tskx", "alternatives": [{}]},
        {"game": "tskx", "alternatives": [{"unknown": []}]},
        {"game": "tskx", "alternatives": [{"sections": [""]}]},
        {"game": "tskx", "alternatives": [{"prefixes": ["AssetBundles/"]}]},
        {"game": "tskx", "allow_version_change": "yes"},
        {"game": "tskx", "overlay": "yes"},
        {"game": "tskx", "overlay": True, "action": "update", "update_mode": "full"},
        {"game": "tskx", "repair_missing": "yes"},
        {"game": ""},
        {"game": "other"},
    ):
        with pytest.raises(ValueError):
            validate_payload(bad, {"tskx"})
    with pytest.raises(ValueError):
        validate_payload([], {"tskx"})


def test_validate_payload_repair_accepts_only_game_and_action():
    assert validate_payload({"game": "tskx", "action": "repair"}, {"tskx"}) == {
        "action": "repair",
        "game": "tskx",
    }
    for field, value in (
        ("story_keys", ["story-1"]),
        ("groups", ["group-1"]),
        ("kinds", ["story"]),
        ("overlay", True),
    ):
        with pytest.raises(ValueError, match="action=repair 不接受"):
            validate_payload(
                {"game": "tskx", "action": "repair", field: value}, {"tskx"}
            )


def test_validate_payload_repair_missing_is_opt_in_boolean():
    """``repair_missing`` 只在显式传 true 时下发,缺省不改 payload 形状。"""
    assert validate_payload({"game": "tskx", "repair_missing": True}, {"tskx"})["repair_missing"] is True
    assert "repair_missing" not in validate_payload({"game": "tskx"}, {"tskx"})


def test_validate_payload_accepts_assets_prefixes_in_order():
    """``prefixes`` 是字符串数组,每项以 ``Assets/`` 开头;顺序与重复原样保留。"""
    got = validate_payload(
        {
            "game": "tskx",
            "prefixes": [
                "Assets/",
                "Assets/AssetBundles/Sound/Voice/ImportChara/1001001/",
                "Assets/AssetBundles/Sound/Voice/ImportChara/1001001/",
            ],
        },
        {"tskx"},
    )
    assert got["prefixes"] == [
        "Assets/",
        "Assets/AssetBundles/Sound/Voice/ImportChara/1001001/",
        "Assets/AssetBundles/Sound/Voice/ImportChara/1001001/",
    ]


def test_tasks_api_accepts_delete_and_rejects_invalid_delete_payload(api_host, monkeypatch):
    """HTTP 任务 API 对删除能力做校验，合法请求进入既有任务队列。"""
    from core import registry

    module = SimpleNamespace(
        validate_delete_selection=lambda characters, stories: None,
        plan_delete=lambda *args, **kwargs: {},
        build_derived=lambda *args, **kwargs: {},
        filter_delete_artifacts=lambda *args, **kwargs: {},
        filter_delete_overlay=lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(registry, "load_game_modules", lambda *args, **kwargs: {"tskx": module})

    invalid = post(api_host, "/api/tasks", {
        "game": "tskx", "action": "delete", "delete_characters": [],
        "delete_stories": [],
    })
    accepted = post(api_host, "/api/tasks", {
        "game": "tskx", "action": "delete",
        "delete_characters": ["alice"], "delete_stories": ["story-1"],
    })

    assert invalid.status == 400
    assert json.loads(accepted.body)["id"]
    assert accepted.status == 202


def test_validate_payload_accepts_alternatives_and_full_update_rejects_them():
    """候选组原样归一化;完整更新仍要求全范围,不能带候选组。"""
    got = validate_payload(
        {
            "game": "tskx",
            "alternatives": [
                {"sections": ["story-script", "story-s"]},
                {"prefixes": ["Assets/Icon/Chara/"]},
            ],
        },
        {"tskx"},
    )
    assert got["alternatives"] == [
        {"sections": ["story-script", "story-s"]},
        {"prefixes": ["Assets/Icon/Chara/"]},
    ]
    with pytest.raises(ValueError):
        validate_payload(
            {
                "game": "tskx",
                "action": "update",
                "update_mode": "full",
                "allow_version_change": True,
                "limit": 0,
                "quality": "all",
                "layer": "all",
                "alternatives": [{"sections": ["story-script"]}],
            },
            {"tskx"},
        )


def test_validate_payload_import_merges_duplicate_character_categories():
    """导入选择按角色合并分类;未知分类、空选择与未知游戏一律拒绝。"""
    got = validate_payload(
        {
            "game": "dotabyss",
            "action": "import",
            "package_path": " D:\\pkg\\dotabyss.zip ",
            "import_selection": {
                "characters": [
                    {"id": "1001", "categories": ["voice", "story"]},
                    {"id": "1001", "categories": ["story", "r18"]},
                    {"id": "1002", "categories": ["sprites"]},
                ],
                "story_groups": ["side", "main", "side"],
                "ui": True,
            },
            "delete_package": True,
        },
        {"dotabyss"},
        module_resolver=MODULES.get,
    )
    assert got == {
        "action": "import",
        "game": "dotabyss",
        "package_path": "D:\\pkg\\dotabyss.zip",
        "import_selection": {
            "characters": [
                {"id": "1001", "categories": ["voice", "story", "r18"]},
                {"id": "1002", "categories": ["sprites"]},
            ],
            "story_groups": ["main", "side"],
            "ui": True,
        },
        "delete_package": True,
    }

    for payload in (
        {"game": "tskx", "action": "import", "package_path": "x", "import_selection": {
            "characters": [{"id": "1", "categories": ["voice"]}],
            "story_groups": [], "ui": False,
        }},
        {"game": "dotabyss", "action": "import", "package_path": "", "import_selection": {
            "characters": [{"id": "1", "categories": ["voice"]}],
            "story_groups": [], "ui": False,
        }},
        {"game": "dotabyss", "action": "import", "package_path": "x", "import_selection": {
            "characters": [], "story_groups": [], "ui": False,
        }},
        {"game": "dotabyss", "action": "import", "package_path": "x", "import_selection": {
            "characters": [{"id": "1", "categories": ["photos"]}],
            "story_groups": [], "ui": False,
        }},
        {"game": "dotabyss", "action": "import", "package_path": "x", "import_selection": {
            "characters": [], "story_groups": [], "ui": True,
        }, "story_keys": ["hmr_1"]},
        {"game": "dotabyss", "action": "import", "package_path": "x", "import_selection": {
            "characters": [], "story_groups": ["unknown"], "ui": False,
        }},
        {"game": "dotabyss", "action": "import", "package_path": "x", "import_selection": {
            "characters": [], "public": True,
        }},
        {"game": "dotabyss", "package_path": "x", "import_selection": {
            "characters": [{"id": "1", "categories": ["voice"]}],
            "story_groups": [], "ui": False,
        }},
    ):
        with pytest.raises(ValueError):
            validate_payload(payload, {"dotabyss"}, module_resolver=MODULES.get)


def test_validate_payload_story_keys_requires_dotabyss_exclusive_scope():
    """``story_keys`` 只用于 DOTABYSS 的普通采集,不能与其它范围条件或动作混用。"""
    got = validate_payload(
        {
            "game": "dotabyss",
            "story_keys": ["hmr_1", "hmr_1"],
            "limit": 0,
            "quality": "all",
            "layer": "all",
        },
        {"dotabyss"},
        module_resolver=MODULES.get,
    )
    assert got["story_keys"] == ["hmr_1", "hmr_1"]
    assert got["limit"] == 0
    assert got["quality"] == "all"
    assert got["layer"] == "all"

    for payload in (
        {"game": "tskx", "story_keys": ["hmr_1"], "limit": 0, "quality": "all", "layer": "all"},
        {"game": "dotabyss", "story_keys": ["hmr_1"], "limit": 1, "quality": "all", "layer": "all"},
        {"game": "dotabyss", "story_keys": ["hmr_1"], "groups": ["g"], "limit": 0, "quality": "all", "layer": "all"},
        {"game": "dotabyss", "action": "update", "story_keys": ["hmr_1"], "limit": 0, "quality": "all", "layer": "all"},
    ):
        with pytest.raises(ValueError):
            validate_payload(
                payload, {"dotabyss", "tskx"}, module_resolver=MODULES.get
            )






def test_api_tasks_accepts_prefixes_and_rejects_non_assets_prefix(api_host):
    """HTTP 层:合法前缀 → 202;不以 ``Assets/`` 开头 → 400(不静默收下)。"""
    assert post(api_host, "/api/tasks", {
        "game": "tskx",
        "prefixes": ["Assets/AssetBundles/Stills/st_1001001/"],
    }).status == 202
    assert post(api_host, "/api/tasks", {
        "game": "tskx",
        "prefixes": ["AssetBundles/Stills/"],
    }).status == 400


def test_discover_game_ids_scans_game_json(tmp_path, repo_root):
    """``discover_game_ids`` 只认 ``<id>/game.json``;目录缺失或只有空目录 → 空集。"""
    assert discover_game_ids(repo_root / "games") == set()
    assert discover_game_ids(tmp_path / "missing") == set()
    only_dir = tmp_path / "games"
    (only_dir / "ghost").mkdir(parents=True)
    assert discover_game_ids(only_dir) == set()
    (only_dir / "demo").mkdir()
    (only_dir / "demo" / "game.json").write_text("{}", encoding="utf-8")
    assert discover_game_ids(only_dir) == {"demo"}


def test_api_games_lists_allowed_games(api_host):
    """``GET /api/games`` 返回本实例允许的游戏 id(下拉的唯一来源)。"""
    assert json.loads(get(api_host, "/api/games").body) == {"games": ["tskx"]}


def test_unknown_task_id_is_404(api_host):
    """未知任务 id:读取与取消都是 404(fail-closed,不谎报成功)。"""
    assert get(api_host, "/api/tasks/nope").status == 404
    assert post(api_host, "/api/tasks/nope/cancel", {}).status == 404


def test_api_absent_without_task_subsystem(host):
    """未装配 ``tasks`` 的服务(旧构造):``/api/**`` 一律 404(fail-closed)。"""
    assert get(host, "/api/games").status == 404
    assert get(host, "/api/tasks").status == 404
    assert post(host, "/api/tasks", {"game": "tskx"}).status == 404


# --- 安全矩阵 ----------------------------------------------------------


def test_external_origin_write_rejected(api_host):
    """外来 ``Origin`` 的写请求一律 403(浏览器跨站 POST 必带 Origin)。"""
    assert raw(
        api_host, "POST", "/api/tasks", body=json.dumps({"game": "tskx"}),
        headers={"Origin": "http://evil.example"},
    ).status == 403


def test_cross_site_fetch_site_rejected(api_host):
    """``Sec-Fetch-Site: cross-site`` 也是跨站信号 → 403。"""
    assert raw(
        api_host, "POST", "/api/tasks", body=json.dumps({"game": "tskx"}),
        headers={"Sec-Fetch-Site": "cross-site"},
    ).status == 403


def test_same_origin_origin_accepted(api_host):
    """``Origin`` 等于本服务来源 → 放行(同源页面的正常写入)。"""
    assert raw(
        api_host, "POST", "/api/tasks", body=json.dumps({"game": "tskx"}),
        headers={"Origin": _own_origin(api_host), "Content-Type": "application/json"},
    ).status == 202


def test_tools_without_browser_signals_are_allowed(api_host):
    """本地工具(不带 Origin/Sec-Fetch-Site)放行:服务只绑回环,Host 校验兜底。"""
    assert post(api_host, "/api/tasks", {"game": "tskx"}).status == 202


def test_task_start_accepts_second_task_for_same_game(api_host):
    """同一游戏的后续任务可以创建,由任务管理器排队执行。"""
    first = post(api_host, "/api/tasks", {"game": "tskx", "groups": ["BGM_A001"]})
    second = post(api_host, "/api/tasks", {"game": "tskx", "groups": ["BGM_A002"]})
    assert first.status == 202
    assert second.status == 202
    assert json.loads(first.body)["id"] != json.loads(second.body)["id"]


def test_hostile_page_from_other_origin_cannot_write(api_host, hostile_server):
    """另一端口上的外部站点写不进去,任务列表保持为空。"""
    for path, body in [
        ("/api/tasks", {"game": "tskx"}),
        ("/api/tasks/x/cancel", {}),
        ("/api/verify", {"game": "tskx"}),
    ]:
        assert raw(
            api_host, "POST", path, body=json.dumps(body),
            headers={"Origin": hostile_server.origin},
        ).status == 403
    assert api_host.tasks.list() == []


def test_get_on_write_endpoint_is_405(api_host):
    """GET 不得产生副作用:写端点上的 GET 一律 405。"""
    assert get(api_host, "/api/verify").status == 405


def test_unregistered_write_paths_are_404(api_host):
    """未登记的写路径 → 404(来源合法也一样)。"""
    for path in ("/api/import", "/api/activate", "/api/collect"):
        assert raw(api_host, "POST", path, body=b"{}", headers={"Origin": _own_origin(api_host)}).status == 404


def test_body_over_limit_rejected(api_host):
    """请求体上限 64 KiB,超限 → 413。"""
    assert raw(
        api_host, "POST", "/api/tasks", body=b"x" * (64 * 1024 + 1),
        headers={"Origin": _own_origin(api_host)},
    ).status == 413


def test_body_must_be_json_object(api_host):
    """非 JSON / 非 JSON 对象的请求体 → 400。"""
    assert raw(api_host, "POST", "/api/tasks", body=b"[1]", headers={}).status == 400
    assert raw(api_host, "POST", "/api/tasks", body=b"not-json", headers={}).status == 400


def test_host_header_validation(api_host):
    """``Host`` 必须是本机回环名(防 DNS rebinding)。"""
    assert raw_get(api_host, "/", host_header="evil.example").status == 403


# --- runner 单元(与传输层无关,原样保留) ---------------------------------------


def _record_collect(monkeypatch, record: dict) -> None:
    """把 ``collector.wizard.collect`` 换成记录实参的假实现。"""

    def fake_collect(library_root, game_id, scope, cdn, cache_dir, index_path, **kwargs):
        """记录全部实参并返回假索引。"""
        record.update({
            "library_root": library_root,
            "game_id": game_id,
            "scope": scope,
            "cdn": cdn,
            "cache_dir": cache_dir,
            "index_path": index_path,
            **kwargs,
        })
        return SimpleNamespace(generation="g0042")

    monkeypatch.setattr(wizard_module, "collect", fake_collect)


def test_make_runner_maps_payload_to_scope_and_passes_callbacks(monkeypatch, tmp_path):
    """runner 把 payload 映射成 ``Scope``,``on_progress``/``should_cancel`` 原样透传。"""
    record: dict = {}
    _record_collect(monkeypatch, record)
    sentinel = object()
    runner = make_runner(
        library_root=tmp_path,
        cache_dir=tmp_path / "cache",
        index_path=tmp_path / "index.json",
        games_root=tmp_path / "games",
        cdn="https://cdn.invalid/",
        opener=sentinel,
    )
    events: list = []

    def on_progress(event):
        """记录一次进度事件(测试用回调)。"""
        events.append(event)

    def should_cancel() -> bool:
        """永不取消(测试用谓词)。"""
        return False

    generation = runner(
        {
            "game": "tskx",
            "groups": ["g1"],
            "sections": ["stills"],
            "kinds": ["story", "STORY"],
            "prefixes": ["Assets/AssetBundles/Stills/st_1001001/"],
            "limit": 3,
            "quality": "LowQuality",
            "layer": "adult",
            "allow_version_change": True,
        },
        on_progress,
        should_cancel,
    )
    assert generation == "g0042"
    assert record["scope"] == Scope(
        ["g1"], ["stills"], 3, "LowQuality", "adult", ["story", "STORY"],
        ("Assets/AssetBundles/Stills/st_1001001/",),
    )
    assert record["game_id"] == "tskx" and record["cdn"] == "https://cdn.invalid/"
    assert record["opener"] is sentinel
    assert record["on_progress"] is on_progress and record["should_cancel"] is should_cancel
    assert record["allow_version_change"] is True


def test_make_runner_reads_download_workers_per_task(monkeypatch, tmp_path):
    """并发数允许传可调用对象:每个任务开始时取最新值,运行中改设置即生效。"""
    record: dict = {}
    _record_collect(monkeypatch, record)
    current = {"workers": 4}
    runner = make_runner(
        library_root=tmp_path,
        cache_dir=tmp_path / "cache",
        index_path=tmp_path / "index.json",
        games_root=tmp_path / "games",
        cdn="https://cdn.invalid/",
        download_workers=lambda: current["workers"],
    )

    def run_once() -> None:
        """跑一次最小 payload 的 runner。"""
        runner({"game": "tskx"}, lambda _event: None, lambda: False)

    run_once()
    assert record["download_workers"] == 4
    current["workers"] = 16
    run_once()
    assert record["download_workers"] == 16


def test_refresh_index_manifest_passes_fresh_install_only_when_supported(
    monkeypatch, tmp_path
):
    """首次安装标记只传给声明了该参数的插件，旧签名仍能调用。"""
    calls: list[dict] = []

    class _Entry:
        """只实现可选清单刷新能力的模块替身。"""

        def refresh_download_manifest(
            self, cdn, cache_dir, index_path, *, on_progress=None, fresh_install=False
        ):
            """记录本轮刷新收到的参数。"""
            calls.append({"cdn": cdn, "fresh_install": fresh_install})
            return "noop", {}, None

    class _LegacyEntry:
        """沿用旧签名、没有 fresh_install 参数的模块替身。"""

        def refresh_download_manifest(
            self, cdn, cache_dir, index_path, *, on_progress=None
        ):
            """记录旧签名仍被原样调用。"""
            calls.append({"cdn": cdn, "fresh_install": None})
            return "legacy", {}, None

    for entry, label in ((_Entry(), "new"), (_LegacyEntry(), "legacy")):
        monkeypatch.setattr(
            wizard_module, "load_game_modules", lambda root, entry=entry: {"dotabyss": entry}
        )
        conclusion = wizard_module.refresh_index_manifest(
            "dotabyss",
            "https://cdn.invalid/",
            tmp_path,
            tmp_path / "index.json",
            games_root=tmp_path / "games",
            fresh_install=True,
        )
        assert conclusion in {"noop", "legacy"}
        assert calls[-1]["cdn"] == "https://cdn.invalid/"
        assert calls[-1]["fresh_install"] is (True if label == "new" else None)


def test_refresh_index_manifest_backfills_digests_from_active_index(
    monkeypatch, tmp_path
):
    """插件重建清单后从当前索引补摘要，避免规则升级触发整库重下。"""
    index_path = tmp_path / "index.json"
    document = {
        "game": "dotabyss",
        "rules_version": 4,
        "source_asset_version": "15634",
        "catalog_hash": "a" * 64,
        "entries": [{
            "key": "asset-key",
            "bundle_refs": [{"name": "bundle-a", "sha256": ""}],
        }],
    }

    class _Entry:
        """插件刷新只返回按 catalog 重建的清单，不带 bundle 摘要。"""

        def refresh_download_manifest(
            self, cdn, cache_dir, index_path, *, on_progress=None
        ):
            """返回待补摘要的清单对象。"""
            return "已是最新 15634", document, None

    def fill(library_root, game, doc, **kwargs):
        """模拟从 active index 找到同身份的 bundle 摘要。"""
        doc["entries"][0]["bundle_refs"][0]["sha256"] = "b" * 64
        return 1

    events = []
    monkeypatch.setattr(
        wizard_module, "load_game_modules", lambda root: {"dotabyss": _Entry()}
    )
    monkeypatch.setattr(wizard_module, "_fill_index_digests", fill)

    conclusion = wizard_module.refresh_index_manifest(
        "dotabyss",
        "https://cdn.invalid/",
        tmp_path / "cache",
        index_path,
        games_root=tmp_path / "games",
        library_root=tmp_path / "library",
        on_progress=events.append,
    )

    assert conclusion == "已是最新 15634"
    written = json.loads(index_path.read_text(encoding="utf-8"))
    assert written["entries"][0]["bundle_refs"][0]["sha256"] == "b" * 64
    assert any(
        str(getattr(event, "message", "")).startswith("从当前索引补入")
        for event in events
    )


def test_refresh_index_manifest_generic_path_writes_rebuilt_document(
    monkeypatch, tmp_path
):
    """没有专用刷新流程的插件走通用快照路径，重建后必须真正写入清单。"""
    index_path = tmp_path / "index.json"

    class _Catalog:
        """只提供 ``keys`` 三段式列表的 catalog 替身。"""

        keys = ((1, "str", "asset-key"),)

    class _Plan:
        """没有跳过任何键的下载计划替身。"""

        skipped = 0

    class _Entry:
        """只具备通用快照能力的模块替身。"""

        def fetch_snapshot(self, cdn, cache_dir, opener, refresh=False):
            """返回不联网的最小快照。"""
            return {"main_bytes": b"main", "sound_bytes": b"sound", "hash_text": "a" * 64}

        def asset_version(self, main_bytes, sound_bytes):
            """返回新的官方资源版本。"""
            return "v2"

        def parse_catalogs(self, main_bytes, sound_bytes):
            """返回一条可下载的目录键。"""
            return _Catalog()

        def plan_for_keys(self, catalog, keys):
            """接受全部目录键。"""
            return _Plan()

        def build_download_manifest(self, snapshot, plan, skipped):
            """按官方身份重建下载清单。"""
            return {
                "game": "tskx",
                "source_asset_version": "v2",
                "catalog_hash": "a" * 64,
                "entries": [{"key": "asset-key", "bundle_refs": []}],
            }

    monkeypatch.setattr(
        wizard_module, "load_game_modules", lambda root: {"tskx": _Entry()}
    )

    conclusion = wizard_module.refresh_index_manifest(
        "tskx",
        "https://cdn.invalid/",
        tmp_path / "cache",
        index_path,
        games_root=tmp_path / "games",
    )

    assert conclusion == "无 → v2"
    written = json.loads(index_path.read_text(encoding="utf-8"))
    assert written["source_asset_version"] == "v2"
    assert [row["key"] for row in written["entries"]] == ["asset-key"]


def test_refresh_index_manifest_inherits_digest_across_versions(monkeypatch, tmp_path):
    """官方升版后同名 bundle 的旧摘要仍要继承,并标记为继承值。"""
    index_path = tmp_path / "index.json"
    index_path.write_text(json.dumps({
        "game": "tskx",
        "source_asset_version": "v1",
        "catalog_hash": "h1",
        "entries": [{
            "key": "asset-key",
            "bundle_refs": [{"name": "b1", "bytes": 10, "sha256": "a" * 64}],
        }],
    }), encoding="utf-8")

    class _Catalog:
        """只提供 ``keys`` 三段式列表的 catalog 替身。"""

        keys = ((1, "str", "asset-key"),)

    class _Plan:
        """没有跳过任何键的下载计划替身。"""

        skipped = 0

    class _Entry:
        """通用快照与清单重建能力的模块替身。"""

        def fetch_snapshot(self, cdn, cache_dir, opener, refresh=False):
            """返回不联网的最小快照。"""
            return {"main_bytes": b"main", "sound_bytes": b"sound", "hash_text": "h2"}

        def asset_version(self, main_bytes, sound_bytes):
            """返回新的官方资源版本。"""
            return "v2"

        def parse_catalogs(self, main_bytes, sound_bytes):
            """返回一条可下载的目录键。"""
            return _Catalog()

        def plan_for_keys(self, catalog, keys):
            """接受全部目录键。"""
            return _Plan()

        def build_download_manifest(self, snapshot, plan, skipped):
            """重建清单时不带官方 bundle 摘要。"""
            return {
                "game": "tskx",
                "source_asset_version": "v2",
                "catalog_hash": "h2",
                "entries": [{
                    "key": "asset-key",
                    "bundle_refs": [{"name": "b1", "bytes": 0, "sha256": ""}],
                }],
            }

    monkeypatch.setattr(
        wizard_module, "load_game_modules", lambda root: {"tskx": _Entry()}
    )

    wizard_module.refresh_index_manifest(
        "tskx", "https://cdn.invalid/", tmp_path / "cache", index_path,
        games_root=tmp_path / "games",
    )

    ref = json.loads(index_path.read_text(encoding="utf-8"))["entries"][0]["bundle_refs"][0]
    assert ref["sha256"] == "a" * 64
    assert ref["bytes"] == 10
    assert ref["sha256Inherited"] is True


def test_refresh_index_manifest_times_out_generic_snapshot(monkeypatch, tmp_path):
    """通用 fetch_snapshot 的 opener 带超时，官方清单卡住时任务以失败退出。"""
    seen: dict[str, float | None] = {}

    class _Entry:
        """只有通用快照能力、没有专用清单刷新流程的模块替身。"""

        def fetch_snapshot(self, cdn, cache_dir, opener, refresh=False):
            """按 TSKX 的方式调用 opener；超时由主程序补上。"""
            opener.open(object())
            raise AssertionError("超时 opener 应直接抛错")

        def asset_version(self, main_bytes, sound_bytes):
            """快照超时前不会被调用，保留最小实现满足签名检查。"""
            return "v1"

    class _Opener:
        """记录超时参数后抛出超时错误的 opener 替身。"""

        def open(self, request, timeout=None):
            """记录调用方传入的超时并模拟网络超时。"""
            seen["timeout"] = timeout
            raise TimeoutError("timed out")

    monkeypatch.setattr(
        wizard_module, "load_game_modules", lambda root: {"tskx": _Entry()}
    )
    with pytest.raises(TimeoutError, match="timed out"):
        wizard_module.refresh_index_manifest(
            "tskx",
            "https://cdn.invalid/",
            tmp_path / "cache",
            tmp_path / "index.json",
            opener=_Opener(),
            games_root=tmp_path / "games",
        )
    assert seen["timeout"] == wizard_module.MANIFEST_NETWORK_TIMEOUT


def test_refresh_index_manifest_cancels_before_network(monkeypatch, tmp_path):
    """取消请求在拉官方清单前生效，任务落成 cancelled 而不是继续卡住。"""

    class _Entry:
        """一旦进入快照读取就说明取消检查没生效。"""

        def fetch_snapshot(self, cdn, cache_dir, opener, refresh=False):
            """取消检查应在调用前抛出。"""
            raise AssertionError("取消后不应再读取官方清单")

    monkeypatch.setattr(
        wizard_module, "load_game_modules", lambda root: {"tskx": _Entry()}
    )
    with pytest.raises(Cancelled):
        wizard_module.refresh_index_manifest(
            "tskx",
            "https://cdn.invalid/",
            tmp_path / "cache",
            tmp_path / "index.json",
            games_root=tmp_path / "games",
            should_cancel=lambda: True,
        )


def test_refresh_index_manifest_cancels_during_response_read(monkeypatch, tmp_path):
    """官方响应读到一半取消时立即中断，不把整份清单读完。"""

    class _Response:
        """按块返回响应体，记录实际读取次数。"""

        def __init__(self):
            self.reads = 0

        def read(self, amt=None):
            self.reads += 1
            return b"x"

        def close(self):
            pass

    class _Opener:
        """返回可读响应的 opener 替身。"""

        def __init__(self):
            self.response = _Response()

        def open(self, request, timeout=None):
            return self.response

    class _Entry:
        """用 opener 连续读响应，模拟 fetch_snapshot 的整份读取。"""

        def fetch_snapshot(self, cdn, cache_dir, opener, refresh=False):
            with opener.open(object()) as response:
                response.read()
            raise AssertionError("响应读取应在取消时中断")

        def asset_version(self, main_bytes, sound_bytes):
            """取消前不会走到这里。"""
            return "v1"

    calls = {"count": 0}

    def should_cancel() -> bool:
        """前两次块间检查返回否，之后请求取消。"""
        calls["count"] += 1
        return calls["count"] > 2

    opener = _Opener()
    monkeypatch.setattr(
        wizard_module, "load_game_modules", lambda root: {"tskx": _Entry()}
    )
    with pytest.raises(Cancelled):
        wizard_module.refresh_index_manifest(
            "tskx",
            "https://cdn.invalid/",
            tmp_path / "cache",
            tmp_path / "index.json",
            opener=opener,
            games_root=tmp_path / "games",
            should_cancel=should_cancel,
        )
    assert opener.response.reads <= 2


def test_make_runner_marks_first_install_manifest_refresh(monkeypatch, tmp_path):
    """安装任务给清单刷新传 fresh_install，更新任务不传。"""
    calls: list[bool | None] = []

    class _Entry:
        """记录清单刷新标记的模块替身。"""

        def refresh_download_manifest(
            self, cdn, cache_dir, index_path, *, on_progress=None, fresh_install=False
        ):
            """记录本轮是否按首次安装处理。"""
            calls.append(fresh_install)
            return "noop", {}, None

    monkeypatch.setattr(
        wizard_module, "load_game_modules", lambda root: {"dotabyss": _Entry()}
    )
    _record_collect(monkeypatch, {})
    runner = make_runner(
        library_root=tmp_path,
        cache_dir=tmp_path / "cache",
        index_path=tmp_path / "index.json",
        games_root=tmp_path / "games",
        cdn="https://cdn.invalid/",
        opener=object(),
    )
    runner({"game": "dotabyss", "action": "install"}, None, None)
    assert calls[-1] is True
    runner({"game": "dotabyss", "action": "update"}, None, None)
    assert calls[-1] is False


def test_make_runner_uses_game_collect_module_hook(monkeypatch, tmp_path):
    """游戏模块可提供 build_collect_module 钩子,runner 把它交给 collect。"""
    record: dict = {}
    _record_collect(monkeypatch, record)
    sentinel = object()
    index_path = tmp_path / "index.json"
    index_path.write_text(
        json.dumps({"game": "tskx", "entries": []}), encoding="utf-8"
    )

    class _Entry:
        """只实现钩子的模块替身。"""

        def build_collect_module(self, *, index_path, cache_dir, cdn, document=None):
            """返回哨兵模块,记录调用参数。"""
            record["hook"] = (index_path, cache_dir, cdn)
            record["hook_document"] = document
            return sentinel

    monkeypatch.setattr(
        wizard_module, "load_game_modules", lambda root: {"tskx": _Entry()}
    )
    runner = make_runner(
        library_root=tmp_path,
        cache_dir=tmp_path / "cache",
        index_path=index_path,
        games_root=tmp_path / "games",
        cdn="https://cdn.invalid/",
    )
    runner({"game": "tskx"}, None, None)
    assert record["module"] is sentinel
    assert record["hook"][2] == "https://cdn.invalid/"
    # 同一份解析结果同时交给模块装配与采集，不再各自读盘。
    assert record["hook_document"] is record["document"]
    assert record["document"] == {"game": "tskx", "entries": []}




# --- 设置与会话 -----------------------------------------------------


@pytest.fixture
def settings_host(tmp_path, repo_root, monkeypatch) -> LibraryHost:
    """装配设置读写的服务(设置文件指到临时目录,不碰真实用户数据)。"""
    from host.settings import Settings

    holder = {"current": Settings()}
    calls = {"applied": []}

    def reader():
        return holder["current"]

    def applier(next_settings):
        holder["current"] = next_settings
        calls["applied"].append(next_settings)
        return next_settings

    host = LibraryHost(
        tmp_path, repo_root / "viewer", games_root=repo_root / "games",
        tasks=TaskManager(_stub_runner), allowed_games={"tskx"},
        settings_reader=reader, settings_applier=applier,
    )
    host.start()
    try:
        yield host, holder, calls
    finally:
        host.stop()


def test_settings_read_returns_defaults(settings_host):
    """``GET /api/settings`` 返回当前设置(缺省端口 10721、局域网关、保留 7 天)。"""
    host, _, _ = settings_host
    doc = json.loads(get(host, "/api/settings").body)
    assert doc["schema"] == 1
    assert doc["port"] == 10721
    assert doc["lanEnabled"] is False
    assert doc["lanAddress"] == "0.0.0.0"
    assert doc["downloadWorkers"] == 16
    assert doc["taskRetentionDays"] == 7
    # 库位置只读:GET 仍返回,POST 拒绝(见下面的用例)。
    assert doc["libraryRoot"] == ""
    assert "keepGenerations" not in doc
    assert "updateRepo" not in doc


def test_settings_write_is_partial_update_and_applied(settings_host):
    """``POST /api/settings`` 只带要改的键;合并校验后交给 applier。"""
    host, _holder, calls = settings_host
    response = post(host, "/api/settings", {"lanAddress": "192.168.1.5"})
    assert response.status == 200
    doc = json.loads(response.body)
    assert doc["lanAddress"] == "192.168.1.5"
    assert doc["port"] == 10721  # 未提供的键保持不变
    assert doc["downloadWorkers"] == 16
    assert calls["applied"] and calls["applied"][-1].lan_address == "192.168.1.5"


def test_settings_write_updates_download_workers(settings_host):
    """下载并发数单独更新,不影响其它键。"""
    host, _, calls = settings_host
    response = post(host, "/api/settings", {"downloadWorkers": 16})
    assert response.status == 200
    doc = json.loads(response.body)
    assert doc["downloadWorkers"] == 16
    assert doc["port"] == 10721
    assert calls["applied"][-1].download_workers == 16


def test_settings_write_ignores_update_repo(settings_host):
    """更新源是构建常量，客户端提交 updateRepo 不会生效。"""
    host, _, calls = settings_host
    response = post(host, "/api/settings", {"updateRepo": "evil/repo"})
    assert response.status == 200
    assert "updateRepo" not in json.loads(response.body)
    assert not hasattr(calls["applied"][-1], "update_repo")


def test_settings_write_rejects_bad_values(settings_host):
    """非法端口/布尔/地址/并发数 → 400,不调用 applier。"""
    host, _, calls = settings_host
    for bad in ({"port": 70000}, {"port": "x"}, {"port": True},
                {"lanEnabled": "yes"}, {"lanAddress": ""},
                {"downloadWorkers": 0}, {"downloadWorkers": 40}):
        assert post(host, "/api/settings", bad).status == 400, bad
    assert calls["applied"] == []


def test_settings_write_updates_task_retention(settings_host):
    """任务保留天数单独更新;applier 拿到新值,其它键不动。"""
    host, holder, calls = settings_host
    response = post(host, "/api/settings", {"taskRetentionDays": 30})
    assert response.status == 200
    doc = json.loads(response.body)
    assert doc["taskRetentionDays"] == 30
    assert doc["port"] == 10721
    assert holder["current"].task_retention_days == 30
    assert calls["applied"][-1].task_retention_days == 30


def test_settings_rejects_retention_out_of_range(settings_host):
    """保留天数只接受 3-365 的整数;布尔、小数、字符串都不算整数。"""
    host, _, calls = settings_host
    for bad in (
        {"taskRetentionDays": 2},
        {"taskRetentionDays": 366},
        {"taskRetentionDays": True},
        {"taskRetentionDays": 7.5},
        {"taskRetentionDays": "7"},
    ):
        assert post(host, "/api/settings", bad).status == 400, bad
    assert calls["applied"] == []


def test_settings_rejects_library_root_change(settings_host):
    """``libraryRoot`` 不能经 ``/api/settings`` 修改,必须走存储接口。"""
    host, holder, calls = settings_host
    response = post(host, "/api/settings", {"libraryRoot": "D:/other-library"})
    assert response.status == 400
    assert "存储接口" in response.body.decode("utf-8")
    assert holder["current"].library_root == ""
    assert calls["applied"] == []


def test_settings_rejects_storage_root_change(settings_host):
    """``storageRoot`` 不能经 ``/api/settings`` 修改,必须走首次向导或 CLI。"""
    host, holder, calls = settings_host
    response = post(host, "/api/settings", {"storageRoot": "D:/other-storage"})
    assert response.status == 400
    assert "首次启动向导" in response.body.decode("utf-8")
    assert holder["current"].storage_root == ""
    assert calls["applied"] == []


def test_settings_endpoints_absent_without_wiring(api_host):
    """未装配设置的服务:读写都是 503(不假装成功)。"""
    assert get(api_host, "/api/settings").status == 503
    assert post(api_host, "/api/settings", {"port": 1}).status == 503


def test_library_endpoints_absent_without_service(api_host):
    """未装配存储位置服务时,``/api/library/*`` 明确 503。"""
    assert get(api_host, "/api/library/location").status == 503
    assert get(api_host, "/api/library/job").status == 503
    assert post(api_host, "/api/library/migrate", {"target": "D:/x"}).status == 503
    assert post(api_host, "/api/library/storage-migrate", {"target": "D:/x"}).status == 503


def test_library_endpoints_reject_lan_before_auth(api_host, monkeypatch):
    """局域网来源访问存储接口一律 403,即使没有凭证(不是 401)。"""
    from host.server import _RequestHandler

    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: False)
    for method, path, body in (
        ("GET", "/api/library/location", None),
        ("GET", "/api/library/job", None),
        ("POST", "/api/library/migrate", {"target": "D:/x"}),
        ("POST", "/api/library/adopt", {"path": "D:/x"}),
        ("POST", "/api/library/open", {}),
    ):
        response = get(api_host, path) if method == "GET" else post(api_host, path, body)
        assert response.status == 403, (method, path, response.status)


def test_session_reports_local_and_lan(api_host):
    """``/api/session``:回环来源 local=true、已认证,lan 反映开关。"""
    doc = json.loads(get(api_host, "/api/session").body)
    assert doc["local"] is True
    assert doc["lan"] is False
    assert doc["authenticated"] is True
    assert doc["passwordSet"] is False
    assert isinstance(doc["startedAt"], str) and doc["startedAt"]


def test_unauthenticated_lan_is_401(api_host, monkeypatch):
    """无凭证的局域网来源读与写都 401(路线 6.2;不再保留只读模式)。"""
    from host.server import _RequestHandler

    original = _RequestHandler._client_is_local

    def fake_local(self):
        return False

    monkeypatch.setattr(_RequestHandler, "_client_is_local", fake_local)
    try:
        assert post(api_host, "/api/tasks", {"game": "tskx"}).status == 401
        assert get(api_host, "/api/tasks").status == 401
    finally:
        monkeypatch.setattr(_RequestHandler, "_client_is_local", original)


def test_lan_host_header_allowed_when_enabled(tmp_path, repo_root):
    """局域网开启时 Host 白名单放宽到本机网卡地址(仍拒外来域名)。"""
    from host.netinfo import local_ipv4_addresses

    host = LibraryHost(
        tmp_path, repo_root / "viewer", games_root=repo_root / "games",
        tasks=TaskManager(_stub_runner), allowed_games={"tskx"},
        lan_enabled=True,
    )
    host.start()
    try:
        addresses = local_ipv4_addresses("0.0.0.0")
        if addresses:
            from tests.helpers import raw_get
            assert raw_get(host, "/", host_header=addresses[0]).status in (200, 404)
        # 外来域名无论开关都拒。
        from tests.helpers import raw_get
        assert raw_get(host, "/", host_header="evil.example").status == 403
    finally:
        host.stop()


def test_apps_endpoint_returns_reader_document(api_host):
    """``GET /api/apps`` 原样返回装配的列表文档。"""
    doc = {
        "apps": [{
            "id": "tskx", "name": "星骑士", "installed": False, "generation": None,
            "entries": None, "complete": None, "estimateBytes": None,
            "estimateSource": "unknown",
        }],
        "freeBytes": 1024,
        "libraryRoot": "/lib",
    }
    api_host.apps_reader = lambda: doc
    response = get(api_host, "/api/apps")
    assert response.status == 200
    assert json.loads(response.body) == doc


def test_apps_endpoint_without_reader_is_503(api_host):
    """未装配列表回调 → 503(不伪造空列表)。"""
    api_host.apps_reader = None
    assert get(api_host, "/api/apps").status == 503


def test_install_endpoint_returns_task_id(api_host):
    """``POST /api/apps/<id>/install`` 预检通过后返回 202 与任务 id。"""
    api_host.install_fn = lambda game: "task-42"
    response = post(api_host, "/api/apps/tskx/install", {})
    assert response.status == 202
    assert json.loads(response.body) == {"id": "task-42"}


def test_install_endpoint_maps_refusals_to_status(api_host):
    """预检拒绝按 400/409/507 原样透出原因。"""
    from host.apps import InstallRefused

    for status in (400, 409, 507):
        def refuse(game, _status=status):
            raise InstallRefused(_status, "拒绝原因")

        api_host.install_fn = refuse
        response = post(api_host, "/api/apps/tskx/install", {})
        assert response.status == status
        # 错误响应是纯文本 ``<status> <message>``(与其它 /api 失败一致)。
        assert "拒绝原因" in response.body.decode("utf-8")


def test_install_endpoint_rejects_unknown_game_and_missing_wiring(api_host):
    """未注册游戏 → 400;未装配安装回调 → 503。"""
    assert post(api_host, "/api/apps/nope/install", {}).status == 400
    api_host.install_fn = None
    assert post(api_host, "/api/apps/tskx/install", {}).status == 503


def test_install_endpoint_is_post_only(api_host):
    """读请求不能触发安装。"""
    api_host.install_fn = lambda game: "task-1"
    assert get(api_host, "/api/apps/tskx/install").status == 405

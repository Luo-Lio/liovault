"""游戏插件列表、安装与移除 API。"""

from __future__ import annotations

import re

from host.plugin_admin import (
    PluginAdminError,
    install_plugin,
    list_plugins,
    remove_installed_plugin,
)
from host.plugin_install import PluginInstallError
from host.plugin_jobs import PluginInstallJobConflict, PluginInstallJobsError
from host.plugin_repository import PluginRepositoryError
from host.server._common import _ApiError, _safe_plugin_install_error
from host.server.api.context import ApiContext, ApiResult


def list_endpoint(ctx: ApiContext) -> ApiResult:
    """列出内置、已安装与在线插件。"""
    force = ctx.query.get("refresh") == ["1"]
    try:
        return ApiResult(
            200,
            list_plugins(
                ctx.host.plugins,
                local=ctx.client_is_local(),
                repository=ctx.host.plugin_repository,
                force=force,
            ),
        )
    except PluginAdminError as exc:
        raise _ApiError(503, str(exc)) from None
    except PluginRepositoryError as exc:
        raise _ApiError(502, str(exc)) from None


def pick(ctx: ApiContext) -> ApiResult:
    """打开原生文件选择器，返回插件 zip 路径。"""
    if not ctx.client_is_local():
        raise _ApiError(403, "选择游戏插件路径只允许在本机操作")
    ctx.drain_body()
    if ctx.host.pick_path_fn is None:
        raise _ApiError(503, "本实例未装配原生路径选择器")
    try:
        selected_path = ctx.host.pick_path_fn("plugin")
    except Exception as exc:
        message = str(exc).strip() or "路径选择器调用失败"
        raise _ApiError(503, f"无法打开路径选择器: {message}") from None
    if not isinstance(selected_path, str):
        raise _ApiError(503, "路径选择器未返回字符串路径")
    return ApiResult(200, {"ok": True, "path": selected_path})


def install(ctx: ApiContext) -> ApiResult:
    """安装本地签名包，或从在线仓库安装指定版本。"""
    if not ctx.client_is_local():
        raise _ApiError(403, "游戏插件管理只允许在本机操作")
    payload = ctx.read_json()
    remote_install = False
    plugin_id: str | None = None
    plugin_version: str | None = None
    value: object = None
    if set(payload) == {"path"}:
        expected = "path"
        value = payload.get("path")
    elif set(payload) == {"id", "version"}:
        remote_install = True
        expected = "id"
        plugin_id = payload.get("id")
        plugin_version = payload.get("version")
        if not isinstance(plugin_id, str) or not re.fullmatch(
            r"[a-z][a-z0-9_-]*", plugin_id
        ):
            raise _ApiError(400, "id 格式无效")
        if not isinstance(plugin_version, str) or not re.fullmatch(
            r"\d+\.\d+\.\d+", plugin_version
        ):
            raise _ApiError(400, "version 必须是三段数字版本")
    else:
        raise _ApiError(400, "安装请求必须只包含 path，或只包含 id 与 version")
    if not remote_install and (not isinstance(value, str) or not value.strip()):
        raise _ApiError(400, f"{expected} 必须是非空字符串")
    try:
        if remote_install:
            assert plugin_id is not None and plugin_version is not None
            job = ctx.host.plugin_install_jobs.start(
                ctx.host,
                plugin_id,
                plugin_version,
            )
            return ApiResult(202, {"ok": True, "job": job})
        else:
            assert isinstance(value, str)
            result = install_plugin(ctx.host.plugins, value.strip())
    except PluginInstallJobConflict as exc:
        raise _ApiError(409, str(exc)) from None
    except PluginInstallJobsError as exc:
        raise _ApiError(503, str(exc)) from None
    except PluginAdminError as exc:
        raise _ApiError(503, str(exc)) from None
    except PluginRepositoryError as exc:
        raise _ApiError(502, str(exc)) from None
    except PluginInstallError as exc:
        raise _ApiError(400, _safe_plugin_install_error(exc)) from None
    ctx.host.refresh_plugin_games()
    if isinstance(result, dict):
        installed_id = result.get("id")
        if isinstance(installed_id, str) and installed_id:
            seed_result = ctx.host.publish_plugin_seed(installed_id)
            if seed_result is not None:
                result = {**result, "seed": seed_result}
    return ApiResult(200, result)


def jobs_endpoint(ctx: ApiContext) -> ApiResult:
    """列出本机发起的在线插件安装任务。"""
    if not ctx.client_is_local():
        raise _ApiError(403, "插件安装任务只允许在本机查看")
    jobs = getattr(ctx.host, "plugin_install_jobs", None)
    if jobs is None:
        raise _ApiError(503, "本实例未装配插件安装任务")
    return ApiResult(200, {"jobs": jobs.list()})


def remove(ctx: ApiContext) -> ApiResult:
    """移除已安装插件。"""
    if not ctx.client_is_local():
        raise _ApiError(403, "游戏插件管理只允许在本机操作")
    payload = ctx.read_json()
    if set(payload) != {"id"}:
        raise _ApiError(400, "请求体必须只包含 id")
    value = payload.get("id")
    if not isinstance(value, str) or not value.strip():
        raise _ApiError(400, "id 必须是非空字符串")
    try:
        result = remove_installed_plugin(ctx.host.plugins, value.strip())
    except PluginAdminError as exc:
        raise _ApiError(503, str(exc)) from None
    except PluginInstallError as exc:
        raise _ApiError(400, _safe_plugin_install_error(exc)) from None
    ctx.host.refresh_plugin_games()
    return ApiResult(200, result)


def handle(ctx: ApiContext) -> ApiResult:
    """按 ``/api/plugins/**`` 路径分派，并保留原有的方法限制。"""
    path = ctx.path
    method = ctx.method
    if path == "/api/plugins/jobs":
        if method != "GET":
            raise _ApiError(405, "只接受 GET", {"Allow": "GET"})
        return jobs_endpoint(ctx)
    if path == "/api/plugins":
        if method not in ("GET", "HEAD"):
            raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
        return list_endpoint(ctx)
    if path == "/api/plugins/pick":
        if method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        return pick(ctx)
    if path == "/api/plugins/install":
        if method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        return install(ctx)
    if path == "/api/plugins/remove":
        if method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        return remove(ctx)
    raise _ApiError(404, "未找到该路径")

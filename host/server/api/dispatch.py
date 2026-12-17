"""``/api`` 顶层路由表：按领域把请求交给独立处理器。"""

from __future__ import annotations

from host.server._common import _ApiError
from host.server.api import auth, catalog, library, plugins, system, tasks, translations, updates
from host.server.api.context import ApiContext, ApiResult


def dispatch(ctx: ApiContext) -> ApiResult:
    """把一条 ``/api`` 请求分派到领域处理器。

    Args:
        ctx: 收窄后的请求上下文。

    Returns:
        ApiResult: 状态码、文档与附加响应头。

    Raises:
        _ApiError: 路径不存在、方法不允许或跨站写请求。
    """
    segments = ctx.segments
    name = segments[1] if len(segments) > 1 else ""
    param = segments[2] if len(segments) > 2 else None
    if ctx.method == "POST" and not ctx.write_origin_allowed():
        raise _ApiError(403, "跨站写请求被拒绝")
    if name == "auth":
        return auth.handle(ctx)
    if name == "library":
        return library.handle(ctx)
    if name == "repair":
        return library.handle_repair(ctx)
    if name == "logs" and len(segments) == 3 and param == "tail":
        return system.logs(ctx)
    if name == "panel" and param == "info" and len(segments) == 3:
        return system.panel_info(ctx)
    if name == "panel" and param == "firewall" and len(segments) == 3:
        return system.firewall(ctx)
    if name == "instance" and param == "activate" and len(segments) == 3:
        return system.activate_instance(ctx)
    if name == "games" and param is None:
        return catalog.games(ctx)
    if name == "games" and len(segments) == 4 and segments[3] == "uninstall":
        return catalog.uninstall(ctx)
    if name == "games" and len(segments) == 4 and segments[3] == "view":
        return catalog.view(ctx)
    if name == "apps" and param is None:
        return catalog.apps(ctx)
    if name == "apps" and len(segments) == 4 and segments[3] == "install":
        return catalog.install(ctx)
    if name == "import" and len(segments) == 3 and param == "scan":
        return catalog.import_scan(ctx)
    if name == "import" and len(segments) == 3 and param == "pick":
        return catalog.import_pick(ctx)
    if name == "plugins":
        return plugins.handle(ctx)
    if name == "translations" and len(segments) == 3 and param == "fetch":
        return translations.fetch(ctx)
    if name == "update" and len(segments) >= 3:
        return updates.handle(ctx)
    if name == "tasks":
        return tasks.handle(ctx)
    if name == "verify" and param is None:
        return catalog.verify(ctx)
    if name == "settings" and param is None:
        return system.settings(ctx)
    if name == "session" and param is None:
        return system.session(ctx)
    raise _ApiError(404, "未找到该路径")

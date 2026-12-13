from __future__ import annotations

from tools.check_public_release import audit_snapshot, runtime_data_findings


def reasons(findings):
    """返回审计结果的原因集合。"""
    return {finding.reason for finding in findings}


def test_audit_accepts_curated_game_readmes():
    """各游戏经过整理的公开入口文档可以发布。"""
    paths = [
        "LioVault/README.md",
        "LioVault/docs/technical/architecture.md",
        "LioVault/docs/games/tskx/README.md",
        "LioVault/docs/games/aoharu/README.md",
        "LioVault/docs/games/dotabyss/README.md",
        "LioVault/tools/run.py",
    ]
    contents = {
        "LioVault/README.md": "See [architecture](docs/technical/architecture.md).\n",
        "LioVault/docs/technical/architecture.md": "Use `TOKEN=<token>` only as documentation.\n",
        "LioVault/docs/games/tskx/README.md": "TSKX notes.\n",
        "LioVault/docs/games/aoharu/README.md": "Aoharu notes.\n",
        "LioVault/docs/games/dotabyss/README.md": "DOTABYSS notes.\n",
        "LioVault/tools/run.py": "print('ok')\n",
    }
    assert audit_snapshot(paths, contents, paths) == []


def test_audit_rejects_private_and_generated_paths():
    """本机目录、构建物、vendor 和凭据文件不能进入候选发布树。"""
    paths = ["LioVault/local/archive/note.md", "LioVault/data/cache.json",
             "LioVault/build/app.exe", "LioVault/vendor/x.js", "LioVault/.env"]
    findings = audit_snapshot(paths, dict.fromkeys(paths, ""), paths)
    assert {finding.path for finding in findings} == set(paths)
    assert "forbidden-path" in reasons(findings)


def test_audit_rejects_unquoted_key_literal_before_newline():
    """未加引号的密钥标量在正常行尾也必须阻断发布。"""
    path = "LioVault/config.py"
    findings = audit_snapshot(
        [path], {path: "api_key = abcdefghijklmno\nnext_setting = True\n"}, [path],
    )
    assert [finding.reason for finding in findings] == ["sensitive-content"]


def test_audit_accepts_python_password_annotations_and_conditions():
    """Python 注解与条件语句里的 password 不应跨行变成凭据赋值。"""
    path = "LioVault/tools/auth.py"
    contents = (
        "def login(password: bytearray):\n"
        "    if password:\n"
        "        verify_user_identity(password)\n"
    )
    assert audit_snapshot([path], {path: contents}, [path]) == []


def test_audit_accepts_dynamic_credentials_from_manager():
    """凭据管理器返回值不是源码中硬编码的凭据字面量。"""
    path = "LioVault/tools/auth.py"
    contents = "api_key = credential_manager.get('api_key')\n"
    assert audit_snapshot([path], {path: contents}, [path]) == []


def test_audit_blocks_runtime_data_dir_existing_in_publish_tree(tmp_path):
    """``LioVault/data`` 被 .gitignore 忽略,必须在文件系统上单独拦截。"""
    publish_root = tmp_path / "LioVault"
    (publish_root / "data" / "library-root" / "generations").mkdir(parents=True)
    findings = runtime_data_findings(publish_root)
    assert [(finding.path, finding.reason) for finding in findings] == [
        ("LioVault/data", "forbidden-path"),
    ]


def test_audit_accepts_publish_tree_without_runtime_data_dir(tmp_path):
    """发布树里没有 data/ 时不产生额外阻断。"""
    publish_root = tmp_path / "LioVault"
    (publish_root / "docs").mkdir(parents=True)
    assert runtime_data_findings(publish_root) == []


def test_audit_rejects_workspace_files_outside_publish_root():
    """仓库级 ignore 文件与 Agent 指引之外的工作区文件不属于发布树。"""
    paths = ["local/archive/note.md", "README.md", ".gitignore", "AGENTS.md"]
    findings = audit_snapshot(paths, dict.fromkeys(paths, ""), paths)
    assert {finding.path for finding in findings} == {"local/archive/note.md", "README.md"}
    assert all(finding.reason == "outside-publish-root" for finding in findings)


def test_audit_rejects_agent_guides_inside_publish_root():
    """Agent 指引不能被误放进 LioVault 发布树。"""
    paths = ["LioVault/AGENTS.md", "LioVault/docs/agents.md"]
    findings = audit_snapshot(paths, dict.fromkeys(paths, ""), paths)
    assert {finding.path for finding in findings} == set(paths)
    assert all(finding.reason == "forbidden-path" for finding in findings)


def test_audit_rejects_private_content_without_echoing_value():
    """明显密钥模式只报告行号，不把值写进诊断。"""
    secret = "api" + "_key = 'abcdefghijklmno'"
    findings = audit_snapshot(["LioVault/README.md"], {"LioVault/README.md": secret}, ["LioVault/README.md"])
    assert any(finding.reason == "sensitive-content" for finding in findings)
    assert all(secret not in finding.message for finding in findings)


def test_audit_accepts_documented_placeholder_but_rejects_bearer_value():
    """文档占位符可以出现，真实 Bearer 值不能出现。"""
    allowed = audit_snapshot(["LioVault/README.md"], {"LioVault/README.md": "token=<TOKEN>\n"}, ["LioVault/README.md"])
    rejected_text = "Authorization: " + "Bearer " + "abcdefghijklmnop\n"
    rejected = audit_snapshot(["LioVault/README.md"], {"LioVault/README.md": rejected_text}, ["LioVault/README.md"])
    assert allowed == []
    assert any(finding.reason == "sensitive-content" for finding in rejected)


def test_audit_rejects_sensitive_url_and_missing_local_link():
    """敏感查询参数和不存在的本地链接都必须阻断发布。"""
    contents = {"LioVault/README.md": "[bad](docs/technical/missing.md?" + "token=abcdefghijk)\n"}
    findings = audit_snapshot(["LioVault/README.md"], contents, ["LioVault/README.md"])
    assert {finding.reason for finding in findings} == {"sensitive-url", "missing-link"}


def test_audit_accepts_workspace_dev_docs():
    """工作区 ``docs/`` 是开发文档,不进发布包,不该被判成发布树越界。"""
    paths = ["docs/roadmap.md", "docs/phase-1-plan.md", ".gitignore"]
    contents = dict.fromkeys(paths, "# 说明\n")
    assert audit_snapshot(paths, contents, paths) == []


def test_audit_still_scans_workspace_dev_docs_for_secrets():
    """路径放行不等于内容放行:开发文档里的真凭据照样阻断。"""
    secret = "api" + "_key = 'abcdefghijklmno'"
    findings = audit_snapshot(["docs/roadmap.md"], {"docs/roadmap.md": secret}, ["docs/roadmap.md"])
    assert [finding.reason for finding in findings] == ["sensitive-content"]


def test_audit_accepts_tskx_sample_and_resolves_its_relative_assets():
    """仓库根样品目录可留在工作区,HTML 的相对 CSS/JS 链接仍须存在。"""
    paths = [
        "samples/tskx/index.html",
        "samples/tskx/sample.css",
        "samples/tskx/sample.js",
    ]
    contents = {
        "samples/tskx/index.html": (
            '<link rel="stylesheet" href="./sample.css">\n'
            '<script src="./sample.js"></script>\n'
        ),
        "samples/tskx/sample.css": "body { color: red; }\n",
        "samples/tskx/sample.js": "document.body.dataset.ready = 'yes';\n",
    }
    assert audit_snapshot(paths, contents, paths) == []


def test_audit_still_scans_workspace_samples_for_sensitive_content():
    """样品路径放行后仍扫描敏感内容。"""
    secret = "api" + "_key = 'abcdefghijklmno'"
    findings = audit_snapshot(
        ["samples/tskx/sample.js"],
        {"samples/tskx/sample.js": secret},
        ["samples/tskx/sample.js"],
    )
    assert [finding.reason for finding in findings] == ["sensitive-content"]


def test_audit_still_checks_relative_links_in_workspace_samples():
    """样品路径放行后仍检查 HTML 标记里的相对资源链接。"""
    path = "samples/tskx/index.html"
    findings = audit_snapshot(
        [path],
        {path: '<script src="./missing.js"></script>\n'},
        [path],
    )
    assert [(finding.path, finding.reason) for finding in findings] == [
        (path, "missing-link"),
    ]


def test_audit_accepts_plugin_brand_asset_links():
    """插件观看层提供的品牌图不要求出现在主仓发布树。"""
    path = "LioVault/viewer/index.html"
    contents = {
        path: (
            '<img src="app/assets/games/demo/icon.png">\n'
            '<img src="app/assets/games/demo/logo.png">\n'
        ),
    }
    assert audit_snapshot([path], contents, [path]) == []


def test_audit_still_rejects_missing_non_plugin_assets():
    """放行插件品牌图不等于放行所有不存在的静态资源。"""
    path = "LioVault/viewer/index.html"
    findings = audit_snapshot(
        [path],
        {path: '<img src="app/assets/brand/missing.png">\n'},
        [path],
    )
    assert [(finding.path, finding.reason) for finding in findings] == [
        (path, "missing-link"),
    ]


def test_audit_accepts_issue_bot_workspace_paths_and_resolves_links():
    """Issue Bot 所需的根目录路径放行,且相对链接仍按工作区解析。"""
    paths = [
        ".github/ISSUE_TEMPLATE/bug_report.yml",
        ".github/workflows/issue-ack.yml",
        ".opencode/agents/issue-repro.md",
        ".opencode/commands/issue-repro.md",
        "maintenance/issue_bot/__main__.py",
    ]
    contents = {
        ".github/ISSUE_TEMPLATE/bug_report.yml": "name: Bug report\n",
        ".github/workflows/issue-ack.yml": "name: Issue acknowledgement\n",
        ".opencode/agents/issue-repro.md": "Use [the command](../commands/issue-repro.md).\n",
        ".opencode/commands/issue-repro.md": "# Issue reproduction\n",
        "maintenance/issue_bot/__main__.py": "raise SystemExit(0)\n",
    }
    assert audit_snapshot(paths, contents, paths) == []


def test_audit_accepts_ci_workflow_path():
    """仓库根 CI workflow 是已登记的公开工具路径。"""
    path = ".github/workflows/ci.yml"
    assert audit_snapshot([path], {path: "name: CI\n"}, [path]) == []


def test_audit_accepts_release_script_workspace_path():
    """发布脚本 maintenance/release/ 是已登记的开发工具路径,仍扫描敏感内容。"""
    path = "maintenance/release/publish.ps1"
    assert audit_snapshot([path], {path: "Write-Host ok\n"}, [path]) == []
    secret = "api" + "_key = 'abcdefghijklmno'"
    findings = audit_snapshot([path], {path: secret + "\n"}, [path])
    assert [finding.reason for finding in findings] == ["sensitive-content"]


def test_audit_still_scans_issue_bot_paths_for_sensitive_content_and_links():
    """Issue Bot 根目录例外仍执行敏感内容与本地链接检查。"""
    path = "maintenance/issue_bot/README.md"
    secret = "api" + "_key = 'abcdefghijklmno'"
    findings = audit_snapshot(
        [path],
        {path: secret + "\n[missing](absent.md)\n"},
        [path],
    )
    assert {finding.reason for finding in findings} == {
        "sensitive-content",
        "missing-link",
    }
    assert all(secret not in finding.message for finding in findings)


def test_audit_does_not_allow_unlisted_workspace_roots_or_maintenance_siblings():
    """只放行已登记的维护工具目录(Issue Bot 与发布脚本),相邻维护目录和其它工作区路径仍拒绝。"""
    paths = [
        "maintenance/other_tool/run.py",
        "maintenance-extra/issue_bot/run.py",
        ".github-extra/workflows/issue-ack.yml",
        "unlisted-tool/run.py",
    ]
    findings = audit_snapshot(paths, dict.fromkeys(paths, ""), paths)
    assert {finding.path for finding in findings} == set(paths)
    assert all(finding.reason == "outside-publish-root" for finding in findings)


def test_audit_does_not_allow_unlisted_github_or_opencode_files():
    """例外仅覆盖 Issue Bot 文件,不开放 GitHub/OpenCode 的任意旁支。"""
    paths = [
        ".github/workflows/deploy.yml",
        ".github/ISSUE_TEMPLATE/custom.yml",
        ".opencode/agents/unrestricted.md",
        ".opencode/commands/arbitrary.md",
    ]
    findings = audit_snapshot(paths, dict.fromkeys(paths, ""), paths)
    assert {finding.path for finding in findings} == set(paths)
    assert all(finding.reason == "outside-publish-root" for finding in findings)


def test_audit_does_not_allow_other_workspace_directories():
    """只有仓库根 samples/ 获得开发路径例外。"""
    paths = ["samples-extra/tskx/index.html"]
    findings = audit_snapshot(paths, dict.fromkeys(paths, ""), paths)
    assert [(finding.path, finding.reason) for finding in findings] == [
        (paths[0], "outside-publish-root"),
    ]


def test_audit_rejects_unclassified_game_working_docs():
    """交接、设计稿和其他未分类游戏文档不得进入发布树。"""
    paths = [
        "LioVault/docs/实施/old.md",
        "LioVault/docs/games/tskx.md",
        "LioVault/docs/games/tskx/交接-2026-10-24.md",
        "LioVault/docs/games/tskx/界面设计.md",
        "LioVault/docs/games/tskx/technical/story-playback.md",
    ]
    findings = audit_snapshot(paths, dict.fromkeys(paths, ""), paths)
    assert {finding.path for finding in findings if finding.reason == "forbidden-docs"} == set(paths)

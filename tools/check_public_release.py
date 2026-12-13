"""检查 GitHub 发布候选树的路径、内容和本地链接。"""

from __future__ import annotations

import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

PUBLISH_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = PUBLISH_ROOT.parent
REPO_ROOT = WORKSPACE_ROOT
FORBIDDEN_PARTS = frozenset({
    ".openchamber", ".playwright-mcp", ".pytest-deps", ".pytest_cache", ".venv",
    ".workbuddy", "build", "client", "data", "dist", "local", "node_modules",
    "vendor", "__pycache__",
})
FORBIDDEN_NAMES = frozenset({".env", "auth.json", "agents.md"})
FORBIDDEN_SUFFIXES = (".key", ".pem", ".pyc", ".pyo")
MARKUP_SUFFIXES = frozenset({".html", ".htm", ".md", ".markdown"})
WORKSPACE_METADATA = frozenset({".gitignore", "agents.md"})

#: 工作区中只用于开发、不进发布包的路径。
#: 这些路径不适用"必须在 ``LioVault/`` 下"的路径策略,但敏感内容和本地链接
#: 检查照旧(见 :func:`audit_snapshot`)。
WORKSPACE_DOCS_PREFIX = "docs/"
WORKSPACE_SAMPLES_PREFIX = "samples/"
WORKSPACE_TOOL_PATHS = frozenset(
    {
        ".github/issue_template/config.yml",
        ".github/issue_template/bug_report.yml",
        ".github/issue_template/feature_request.yml",
        ".github/workflows/ci.yml",
        ".github/workflows/issue-ack.yml",
        ".opencode/agents/issue-repro.md",
        ".opencode/commands/issue-repro.md",
    }
)
WORKSPACE_TOOL_PREFIXES = ("maintenance/issue_bot/", "maintenance/release/")

PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z0-9 ]+PRIVATE KEY-----")
ASSIGNMENT_RE = re.compile(
    r"\b(?:api[_-]?key|secret|password|passwd|access[_-]?token|client[_-]?secret)\b"
    r"[ \t]*[:=][ \t]*(?:(?P<quote>[\"'])[^\"'\r\n]{12,}(?P=quote)"
    r"|[A-Za-z0-9._~+/=-]{12,}(?=$|[\r\n]|[ \t,;#)\]}]))",
    re.IGNORECASE,
)
BEARER_RE = re.compile(r"\bBearer\s+([A-Za-z0-9._~+/=-]{16,})", re.IGNORECASE)
SENSITIVE_URL_RE = re.compile(
    r"[?&](?:token|secret|password|passwd|api[_-]?key|access[_-]?token)="
    r"[^&#\s\"']{8,}",
    re.IGNORECASE,
)
MARKDOWN_LINK_RE = re.compile(r"!?(?:\[[^\]]*\])\(([^)\s]+)(?:\s+[^)]*)?\)")
HTML_LINK_RE = re.compile(r"\b(?:href|src)\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)


@dataclass(frozen=True)
class Finding:
    """一条发布阻断信息。"""

    path: str
    line: int | None
    reason: str
    message: str


def _normalise(path: str) -> str:
    """将 Git 路径统一为相对 POSIX 路径。"""
    normalised = path.replace("\\", "/")
    return normalised[2:] if normalised.startswith("./") else normalised


def _path_finding(path: str) -> str | None:
    """返回路径策略命中原因，合法路径返回 ``None``。"""
    lower = path.casefold()
    if (
        lower in WORKSPACE_METADATA or lower.startswith((WORKSPACE_DOCS_PREFIX, WORKSPACE_SAMPLES_PREFIX)) or lower in WORKSPACE_TOOL_PATHS or any(lower.startswith(prefix) for prefix in WORKSPACE_TOOL_PREFIXES)
    ):
        # 工作区的开发文档不进发布包，但也不该被判成"发布树越界"：路径策略放行，
        # 敏感内容与本地链接仍在 audit_snapshot 里逐份检查。
        return None
    if lower == "liovault" or not lower.startswith("liovault/"):
        return "outside-publish-root"
    path = path[len("LioVault/"):]
    lower = path.casefold()
    name = lower.rsplit("/", 1)[-1]
    parts = set(lower.split("/"))
    if name in FORBIDDEN_NAMES or name.endswith(FORBIDDEN_SUFFIXES):
        return "forbidden-path"
    if parts & FORBIDDEN_PARTS:
        return "forbidden-path"
    is_public_docs = lower.startswith("docs/technical/") or bool(
        re.fullmatch(r"docs/games/[^/]+/readme\.md", lower)
    )
    if lower == "docs" or (lower.startswith("docs/") and not is_public_docs):
        return "forbidden-docs"
    return None


def _line_number(text: str, position: int) -> int:
    """把字符串偏移转换为从 1 开始的行号。"""
    return text.count("\n", 0, position) + 1


def _content_findings(path: str, text: str) -> list[Finding]:
    """检查文本中的私钥、凭据赋值和 Bearer 值，不返回敏感值。"""
    findings: list[Finding] = []
    patterns = (
        (PRIVATE_KEY_RE, "private-key"),
        (ASSIGNMENT_RE, "credential-assignment"),
        (BEARER_RE, "bearer-value"),
    )
    for pattern, label in patterns:
        for match in pattern.finditer(text):
            value = match.group(0)
            if "<" in value or ">" in value:
                continue
            findings.append(Finding(
                path, _line_number(text, match.start()), "sensitive-content",
                f"检测到{label}模式",
            ))
    for match in SENSITIVE_URL_RE.finditer(text):
        value = match.group(0)
        if "<" not in value and ">" not in value:
            findings.append(Finding(
                path, _line_number(text, match.start()), "sensitive-url",
                "检测到带敏感查询参数的链接",
            ))
    return findings


#: 插件运行期提供的游戏品牌素材；主仓发布树不保存这些文件。
_PLUGIN_ASSET_PREFIX = "LioVault/viewer/app/assets/games/"


def _is_external(link: str) -> bool:
    """判断链接是否不需要按仓库相对路径检查。"""
    parsed = urlsplit(link)
    return bool(parsed.scheme or parsed.netloc or link.startswith(("/", "#", "mailto:", "javascript:")))


def _link_findings(path: str, text: str, known_paths: set[str]) -> list[Finding]:
    """检查 Markdown 和 HTML 中的仓库相对链接。"""
    if Path(path).suffix.casefold() not in MARKUP_SUFFIXES:
        return []
    matches = list(MARKDOWN_LINK_RE.finditer(text)) + list(HTML_LINK_RE.finditer(text))
    findings: list[Finding] = []
    for match in matches:
        link = match.group(1)
        if _is_external(link):
            continue
        parsed = urlsplit(link)
        target = unquote(parsed.path)
        if not target:
            continue
        base = posixpath.dirname(path)
        resolved = posixpath.normpath(posixpath.join(base, target))
        if resolved.startswith(_PLUGIN_ASSET_PREFIX):
            # 品牌图随插件观看层发布，主仓只保留引用路径。
            continue
        if resolved == "." or resolved not in known_paths:
            findings.append(Finding(
                path, _line_number(text, match.start()), "missing-link",
                f"本地链接目标不存在: {resolved}",
            ))
    return findings


def audit_snapshot(
    paths: Sequence[str],
    contents: Mapping[str, str],
    link_paths: Sequence[str] | None = None,
) -> list[Finding]:
    """审计一棵候选发布树。

    Args:
        paths: 候选树中的相对路径。
        contents: 可读取的文本内容，键为相对路径。
        link_paths: 用于解析相对链接的路径集合；省略时使用 ``paths``。

    Returns:
        list[Finding]: 按路径和行号排序的阻断信息。
    """
    normal_paths = sorted({_normalise(path) for path in paths})
    known_paths = {_normalise(path) for path in (link_paths or paths)}
    findings: list[Finding] = []
    for path in normal_paths:
        reason = _path_finding(path)
        if reason:
            findings.append(Finding(path, None, reason, "路径不属于公开发布候选树"))
        text = contents.get(path)
        if text is None:
            continue
        findings.extend(_content_findings(path, text))
        findings.extend(_link_findings(path, text, known_paths))
    return sorted(findings, key=lambda item: (item.path, item.line or 0, item.reason))


@contextmanager
def _candidate_index() -> Iterator[Path]:
    """在临时 index 中记录当前工作树，不改用户 index。"""
    git_dir = Path(subprocess.check_output(
        ["git", "rev-parse", "--git-dir"], cwd=REPO_ROOT, text=True,
    ).strip())
    if not git_dir.is_absolute():
        git_dir = (REPO_ROOT / git_dir).resolve()
    source_index = Path(subprocess.check_output(
        ["git", "rev-parse", "--git-path", "index"], cwd=REPO_ROOT, text=True,
    ).strip())
    if not source_index.is_absolute():
        source_index = (REPO_ROOT / source_index).resolve()
    with tempfile.TemporaryDirectory(prefix="dsv-release-index-") as directory:
        candidate = Path(directory) / "index"
        if source_index.exists():
            shutil.copyfile(source_index, candidate)
        else:
            candidate.touch()
        env = os.environ.copy()
        env["GIT_INDEX_FILE"] = str(candidate)
        subprocess.run(["git", "add", "-A"], cwd=REPO_ROOT, env=env, check=True)
        yield candidate


def _read_candidate(candidate: Path) -> tuple[list[str], dict[str, str]]:
    """读取临时 index 中的路径和可解码文本。"""
    env = os.environ.copy()
    env["GIT_INDEX_FILE"] = str(candidate)
    output = subprocess.check_output(
        ["git", "ls-files", "-z"], cwd=REPO_ROOT, env=env,
    )
    paths = [item.decode("utf-8") for item in output.split(b"\0") if item]
    contents: dict[str, str] = {}
    for path in paths:
        file_path = REPO_ROOT / Path(path)
        try:
            contents[path] = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    return paths, contents


def runtime_data_findings(publish_root: Path = PUBLISH_ROOT) -> list[Finding]:
    """检查发布树里是否残留本机资源目录。

    ``.gitignore`` 会让 ``data/`` 不进候选 index,因此必须在文件系统上单独确认:
    发布树内不允许出现 ``data/``(资源库、缓存、索引都放工作区根的同名目录)。

    Args:
        publish_root: 发布树根目录(缺省 ``LioVault/``)。

    Returns:
        list[Finding]: 命中时一条 ``forbidden-path``;目录不存在时为空。

    复杂度:
        时间/空间 O(1)。
    """
    data_dir = Path(publish_root) / "data"
    if not data_dir.exists() and not data_dir.is_symlink():
        return []
    return [Finding(
        f"{Path(publish_root).name}/data", None, "forbidden-path",
        "发布树内不得存在本机资源目录,应放到工作区根 data/",
    )]


def run_audit() -> list[Finding]:
    """审计当前工作树对应的临时候选 index 与发布树的文件系统。"""
    with _candidate_index() as candidate:
        paths, contents = _read_candidate(candidate)
    findings = audit_snapshot(paths, contents, paths) + runtime_data_findings()
    return sorted(findings, key=lambda item: (item.path, item.line or 0, item.reason))


def main() -> int:
    """命令行入口；成功返回 0，存在阻断返回 1。"""
    findings = run_audit()
    for finding in findings:
        location = f":{finding.line}" if finding.line else ""
        print(f"{finding.path}{location}: {finding.reason}: {finding.message}")
    if findings:
        print(f"发布审计失败: {len(findings)} 个问题")
        return 1
    print("发布审计通过: 候选 Git index 无阻断问题")
    return 0


if __name__ == "__main__":
    sys.exit(main())

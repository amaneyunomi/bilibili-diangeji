from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import requests

from app.version import (
    APP_VERSION,
    REPO_NAME,
    REPO_OWNER,
    REPO_URL,
    RELEASES_URL,
    VERSION_CODE,
)


@dataclass
class ReleaseInfo:
    tag: str
    name: str
    notes: str
    html_url: str
    assets: list[dict[str, Any]]
    prerelease: bool = False
    version_code: int | None = None
    mirror_key: str = ""


DEFAULT_MIRROR_CHOICE = "自动选择"
DIRECT_MIRROR_KEY = "direct"

# 镜像来源参考：https://freevaults.com/github-mirror-daily-updates/
# 类型说明：
#   supports_api=True 表示可同时代理 api.github.com 与 github.com 下载链接
#   纯下载前缀只代理 github.com 的 releases / archive / raw 等文件地址
MIRROR_OPTIONS: list[dict[str, Any]] = [
    {"key": DEFAULT_MIRROR_CHOICE, "label": "自动选择（直连优先，失败自动切换镜像）", "url": "", "supports_api": False},
    {"key": "direct", "label": "GitHub 官方直连", "url": "", "supports_api": True},
    {"key": "gh-proxy", "label": "gh-proxy.com（支持 API 与下载）", "url": "https://gh-proxy.com/", "supports_api": True},
    {"key": "ghproxy-net", "label": "ghproxy.net（下载加速）", "url": "https://ghproxy.net/", "supports_api": False},
    {"key": "ghproxy-com", "label": "ghproxy.com / ghproxy.io（下载加速）", "url": "https://ghproxy.com/", "supports_api": False},
    {"key": "ghfast-top", "label": "ghfast.top（下载加速）", "url": "https://ghfast.top/", "supports_api": False},
    {"key": "ghproxy-cc", "label": "ghproxy.cc（下载加速）", "url": "https://ghproxy.cc/", "supports_api": False},
]


def normalize_mirror_choice(choice: str | None) -> str:
    s = str(choice or DEFAULT_MIRROR_CHOICE).strip()
    if not s or s.lower() in ("auto", DEFAULT_MIRROR_CHOICE):
        return DEFAULT_MIRROR_CHOICE
    for opt in MIRROR_OPTIONS:
        if s == opt["key"] or s == opt["url"] or s.lower() == opt["label"].split("（")[0].lower():
            return opt["key"]
    return s


def apply_mirror_to_url(url: str, mirror_url: str) -> str:
    raw = str(url or "").strip()
    prefix = str(mirror_url or "").strip()
    if not prefix:
        return raw
    prefix = prefix.rstrip("/") + "/"
    if raw.startswith(prefix):
        return raw
    return prefix + raw


def candidate_mirror_options(mirror_choice: str | None = DEFAULT_MIRROR_CHOICE) -> list[dict[str, Any]]:
    """按用户选择的更新源生成尝试顺序。自动选择时先直连，再按内置顺序尝试可用镜像。"""
    choice = normalize_mirror_choice(mirror_choice)
    by_key = {opt["key"]: opt for opt in MIRROR_OPTIONS}
    direct = by_key[DIRECT_MIRROR_KEY]
    if choice == DEFAULT_MIRROR_CHOICE:
        # 自动选择：直连优先，失败时优先尝试支持 API 的镜像，再尝试纯下载镜像
        ordered = [direct]
        ordered.extend(opt for opt in MIRROR_OPTIONS if opt["supports_api"] and opt["key"] != DIRECT_MIRROR_KEY)
        ordered.extend(opt for opt in MIRROR_OPTIONS if not opt["supports_api"] and opt["url"])
        return ordered
    if choice in by_key:
        target = by_key[choice]
    elif str(choice).startswith(("http://", "https://")):
        target = {"key": choice, "label": choice, "url": choice if choice.endswith("/") else choice + "/", "supports_api": False}
    else:
        return [direct]
    # 手动指定镜像：优先用所选镜像；若是纯下载镜像则检查更新接口会回退 API 可用镜像/直连
    if target["key"] == DIRECT_MIRROR_KEY:
        return [direct]
    rest = [target]
    for opt in MIRROR_OPTIONS:
        if opt["url"] and opt["key"] != target["key"] and opt["supports_api"] == target["supports_api"]:
            rest.append(opt)
    if target not in rest:
        rest.insert(0, target)
    rest.append(direct)
    # 去重
    seen = set()
    uniq = []
    for opt in rest:
        if opt["key"] not in seen:
            seen.add(opt["key"])
            uniq.append(opt)
    return uniq


def api_mirror_candidates(mirror_choice: str | None = DEFAULT_MIRROR_CHOICE) -> list[dict[str, Any]]:
    """检查 Release 元数据使用的候选源（部分下载加速镜像不支持 api.github.com）。"""
    all_cands = candidate_mirror_options(mirror_choice)
    supported = [opt for opt in all_cands if opt["supports_api"]]
    return supported or [MIRROR_OPTIONS[1]]


def download_url_candidates(url: str, mirror_choice: str | None = DEFAULT_MIRROR_CHOICE) -> list[str]:
    """生成文件下载 URL 候选列表。非 github.com 地址（如自定义第三方直链）保持原样优先直连。"""
    raw = str(url or "").strip()
    choice = normalize_mirror_choice(mirror_choice)
    by_key = {opt["key"]: opt for opt in MIRROR_OPTIONS}
    direct_url = apply_mirror_to_url(raw, "")
    is_github_file = raw.startswith("https://github.com/") or raw.startswith("http://github.com/")

    ordered: list[dict[str, Any]] = []
    if choice == DIRECT_MIRROR_KEY:
        ordered = [by_key[DIRECT_MIRROR_KEY]]
    elif choice == DEFAULT_MIRROR_CHOICE:
        ordered = candidate_mirror_options(DEFAULT_MIRROR_CHOICE)
    else:
        cands = candidate_mirror_options(choice)
        if not is_github_file:
            ordered = [by_key[DIRECT_MIRROR_KEY]] + [o for o in cands if o["url"]]
        else:
            # 手动指定下载镜像：首选该镜像，其次直连，再其他下载镜像
            chosen_opts = [o for o in cands if o["key"] == choice or o["url"] == choice.rstrip("/") + "/"]
            chosen = chosen_opts[0] if chosen_opts else (cands[0] if cands else by_key[DIRECT_MIRROR_KEY])
            others = [o for o in MIRROR_OPTIONS if o["url"] and o["key"] != chosen["key"]]
            ordered = [chosen, by_key[DIRECT_MIRROR_KEY]] + others

    urls: list[str] = []
    for opt in ordered:
        if opt["url"] and not is_github_file:
            continue
        u = apply_mirror_to_url(direct_url, opt["url"])
        if u not in urls:
            urls.append(u)
    if direct_url not in urls:
        urls.append(direct_url)
    return urls


def describe_mirror_choice(mirror_choice: str | None) -> str:
    choice = normalize_mirror_choice(mirror_choice)
    for opt in MIRROR_OPTIONS:
        if opt["key"] == choice:
            return opt["label"]
    return str(mirror_choice or DEFAULT_MIRROR_CHOICE)

    @property
    def version_text(self) -> str:
        return self.tag.lstrip("vV")


def parse_version(text: str) -> tuple[int, ...]:
    s = str(text or "").strip().lstrip("vV")
    parts = re.findall(r"\d+", s)
    if not parts:
        return (0,)
    nums = [int(x) for x in parts[:6]]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def is_newer_version(latest_tag: str, current_version: str = APP_VERSION) -> bool:
    a = parse_version(latest_tag)
    b = parse_version(current_version)
    n = max(len(a), len(b))
    return list(a) + [0] * (n - len(a)) > list(b) + [0] * (n - len(b))


def is_update_available(
    release: "ReleaseInfo | None",
    current_code: int = VERSION_CODE,
    current_version: str = APP_VERSION,
    mirror: str = DEFAULT_MIRROR_CHOICE,
) -> bool:
    """优先按 versionCode 判断；远端未提供 versionCode 时回退到版本号比较。"""
    if release is None:
        return False
    remote_code = release.version_code
    if remote_code is None:
        effective_mirror = mirror if mirror != DEFAULT_MIRROR_CHOICE else (release.mirror_key or DEFAULT_MIRROR_CHOICE)
        # 只从 version.json / update.json 附件或 tag 中提取 versionCode，不解析 Release 正文，保证正文只作为更新说明
        remote_code = _extract_code_from_assets_json(release, mirror=effective_mirror) or _extract_code_from_text(release.tag)
        release.version_code = remote_code
    if remote_code is not None:
        return int(remote_code) > int(current_code)
    return is_newer_version(release.tag, current_version)


def _extract_code_from_text(text: str) -> int | None:
    m = re.search(r'version[_\-]?code\s*["\']?\s*[:=]\s*["\']?(\d+)', str(text or ""), re.IGNORECASE)
    return int(m.group(1)) if m else None


def clean_release_notes(notes: str) -> str:
    """清理正文中的 versionCode 声明行，只把纯更新说明展示给用户。"""
    cleaned = re.sub(r"(?im)^\s*version[_\-]?code\s*[:=]\s*[\"']?\d+[\"']?[^\S\n]*(?:\r?\n|$)", "", str(notes or ""))
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def _extract_code_from_assets_json(
    release: "ReleaseInfo",
    mirror: str = DEFAULT_MIRROR_CHOICE,
) -> int | None:
    candidates = [
        a for a in (release.assets or [])
        if str(a.get("name", "")).lower() in ("version.json", "update.json")
        or str(a.get("name", "")).lower().endswith("-version.json")
    ]
    for asset in candidates:
        url = str(asset.get("url") or "").strip()
        if not url:
            continue
        effective_mirror = mirror if mirror != DEFAULT_MIRROR_CHOICE else (release.mirror_key or DEFAULT_MIRROR_CHOICE)
        for target_url in download_url_candidates(url, effective_mirror):
            try:
                resp = requests.get(target_url, timeout=6, headers={"User-Agent": "BiliOrderSong-Updater"})
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict):
                        raw = data.get("versionCode", data.get("version_code"))
                        if raw is not None:
                            return int(raw)
            except Exception:
                continue
    return None


def _parse_release_payload(item: dict[str, Any]) -> ReleaseInfo | None:
    if not isinstance(item, dict) or item.get("draft"):
        return None
    tag = str(item.get("tag_name") or "").strip()
    if not tag:
        return None
    assets = []
    for asset in item.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "").strip()
        url = str(asset.get("browser_download_url") or "").strip()
        if name and url:
            assets.append({"name": name, "url": url, "size": int(asset.get("size") or 0)})
    return ReleaseInfo(
        tag=str(tag),
        name=str(item.get("name") or tag),
        notes=str(item.get("body") or ""),
        html_url=str(item.get("html_url") or f"{REPO_URL}/releases/tag/{tag}"),
        assets=assets,
        prerelease=bool(item.get("prerelease", False)),
    )


def fetch_latest_release(
    owner: str = REPO_OWNER,
    repo: str = REPO_NAME,
    timeout: float = 10.0,
    session: Any | None = None,
    include_prerelease: bool = False,
    mirror: str = DEFAULT_MIRROR_CHOICE,
) -> ReleaseInfo | None:
    http = session or requests.Session()
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"BiliOrderSong-Updater/{APP_VERSION}",
    }
    raw_base = f"https://api.github.com/repos/{owner}/{repo}/releases"
    errors: list[str] = []
    candidates = api_mirror_candidates(mirror)

    for idx, opt in enumerate(candidates):
        mirror_prefix = opt["url"]
        base = apply_mirror_to_url(raw_base, mirror_prefix)
        try:
            try:
                resp = http.get(f"{base}/latest", headers=headers, timeout=timeout)
                if resp.status_code == 200:
                    info = _parse_release_payload(resp.json())
                    if info is not None:
                        info.mirror_key = normalize_mirror_choice(mirror)
                        return info
                    return None
                if resp.status_code == 404:
                    resp_list = http.get(base, params={"per_page": 20}, headers=headers, timeout=timeout)
                    if resp_list.status_code == 404 and base.endswith("/releases/latest"):
                        pass
                    if resp_list.status_code == 200:
                        items = resp_list.json()
                        if isinstance(items, list):
                            valid = []
                            for item in items:
                                parsed = _parse_release_payload(item)
                                if parsed is None or (parsed.prerelease and not include_prerelease):
                                    continue
                                valid.append(parsed)
                            if not valid:
                                return None
                            valid.sort(key=lambda r: parse_version(r.tag), reverse=True)
                            valid[0].mirror_key = normalize_mirror_choice(mirror)
                            return valid[0]
                        return None
                elif resp.status_code not in (404,):
                    raise RuntimeError(f"GitHub API 请求失败（HTTP {resp.status_code}）")
            except requests.RequestException as exc:
                raise RuntimeError(f"无法连接 GitHub：{exc}") from exc
        except Exception as exc:
            errors.append(f"{opt['label']}：{exc}")
            if session is not None:
                raise
            continue
    raise RuntimeError("所有更新源均连接失败（" + "；".join(errors[:3]) + "）")


def pick_asset(assets: list[dict[str, Any]], prefer_zip: bool) -> dict[str, Any] | None:
    """严格按运行形态选择更新包：文件夹版只用 zip，便携版只用 exe。"""
    valid = [
        a for a in (assets or [])
        if str(a.get("name", "")).strip()
        and not str(a.get("name", "")).lower().startswith("uninstall")
    ]
    ext = ".zip" if prefer_zip_flag(prefer_zip) else ".exe"
    files = [a for a in valid if str(a["name"]).lower().endswith(ext)]
    if not files:
        return None

    def score(a: dict[str, Any]) -> tuple[int, int]:
        n = str(a["name"]).lower()
        v = 0
        if "win" in n or "windows" in n:
            v += 4
        if prefer_zip:
            if "win64" in n or "folder" in n or "full" in n:
                v += 3
            if "portable" in n:
                v -= 2
        else:
            if "portable" in n:
                v += 8
            if "win64" in n or "setup" in n:
                v -= 4
        return (v, -len(n))

    return sorted(files, key=score, reverse=True)[0]


def prefer_zip_flag(val: bool) -> bool:
    return bool(val)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 256), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def download_asset(
    asset: dict[str, Any],
    dest_dir: Path | str,
    progress_cb: Callable[[int, int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    timeout: float = 20.0,
    mirror: str = DEFAULT_MIRROR_CHOICE,
) -> Path:
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    filename = re.sub(r'[\\/:*?"<>|]', "_", str(asset["name"]))
    target = dest / filename
    expected_size = int(asset.get("size") or 0)

    errors: list[str] = []
    candidates = download_url_candidates(str(asset["url"]), mirror)
    for idx, url in enumerate(candidates):
        if idx > 0:
            target.unlink(missing_ok=True)
        try:
            with requests.get(url, stream=True, timeout=timeout, allow_redirects=True, headers={"User-Agent": "BiliOrderSong-Updater"}) as resp:
                resp.raise_for_status()
                total = int(resp.headers.get("Content-Length") or expected_size or 0)
                received = 0
                with open(target, "wb") as fh:
                    for chunk in resp.iter_content(chunk_size=1024 * 128):
                        if cancel_check and cancel_check():
                            fh.close()
                            target.unlink(missing_ok=True)
                            raise InterruptedError("更新下载已取消")
                        if chunk:
                            fh.write(chunk)
                            received += len(chunk)
                            if progress_cb:
                                progress_cb(received, total)
            if expected_size > 0 and target.stat().st_size != expected_size:
                target.unlink(missing_ok=True)
                raise RuntimeError("下载文件大小不完整")
            return target
        except InterruptedError:
            raise
        except Exception as exc:
            target.unlink(missing_ok=True)
            errors.append(f"源 {idx + 1} 失败（{exc}）")
            continue
    raise RuntimeError("所有更新源下载均失败：" + "；".join(errors[:4]))


def _ps_quote(text: str | Path) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def _get_parent_pid() -> int | None:
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESSENTRY32(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_char * 260),
            ]

        kernel32 = ctypes.windll.kernel32
        snap = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
        if snap == -1:
            return None
        try:
            pe = PROCESSENTRY32()
            pe.dwSize = ctypes.sizeof(PROCESSENTRY32)
            cur = int(os.getpid())
            if not kernel32.Process32First(snap, ctypes.byref(pe)):
                return None
            while True:
                if int(pe.th32ProcessID) == cur:
                    ppid = int(pe.th32ParentProcessID)
                    return ppid if ppid and ppid != cur else None
                if not kernel32.Process32Next(snap, ctypes.byref(pe)):
                    break
        finally:
            kernel32.CloseHandle(snap)
    except Exception:
        return None
    return None


def build_apply_script(
    pid: int,
    downloaded_file: Path | str,
    current_exe: Path | str,
    work_dir: Path | str,
) -> tuple[Path, Path]:
    """生成 PowerShell 更新脚本：等待旧进程退出、覆盖文件、重启软件、清理临时目录。

    返回 (脚本路径, 重启后要运行的目标 exe 路径)。
    """
    dl = Path(downloaded_file).resolve()
    cur = Path(current_exe).resolve()
    work = Path(work_dir).resolve()
    work.mkdir(parents=True, exist_ok=True)
    script_path = work / "apply_update.ps1"

    lines = [
        "$ErrorActionPreference = 'Stop'",
        f"$pidToWait = {int(pid)}",
        f"$parentPid = {int(_get_parent_pid() or 0)}",
        f"$source = {_ps_quote(dl)}",
        f"$target = {_ps_quote(cur)}",
        f"$workDir = {_ps_quote(work)}",
        "while (Get-Process -Id $pidToWait -ErrorAction SilentlyContinue) { Start-Sleep -Milliseconds 500 }",
        "while ($parentPid -gt 0 -and (Get-Process -Id $parentPid -ErrorAction SilentlyContinue) -and ((Get-Process -Id $parentPid).ProcessName -like '*BiliOrderSong*')) { Start-Sleep -Milliseconds 500 }",
        "Start-Sleep -Seconds 1",
    ]

    lines.append("function Invoke-Retry([scriptblock]$action) { for ($i = 0; $i -lt 30; $i++) { try { & $action; return } catch { Start-Sleep -Milliseconds 1000 } } throw 'update file locked' }")

    if str(dl).lower().endswith(".zip"):
        unpack_dir = work / "unpacked"
        lines += [
            f"$unpack = {_ps_quote(unpack_dir)}",
            "if (Test-Path $unpack) { Remove-Item -LiteralPath $unpack -Recurse -Force -ErrorAction SilentlyContinue }",
            "Add-Type -AssemblyName System.IO.Compression.FileSystem",
            "$archive = [System.IO.Compression.ZipFile]::OpenRead($source)",
            "try { $destFull = [IO.Path]::GetFullPath($unpack); foreach ($entry in $archive.Entries) { $rel = $entry.FullName -replace '/', '\\'; $tp = [IO.Path]::GetFullPath((Join-Path $destFull $rel)); if (-not $tp.StartsWith($destFull, [StringComparison]::OrdinalIgnoreCase)) { throw 'invalid zip entry path' }; if ([string]::IsNullOrEmpty($entry.Name)) { New-Item -ItemType Directory -Path $tp -Force | Out-Null } else { New-Item -ItemType Directory -Path (Split-Path $tp -Parent) -Force | Out-Null; $src = $entry.Open(); try { $dst = [System.IO.File]::Create($tp); try { $src.CopyTo($dst) } finally { $dst.Dispose() } } finally { $src.Dispose() } } } } finally { $archive.Dispose() }",
            f"$searchName = {_ps_quote(cur.name)}",
            "$innerExe = Get-ChildItem -Path $unpack -Filter $searchName -File -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1",
            "if (-not $innerExe) { throw 'main exe not found in update zip' }",
            "$innerRoot = $innerExe.DirectoryName",
            "$destDir = Split-Path $target -Parent",
            "Invoke-Retry { robocopy $innerRoot $destDir /E /IS /IT /R:2 /W:1 | Out-Null; if ($LASTEXITCODE -gt 7) { throw 'robocopy failed' } }",
            "$targetToRun = Join-Path $destDir (Split-Path $target -Leaf)",
        ]
    else:
        lines.append(f"$targetToRun = {_ps_quote(cur)}")
        lines.append("Invoke-Retry { Copy-Item -LiteralPath $source -Destination $target -Force }")
    lines += [
        "Start-Process -FilePath $targetToRun -WorkingDirectory (Split-Path $targetToRun -Parent)",
        "Start-Sleep -Seconds 2",
        f"Remove-Item -LiteralPath {_ps_quote(dl)} -Force -ErrorAction SilentlyContinue",
        "Remove-Item -LiteralPath $workDir -Recurse -Force -ErrorAction SilentlyContinue",
        f"Remove-Item -LiteralPath {_ps_quote(script_path)} -Force -ErrorAction SilentlyContinue",
    ]
    script_path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    return script_path, cur


def launch_apply_and_exit(script_path: Path, on_before_exit: Any | None = None) -> None:
    kwargs: dict[str, Any] = {"close_fds": True}
    if sys.platform.startswith("win"):
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", str(script_path)],
        **kwargs,
    )
    if on_before_exit is not None:
        on_before_exit()

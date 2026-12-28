#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一键构建并发布「更好的聊天互通」到 GitHub Releases（方案 B 推送源）。

默认仓库：yakumoran233/CrossChat-Releases
发布内容（每次都会做 SHA-256 与隐私脱敏检查）：
  1. CrossChat-<ver>.exe          精简本体（不内置 mapdata，排除 numpy/avif 减小体积）
  2. CrossChat-mapdata-<ver>.zip  地图数据包（zip 内顶层为 mapdata/）
  3. version.json                 更新清单（最后上传，含精确 asset_id / size / sha256）

GitHub 凭据获取顺序：环境变量 GITHUB_TOKEN / GH_TOKEN → git credential fill（读取本机已登录凭据）。
Token 只保存在内存中，绝不写入代码、仓库或 Release。

用法：
  python scripts/publish_release.py                  # 完整构建 + 发布当前 VERSION
  python scripts/publish_release.py --skip-build     # 复用 dist/CrossChat.exe 与已生成的地图 zip 直接发布
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BRIDGE = ROOT / "bridge"
sys.path.insert(0, str(BRIDGE))

DEFAULT_REPO = "yakumoran233/CrossChat-Releases"
MIRRORS = ["https://gh-proxy.com/", "https://ghproxy.net/", "https://ghfast.top/"]
# 本地隐私拦截名单读取：不写死任何个人敏感串到公开脚本里。
# 名单来源：① 不提交到 git 的 scripts/.privacy_blocklist.local（每行一个串）；② 本机 config.json 里的面板密钥/Token 等。
def load_forbidden_strings() -> tuple[str, ...]:
    found = set()
    local_list = Path(__file__).resolve().parent / ".privacy_blocklist.local"
    if local_list.is_file():
        for line in local_list.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                found.add(s)
    cfg_path = ROOT / "config.json"
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))

            def _walk(v: object, key: str = "") -> None:
                kl = key.lower()
                if isinstance(v, dict):
                    for k, vv in v.items():
                        _walk(vv, k)
                elif isinstance(v, list):
                    for vv in v:
                        _walk(vv, key)
                elif isinstance(v, (str, int)):
                    s = str(v).strip()
                    if len(s) >= 6 and any(w in kl for w in ("key", "token", "secret", "password")):
                        if not s.startswith(("ws://127.0.0.1", "http://127.0.0.1")):
                            found.add(s)

            _walk(cfg)
        except Exception:
            pass
    return tuple(sorted(found))


def current_version() -> str:
    text = (BRIDGE / "bot.py").read_text(encoding="utf-8")
    m = re.search(r'^VERSION\s*=\s*"([^"]+)"', text, re.M)
    if not m:
        raise RuntimeError("未能在 bridge/bot.py 中找到 VERSION")
    return m.group(1)


def get_github_token() -> str:
    for env in ("GITHUB_TOKEN", "GH_TOKEN"):
        v = os.environ.get(env, "").strip()
        if v:
            return v
    p = subprocess.run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        text=True, capture_output=True, check=False,
    )
    for line in p.stdout.splitlines():
        if line.startswith("password="):
            tok = line.split("=", 1)[1].strip()
            if tok:
                return tok
    raise RuntimeError("未找到 GitHub 凭据：请先在本机 git 登录 GitHub，或设置环境变量 GITHUB_TOKEN")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def assert_no_forbidden(label: str, blobs: list[tuple[str, bytes]]) -> None:
    hits = []
    forbidden = load_forbidden_strings()
    for name, data in blobs:
        for s in forbidden:
            for enc in ("utf-8", "utf-16-le", "gbk"):
                if s.encode(enc) in data:
                    hits.append(f"{name}: 含敏感串 {s} ({enc})")
                    break
    if hits:
        raise RuntimeError("隐私脱敏检查未通过，已中止发布：\n  " + "\n  ".join(hits[:20]))
    print(f"[privacy] {label} 脱敏检查通过（无个人 QQ/群号/面板 IP/密钥）")


def build_slim_exe(ver: str, out_dir: Path) -> Path:
    dll_arg = []
    dll = ROOT / "CrossChat.dll"
    if dll.is_file():
        dll_arg = ["--add-data", f"{dll};."]
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile", "--windowed",
        "--name", "CrossChat",
        "--exclude-module", "numpy",
        "--exclude-module", "PIL._avif",
        "--exclude-module", "PIL._webp",
        "--exclude-module", "PIL._imagingcms",
        "--icon", str(BRIDGE / "icon.ico"),
        "--version-file", str(BRIDGE / "version_info.txt"),
        "--add-data", f"{BRIDGE / 'web' / 'index.html'};web",
        "--add-data", f"{BRIDGE / 'dinosaur_names.json'};.",
        "--add-data", f"{BRIDGE / 'ark_glossary.json'};.",
        *dll_arg,
        "--distpath", str(out_dir),
        "--workpath", str(ROOT / "build" / "publish_exe"),
        "--specpath", str(ROOT / "build"),
        str(BRIDGE / "bot.py"),
    ]
    print("[build] 打包精简本体 CrossChat.exe（不内置 mapdata）…")
    subprocess.run(cmd, cwd=str(ROOT), check=True)
    exe = out_dir / "CrossChat.exe"
    if not exe.is_file():
        raise RuntimeError("PyInstaller 未产出 CrossChat.exe")
    # 确认内嵌归档里没有 mapdata
    from PyInstaller.archive.readers import CArchiveReader  # type: ignore
    arch = CArchiveReader(str(exe))
    names = list(arch.toc.keys()) if isinstance(arch.toc, dict) else [x[0] for x in arch.toc]
    if any("mapdata" in n.lower() for n in names):
        raise RuntimeError("精简本体里仍然混入了 mapdata，请检查打包参数")
    assert_no_forbidden(f"CrossChat-{ver}.exe", [("exe", exe.read_bytes())])
    return exe


def build_mapdata_zip(ver: str, out_dir: Path) -> Path:
    src = BRIDGE / "mapdata"
    if not (src / "maps.json").is_file():
        raise RuntimeError(f"缺少地图源数据 {src}")
    zip_path = out_dir / f"CrossChat-mapdata-{ver}.zip"
    print(f"[build] 压缩地图数据包 {zip_path.name} …")
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for f in sorted(src.rglob("*")):
            if f.is_file():
                arcname = "mapdata/" + f.relative_to(src).as_posix()
                z.write(f, arcname)
    with zipfile.ZipFile(zip_path) as z:
        if "mapdata/maps.json" not in z.namelist() or z.testzip() is not None:
            raise RuntimeError("地图数据包 zip 校验失败")
    with zipfile.ZipFile(zip_path) as z:
        json_blobs = [(n, z.read(n)) for n in z.namelist() if n.endswith(".json")]
    assert_no_forbidden(zip_path.name, json_blobs)
    return zip_path


class GitHubReleases:
    def __init__(self, token: str, repo: str):
        self.token = token
        self.repo = repo
        self.api = f"https://api.github.com/repos/{repo}"

    def _req(self, method: str, url: str, data: bytes | None = None,
             content_type: str | None = None, allow_404: bool = False) -> dict | None:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "CrossChat-Release-Publisher",
        }
        if content_type:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                body = resp.read()
                if not body:
                    return {}
                return json.loads(body.decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            if allow_404 and exc.code == 404:
                return None
            raise RuntimeError(f"GitHub API {method} {url} 失败：HTTP {exc.code} {body[:600]}") from exc

    def ensure_release(self, tag: str, notes: str) -> dict:
        rel = self._req("GET", f"{self.api}/releases/tags/{urllib.parse.quote(tag)}", allow_404=True)
        payload = json.dumps({
            "tag_name": tag, "name": tag, "body": notes,
            "draft": False, "prerelease": False, "generate_release_notes": False,
        }, ensure_ascii=False).encode("utf-8")
        if rel:
            print(f"[release] 更新已存在的 Release {tag}（id={rel['id']}）说明")
            return self._req("PATCH", f"{self.api}/releases/{rel['id']}", payload, "application/json")  # type: ignore
        print(f"[release] 创建新 Release {tag}")
        return self._req("POST", f"{self.api}/releases", payload, "application/json")  # type: ignore

    def upload_asset(self, release_id: int, path: Path, label: str = "") -> dict:
        name = path.name
        # 删除同名旧资产，避免重发冲突
        assets = self._req("GET", f"{self.api}/releases/{release_id}/assets?per_page=100") or []
        for a in assets:
            if a.get("name") == name:
                print(f"[asset] 删除旧资产 {name}")
                self._req("DELETE", f"{self.api}/releases/assets/{a['id']}")
        url = (f"https://uploads.github.com/repos/{self.repo}/releases/{release_id}/assets?name="
               + urllib.parse.quote(name))
        data = path.read_bytes()
        print(f"[asset] 上传 {name}（{len(data) / 1024 / 1024:.2f} MB）…")
        t0 = time.time()
        res = self._req("POST", url, data, "application/octet-stream")
        print(f"[asset] {label or name} 上传完成，耗时 {time.time() - t0:.1f}s")
        return res  # type: ignore

def upload_named_asset(gh: GitHubReleases, release_id: int, content: bytes, filename: str) -> dict:
    assets = gh._req("GET", f"{gh.api}/releases/{release_id}/assets?per_page=100") or []
    for a in assets:
        if a.get("name") == filename:
            gh._req("DELETE", f"{gh.api}/releases/assets/{a['id']}")
    url = (f"https://uploads.github.com/repos/{gh.repo}/releases/{release_id}/assets?name="
           + urllib.parse.quote(filename))
    return gh._req("POST", url, content, "application/octet-stream")  # type: ignore


def asset_descriptor(up: dict) -> dict:
    digest = str(up.get("digest") or "").lower().replace("sha256:", "")
    return {
        "name": up["name"],
        "size": int(up["size"]),
        "sha256": digest or sha256_from_url(str(up.get("browser_download_url") or "")),
        "asset_id": up["id"],
        "url": up.get("browser_download_url") or "",
    }


def sha256_from_url(url: str) -> str:
    if not url:
        return ""
    with urllib.request.urlopen(url, timeout=300) as r:
        h = hashlib.sha256()
        while True:
            b = r.read(1024 * 1024)
            if not b:
                break
            h.update(b)
        return h.hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser(description="构建并发布更好的聊天互通到 GitHub Releases")
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--version", default=current_version())
    ap.add_argument("--notes-file", default="", help="更新日志 markdown 文件路径")
    ap.add_argument("--skip-build", action="store_true", help="复用 dist/CrossChat.exe 和地图 zip，不重新 PyInstaller")
    args = ap.parse_args()

    ver = str(args.version).strip().lstrip("vV")
    tag = f"v{ver}"
    out_dir = ROOT / "dist" / "release_assets"
    out_dir.mkdir(parents=True, exist_ok=True)

    exe_path = out_dir / f"CrossChat-{ver}.exe"
    zip_path = out_dir / f"CrossChat-mapdata-{ver}.zip"

    if args.skip_build:
        src_exe = ROOT / "dist" / "CrossChat.exe"
        if not src_exe.is_file():
            raise RuntimeError("dist/CrossChat.exe 不存在，不能 --skip-build")
        from PyInstaller.archive.readers import CArchiveReader  # type: ignore
        arch = CArchiveReader(str(src_exe))
        names = list(arch.toc.keys()) if isinstance(arch.toc, dict) else [x[0] for x in arch.toc]
        if any("mapdata" in n.lower() for n in names):
            raise RuntimeError("dist/CrossChat.exe 内仍含 mapdata，请先用精简参数重新打包")
        exe_path.write_bytes(src_exe.read_bytes())
        if not zip_path.is_file():
            build_mapdata_zip(ver, out_dir)
    else:
        built = build_slim_exe(ver, out_dir)
        if built != exe_path:
            exe_path.write_bytes(built.read_bytes())
        zip_path = build_mapdata_zip(ver, out_dir)

    # 本地 sha256 与大小（与上传后 GitHub 返回值互相校验）
    local_exe_sha, local_zip_sha = sha256_file(exe_path), sha256_file(zip_path)
    assert_no_forbidden("最终发布文件", [("exe", exe_path.read_bytes()), ("zip", zip_path.read_bytes())])

    notes_file = Path(args.notes_file) if args.notes_file else (ROOT / "docs" / f"RELEASE_{tag}.md")
    notes = notes_file.read_text(encoding="utf-8") if notes_file.is_file() else (
        f"## 更好的聊天互通 {tag}\n\n- 精简本体 + 面板一键下载部署地图数据包\n- 顶栏一键在线更新（国内镜像 + SHA-256 校验）\n")

    token = get_github_token()
    gh = GitHubReleases(token, args.repo)
    # 开源仓库默认 public（确保公开可下载）
    try:
        gh._req("PATCH", gh.api, json.dumps({"private": False}).encode("utf-8"), "application/json")
    except Exception as exc:
        print(f"[warn] 确认仓库公开属性失败（继续发布）：{exc}")

    rel = gh.ensure_release(tag, notes)
    rel_id = int(rel["id"])
    up_exe = gh.upload_asset(rel_id, exe_path)
    up_zip = gh.upload_asset(rel_id, zip_path)

    # 上传后用 GitHub 返回的 size/sha256 与本地对比，杜绝传错文件
    exe_info = asset_descriptor(up_exe)
    zip_info = asset_descriptor(up_zip)
    if exe_info["size"] != exe_path.stat().st_size or (exe_info["sha256"] and exe_info["sha256"] != local_exe_sha):
        raise RuntimeError(f"本体上传后 GitHub 元数据与本地不一致：{exe_info}")
    if zip_info["size"] != zip_path.stat().st_size or (zip_info["sha256"] and zip_info["sha256"] != local_zip_sha):
        raise RuntimeError(f"地图包上传后 GitHub 元数据与本地不一致：{zip_info}")

    manifest = {
        "version": ver,
        "tag": tag,
        "notes": notes,
        "published_at": rel.get("published_at") or "",
        "exe": exe_info,
        "mapdata": {**zip_info, "pack_version": ver},
    }
    vj_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    # 最后一步替换 version.json，保证客户端永远只看到完整可下载的清单
    up_vj = upload_named_asset(gh, rel_id, vj_bytes, "version.json")
    print(f"[ok] version.json 已上传（asset_id={up_vj['id']}，大小 {up_vj['size']} 字节）")

    # 模拟客户端拉一次公网 version.json（先 GitHub API 直读确认内容正确）
    vj_api_url = f"{gh.api}/releases/assets/{up_vj['id']}"
    req = urllib.request.Request(vj_api_url, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/octet-stream", "User-Agent": "verify",
    })
    with urllib.request.urlopen(req, timeout=60) as r:
        pub = json.loads(r.read().decode("utf-8"))
    assert pub["version"] == ver and pub["exe"]["sha256"] == local_exe_sha, "公网清单内容校验失败"
    print("[verify] GitHub 公网清单 version.json 回读校验通过 ✅")

    # 检查国内镜像是否可达（首个镜像失败不阻塞，脚本只报告）
    for m in MIRRORS:
        murl = m.rstrip("/") + "/" + exe_info["url"] + f"?t={int(time.time())}"
        try:
            req = urllib.request.Request(murl, method="HEAD", headers={"User-Agent": "verify"})
            with urllib.request.urlopen(req, timeout=15) as r:
                print(f"[mirror] {m} 可达（HTTP {r.status}）")
                break
        except Exception as exc:
            print(f"[mirror] {m} 暂不可达（客户端会自动换镜像）：{exc}")

    print("\n发布成功：")
    print(f"  Release: https://github.com/{args.repo}/releases/tag/{tag}")
    print(f"  本体:    {exe_info['name']} ({exe_info['size'] / 1024 / 1024:.2f} MiB, sha256={local_exe_sha[:16]}…)")
    print(f"  地图包:  {zip_info['name']} ({zip_info['size'] / 1024 / 1024:.2f} MiB, sha256={local_zip_sha[:16]}…)")


if __name__ == "__main__":
    main()

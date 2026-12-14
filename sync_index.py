#!/usr/bin/env python3
"""重新生成 README：按 group-* topics 把仓库分组。

用法：
    python sync_index.py            # 用本机 gh 的凭证
    GH_TOKEN=xxx python sync_index.py

分组规则完全由仓库 topics 决定：
    想换分组 → 改仓库标签 → 重跑此脚本。
"""
import json
import os
import subprocess
import sys
import urllib.request

GROUPS = [
    ("group-mini-games", "小游戏合集", "点击「在线游玩」即可在浏览器中开玩。"),
    ("group-game-design", "游戏策划", "战斗/系统/关卡拆解、策划案与设计方法论"),
    ("group-game-ops", "游戏运营", "玩家社区研究、反馈分析与运营决策"),
    ("group-social-science", "社科与政策研究", "定量方法、政策研判与行业研究"),
    ("group-fork", "Fork 自他人", "上游他人仓库的二次利用或学习副本"),
]

GROUP_TOPICS = {g[0] for g in GROUPS}
GAMES = {
    "chenergou847/cat-food-riot": ("基米的晚宴", "三只猫闯进西式晚宴。点桌面发射，飞行中再点一下放技能。"),
    "chenergou847/hanabi-serenade": ("花火小夜曲 · 四季的信", "跟着钢琴曲消除星星，点亮烟花，完成暹罗猫的心愿。"),
}
API = "https://api.github.com"


def slug(title):
    """GitHub 标题锚点规则：小写、去标点、空格转连字符。"""
    out = []
    for ch in title.strip().lower():
        if ch.isalnum() or ch in "-_" or ord(ch) > 127:
            out.append(ch)
        elif ch == " ":
            out.append("-")
    return "".join(out)


def token():
    tok = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if tok:
        return tok.strip()
    out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True)
    if out.returncode == 0:
        return out.stdout.strip()
    sys.exit("找不到 GitHub token：请设置 GH_TOKEN，或先 gh auth login")


def _have_gh():
    return subprocess.run(["gh", "--version"], capture_output=True).returncode == 0


def get(path, tok):
    """取一次 API，返回 (json, next_url)。path 可以是路径或完整 URL。"""
    if _have_gh():
        p = subprocess.run(
            ["gh", "api", "-i", path],
            capture_output=True, env={**os.environ, "GH_TOKEN": tok},
        )
        if p.returncode != 0:
            raise RuntimeError(p.stderr.decode("utf-8", "replace"))
        raw = p.stdout.decode("utf-8", "replace")
        head, _, body = raw.partition("\r\n\r\n")
        if not body:
            head, _, body = raw.partition("\n\n")
        link = ""
        for line in head.splitlines():
            if line.lower().startswith("link:"):
                link = line.split(":", 1)[1].strip()
        return json.loads(body), link

    url = path if path.startswith("http") else f"{API}{path}"
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {tok}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "repo-index-sync",
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r), r.headers.get("Link", "")


def list_repos(tok):
    repos, url = [], "/user/repos?per_page=100&sort=updated&affiliation=owner,organization_member"
    while url:
        batch, link = get(url, tok)
        repos.extend(batch)
        url = None
        for part in link.split(","):
            if 'rel="next"' in part:
                url = part.split("<")[1].split(">")[0]
    return repos


def cell(text, limit=96):
    text = " ".join((text or "").split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text.replace("|", "\\|") or "—"


def build_readme(repos, owner):
    buckets = {g[0]: [] for g in GROUPS}
    for r in repos:
        if not r["topics"]:
            continue
        for t in r["topics"]:
            if t in GROUP_TOPICS:
                buckets[t].append(r)

    total = sum(len(v) for v in buckets.values())
    lines = [
        f"# {owner} · 仓库导航",
        "",
        "全部仓库按类别归档。分类靠仓库的 `group-*` 标签驱动，标签改完重跑 `sync_index.py` 即可更新本页。",
        "",
        "| 分类 | 数量 | 对应标签 |",
        "| :--- | ---: | :--- |",
    ]
    for key, title, _ in GROUPS:
        lines.append(f"| [{title}](#{slug(title)}) | {len(buckets[key])} | `{key}` |")
    lines.append(f"| **合计** | **{total}** | |")

    for key, title, desc in GROUPS:
        items = sorted(buckets[key], key=lambda r: r["pushed_at"], reverse=True)
        lines += ["", f"## {title}", "", f"> {desc}", ""]
        if not items:
            lines += ["_暂无仓库_"]
            continue
        if key == "group-mini-games":
            lines += ["| 游戏 | 玩法 | 试玩 | 源码 |", "| :--- | :--- | :--- | :--- |"]
            for r in items:
                name, info = GAMES.get(r["full_name"], (r["name"], r.get("description")))
                play = "—"
                if r.get("has_pages") and not r["private"]:
                    url = f"https://{r['owner']['login']}.github.io/{r['name']}/"
                    play = f"[在线游玩]({url})"
                lines.append(f"| **{cell(name)}** | {cell(info)} | {play} | [{r['name']}]({r['html_url']}) |")
            continue
        lines += ["| 仓库 | 说明 | 语言 | 最近提交 |", "| :--- | :--- | :--- | :--- |"]
        for r in items:
            lock = " 🔒" if r["private"] else ""
            fork = " ⑂" if r["fork"] else ""
            extra = ", ".join(f"`{t}`" for t in r["topics"] if t not in GROUP_TOPICS)
            desc_text = cell(r.get("description"))
            if extra:
                desc_text += f"<br><sub>{extra}</sub>"
            lang = (r.get("language") or "—")
            lines.append(
                f"| [{r['name']}]({r['html_url']}){lock}{fork} | {desc_text} | {lang} | {r['pushed_at'][:10]} |"
            )

    lines += [
        "",
        "---",
        "",
        "<sub>🔒 私有仓库 ｜ ⑂ Fork 自上游。本页由 `sync_index.py` 自动生成，请勿手改。</sub>",
        "",
    ]
    return "\n".join(lines)


def main():
    tok = token()
    repos = list_repos(tok)
    me = get("/user", tok)[0]["login"]
    readme = build_readme(repos, me)
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "README.md")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(readme)
    print(f"写入 {path}（{len(repos)} 个仓库）")


if __name__ == "__main__":
    main()

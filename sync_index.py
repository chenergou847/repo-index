#!/usr/bin/env python3
"""重新生成仓库导航：README.md（GitHub 首页）与 index.html（GitHub Pages 网页版）。

只收录公开仓库：
    - 数据只取自公开接口（用户的公开仓库 + 指定组织的公开仓库），拿到后再过滤一次 private；
    - 仓库转为私有后，下次同步自动撤出；新建的公开仓库自动收入；
    - 分类由仓库的 group-* topics 决定，没有分组标签的公开仓库先归入「未分类」。

用法：
    python sync_index.py                  # 本机运行：优先读 GH_TOKEN / GITHUB_TOKEN，否则用 gh auth token
    GH_TOKEN=xxx python sync_index.py     # CI：secrets.GITHUB_TOKEN 就够（只读公开数据 + 写回本仓库）
"""
import datetime as dt
import html
import json
import math
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

# ---------------------------------------------------------------- 配置

OWNER = "chenergou847"
ORGS = ["demo-global-policy-intelligence"]  # 一并收录的公开组织（只取公开仓库）
SELF_REPO = "repo-index"                    # 导航仓库自身不列入导航
SITE_URL = f"https://{OWNER}.github.io/{SELF_REPO}/"

# (topic, 分类名, 一句话说明, 版式)   版式：games = 小游戏卡片，list = 仓库列表
GROUPS = [
    ("group-mini-games", "小游戏合集", "点击「在线游玩」即可在浏览器中开玩。", "games"),
    ("group-game-design", "游戏策划", "战斗、系统与关卡拆解，策划案与设计方法论。", "list"),
    ("group-game-ops", "游戏运营", "玩家社区研究、反馈分析与运营决策。", "list"),
    ("group-social-science", "社科与政策研究", "定量方法、政策研判与行业研究。", "list"),
    ("group-fork", "Fork 自他人", "上游他人仓库的二次利用或学习副本。", "list"),
]
# 没有 group-* 标签的公开仓库自动落到这里（key 不是 topic，仅作栏目标识）
OTHER = ("other", "未分类", "还没有打上 group-* 标签的公开仓库。给仓库加上对应标签，下次同步就会自动归位。", "list")
GROUP_TOPICS = {g[0] for g in GROUPS}

# 小游戏合集里的特别展示（键为 full_name，值为标题、玩法与封面）。
# live_cover：每次同步都从游戏线上页面与源码实时读出最新封面由哪些素材拼成
#   （背景 + 按姿态裁切的原画覆盖层 + 标题 Logo，与游戏标题页一致），
#   浏览器打开页面时还会再实时读一次，游戏换了封面刷新即生效。
# fallback_cover：只在该游戏的线上页面读不到时兜底显示的背景图（相对于它的 Pages 站点）。
# 没列在这里的仓库按普通列表项展示。
GAMES = {
    "chenergou847/cat-food-riot": {
        "play_only": True,
        "name": "基米的晚宴",
        "desc": "三只猫闯进西式晚宴。点桌面发射，飞行中再点一下放技能。",
        "note": "免费游玩，无需账号，支持鼠标、键盘与触屏",
        "live_cover": True,
        "fallback_cover": "assets/paris-g.webp",
    },
    "chenergou847/hanabi-serenade": {
        "name": "花火小夜曲 · 四季的信",
        "desc": "跟着钢琴曲消除星星，点亮烟花，完成暹罗猫的心愿。",
    },
}

LANG_COLORS = {
    "Python": "#3572A5",
    "HTML": "#e34c26",
    "JavaScript": "#f1e05a",
    "TypeScript": "#3178c6",
    "CSS": "#663399",
    "SCSS": "#c6538c",
    "Vue": "#41b883",
    "Jupyter Notebook": "#DA5B0B",
    "Shell": "#89e051",
    "C": "#555555",
    "C++": "#f34b7d",
    "C#": "#178600",
    "R": "#198CE7",
    "Astro": "#ff5a03",
}

API = "https://api.github.com"

# ---------------------------------------------------------------- GitHub API


def token():
    """优先环境变量，其次本机 gh 登录态；都没有就匿名运行（限额很低，仅作兜底）。"""
    tok = (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
    if tok:
        return tok
    try:
        out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=15)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except Exception:
        pass
    return None


def get(path, tok):
    """取一次 API，返回 (json, next_url)。path 可以是路径或完整 URL。

    带令牌请求公开资源失败（无权限 / 令牌失效）时，退回匿名再试一次——
    公开数据本身不需要登录，令牌只是提高限额。
    """
    url = path if path.startswith("http") else f"{API}{path}"
    base = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "repo-index-sync",
    }
    auths = ([f"Bearer {tok}"] if tok else []) + [None]
    last_err = "未知错误"
    for auth in auths:
        headers = dict(base)
        if auth:
            headers["Authorization"] = auth
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r), r.headers.get("Link", "")
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            last_err = f"GitHub API {e.code} · {url} · {detail}"
            if auth and e.code in (401, 403, 404):
                continue
            raise RuntimeError(last_err) from None
        except urllib.error.URLError as e:
            raise RuntimeError(f"网络错误 · {url} · {e.reason}") from None
    raise RuntimeError(last_err)


def paged(path, tok):
    """沿 Link: rel="next" 翻完所有分页。"""
    items, url = [], path
    while url:
        batch, link = get(url, tok)
        items.extend(batch)
        nxt = None
        for part in (link or "").split(","):
            if 'rel="next"' in part and "<" in part:
                nxt = part.split("<")[1].split(">")[0]
        url = nxt
    return items


def list_public_repos(tok):
    """只取公开仓库：用户公开仓库 + 各公开组织的公开仓库，并二次过滤 private。"""
    sources = [f"/users/{OWNER}/repos?per_page=100&type=owner&sort=updated"]
    sources += [f"/orgs/{org}/repos?per_page=100&type=public&sort=updated" for org in ORGS]
    repos, seen = [], set()
    for src in sources:
        for r in paged(src, tok):
            if r.get("private") or r.get("visibility", "public") != "public":
                continue
            if r["name"] == SELF_REPO and r["owner"]["login"].lower() == OWNER.lower():
                continue
            if r["full_name"] not in seen:
                seen.add(r["full_name"])
                repos.append(r)
    return repos


def attach_pages(repos, tok):
    """为开了 GitHub Pages 的仓库补上在线地址 pages_url 与发布分支 pages_branch。"""
    for r in repos:
        r["pages_url"] = None
        r["pages_branch"] = "main"
        if not r.get("has_pages"):
            continue
        try:
            info, _ = get(f"/repos/{r['full_name']}/pages", tok)
            r["pages_url"] = info.get("html_url") or None
            r["pages_branch"] = (info.get("source") or {}).get("branch") or "main"
        except Exception:
            r["pages_url"] = f"https://{r['owner']['login'].lower()}.github.io/{r['name']}/"
        if r["pages_url"] and not r["pages_url"].endswith("/"):
            r["pages_url"] += "/"


# ---------------------------------------------------------------- 实时封面

RAW_BASE = "https://raw.githubusercontent.com"

# 取不到源码时的默认版式（与 cat-food-riot 的 sprites.js / home.js 默认写法一致）
COVER_DEFAULT_BG_BOX = {"x": -4.0, "y": -4.0, "w": 1288.0, "h": 728.0}
COVER_DEFAULT_ART_SIZE = (1672.0, 941.0)
COVER_DEFAULT_LOGO_POSE = {"x": 257.0, "y": 205.0, "rot": -0.063, "dx": -207.0, "dy": -190.0, "w": 414.0, "h": 386.0}


def fetch_text(url):
    """读公开的网页 / 源码文本（GitHub Pages、raw.githubusercontent.com）。"""
    req = urllib.request.Request(url, headers={"User-Agent": "repo-index-sync", "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read().decode("utf-8", "replace")
    except Exception as e:
        raise RuntimeError(f"{url} · {e}") from None


def _basename(path):
    return path.split("?")[0].rsplit("/", 1)[-1]


def _stem(path):
    name = _basename(path)
    return name.rsplit(".", 1)[0] if "." in name else name


def _leading_num(expr, default):
    m = re.match(r"\s*([+-]?(?:\d+\.?\d*|\.\d+))", expr or "")
    return float(m.group(1)) if m else default


def discover_live_cover(repo, pages_url, branch="main"):
    """从游戏的线上页面与源码实时推导「最新封面」怎么拼出来。

    1. 线上 Pages 的 index.html 里有带内容哈希的最新素材地址（const urls=[...]），
       游戏每次换图都会得到新地址；
    2. raw 上的 src/manifest.json（art 列表）说明每张图是什么；
    3. src/art/sprites.js 说明覆盖层怎么裁切（dadPose 路径、缩放基准），
       src/ui/home.js 说明背景画在哪、标题 Logo 画在哪。
    任何一步缺失都退回默认值或跳过该层；连线上页面都读不到时抛异常，由调用方兜底。
    """
    ts = int(dt.datetime.now().timestamp())
    raw = f"{RAW_BASE}/{repo}/{branch}/src"

    page = fetch_text(f"{pages_url}index.html?t={ts}")
    if GAMES.get(repo, {}).get("play_only"):
        images = {_stem(u): urllib.parse.urljoin(pages_url, u)
                  for u in re.findall(r'"(assets/[\w-]+\.webp\?v=[a-f0-9]+)"', page)}
        path = re.search(r'new Path2D\("(M 448 400 [^"]+)"\)', page)
        return dict(repo=repo, pages=pages_url, branch=branch, bg=images["paris-g"],
                    logo=images["logo-g"], overlay=images["dad-reference"] if path else None,
                    clip=path.group(1) if path else None, bg_box=COVER_DEFAULT_BG_BOX,
                    art_size=COVER_DEFAULT_ART_SIZE, logo_pose=COVER_DEFAULT_LOGO_POSE)
    m = re.search(r"(?:const|let|var)\s+urls\s*=\s*(\[[^\]]*\])", page)
    if not m:
        raise RuntimeError("线上页面里没有找到 urls 素材列表")
    urls = json.loads(m.group(1))
    urls_by_stem = {}
    for u in urls:
        if isinstance(u, str):
            urls_by_stem[_stem(u)] = urllib.parse.urljoin(pages_url, u)

    def grab(url):
        try:
            return fetch_text(f"{url}?t={ts}")
        except Exception as e:
            print(f"  ! {repo}：{url.rsplit('/', 2)[-1]} 读取失败（{e}）", file=sys.stderr)
            return ""

    art = []
    try:
        manifest = json.loads(fetch_text(f"{raw}/manifest.json?t={ts}"))
        art = [p for p in manifest.get("art", []) if isinstance(p, str)]
    except Exception as e:
        print(f"  ! {repo}：manifest.json 读取失败（{e}）", file=sys.stderr)
    sprites = grab(f"{raw}/art/sprites.js")
    home = grab(f"{raw}/ui/home.js")

    # 按文件名先猜一轮（素材都在 cover/ 下：logo 是标题，reference/dad 是原画覆盖层，其余是背景）
    cover_parts = [p for p in art if p.startswith("cover/")]
    bg_path = next((p for p in cover_parts if not any(k in p for k in ("logo", "reference", "dad"))), None)
    logo_path = next((p for p in cover_parts if "logo" in p), None)
    overlay_path = next((p for p in cover_parts if "reference" in p or "dad" in p), None)

    def art_path(snippet, pattern):
        mm = re.search(pattern, snippet, re.S) if snippet else None
        if not mm:
            return None
        try:
            p = art[int(mm.group(1))]
        except (ValueError, IndexError):
            return None
        return p if p.startswith("cover/") else None

    # 以游戏源码里的 art 索引为准：coverArt 里第一张是背景，裁切后叠的是覆盖层
    bg_box = dict(COVER_DEFAULT_BG_BOX)
    art_w, art_h = COVER_DEFAULT_ART_SIZE
    clip = None
    ca = re.search(r"function\s+coverArt\s*\([^)]*\)\s*\{(.*?)\}", sprites, re.S) if sprites else None
    if ca:
        body = ca.group(1)
        bg_path = art_path(body, r"drawImage\(\s*art\[(\d+)\]\s*,\s*x\s*,\s*y\s*,\s*w\s*,\s*h\s*\)") or bg_path
        overlay_path = art_path(body, r"clip\(\s*\w+\s*\)\s*;\s*c\.drawImage\(\s*art\[(\d+)\]") or overlay_path
        mm = re.search(r"scale\(\s*w\s*/\s*([\d.]+)\s*,\s*h\s*/\s*([\d.]+)\s*\)", body)
        if mm:
            art_w, art_h = float(mm.group(1)), float(mm.group(2))
        cm = re.search(r"clip\(\s*([A-Za-z_$][\w$]*)\s*\)", body)
        if cm:
            pm = re.search(
                re.escape(cm.group(1)) + r"\s*=\s*new\s+Path2D\(\s*(['\"])(.+?)\1\s*\)", sprites, re.S
            )
            if pm:
                clip = pm.group(2)

    logo_pose = dict(COVER_DEFAULT_LOGO_POSE)
    if home:
        cc = re.search(
            r"coverArt\(\s*(-?[\d.]+)\s*(?:\+[^,]*)?,\s*(-?[\d.]+)\s*(?:\+[^,]*)?,\s*([\d.]+)\s*,\s*([\d.]+)\s*\)",
            home,
        )
        if cc:
            bg_box = {"x": float(cc.group(1)), "y": float(cc.group(2)), "w": float(cc.group(3)), "h": float(cc.group(4))}
        lm = re.search(
            r"at\(\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*,\s*([^,]+?)\s*,\s*\(\)\s*=>\s*c\.drawImage\(\s*art\[(\d+)\]"
            r"\s*,\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*\)\s*\)",
            home,
        )
        if lm:
            logo_path = art_path(lm.group(0), r"art\[(\d+)\]") or logo_path
            logo_pose = {
                "x": float(lm.group(1)),
                "y": float(lm.group(2)),
                "rot": _leading_num(lm.group(3), COVER_DEFAULT_LOGO_POSE["rot"]),
                "dx": float(lm.group(5)),
                "dy": float(lm.group(6)),
                "w": float(lm.group(7)),
                "h": float(lm.group(8)),
            }

    def url_of(path):
        return urls_by_stem.get(_stem(path)) if path else None

    return {
        "repo": repo,
        "pages": pages_url,
        "branch": branch,
        "bg": url_of(bg_path),
        "logo": url_of(logo_path),
        "overlay": url_of(overlay_path) if clip else None,
        "clip": clip,
        "bg_box": bg_box,
        "art_size": (art_w, art_h),
        "logo_pose": logo_pose,
    }


def attach_live_covers(repos):
    """给配置了 live_cover 的游戏实时取封面组成；失败时退回只显示兜底背景图。"""
    by_name = {r["full_name"]: r for r in repos}
    for full, meta in GAMES.items():
        if not meta.get("live_cover"):
            continue
        r = by_name.get(full)
        if not r or not r.get("pages_url"):
            continue
        branch = r.get("pages_branch") or "main"
        try:
            spec = discover_live_cover(full, r["pages_url"], branch)
            if not spec.get("bg"):
                raise RuntimeError("素材地址里找不到封面背景图")
        except Exception as e:
            print(f"  ! {full}：实时封面获取失败（{e}）", file=sys.stderr)
            fb = meta.get("fallback_cover")
            if not fb:
                continue
            spec = {
                "repo": full,
                "pages": r["pages_url"],
                "branch": branch,
                "bg": urllib.parse.urljoin(r["pages_url"], fb),
                "logo": None,
                "overlay": None,
                "clip": None,
                "bg_box": {"x": 0.0, "y": 0.0, "w": 1280.0, "h": 720.0},
                "art_size": (1280.0, 720.0),
                "logo_pose": dict(COVER_DEFAULT_LOGO_POSE),
            }
        r["cover_spec"] = spec
        layers = sum(1 for k in ("bg", "overlay", "logo") if spec.get(k))
        print(f"  · {full}：封面 {layers} 层（背景 {_stem(spec['bg'])}）")


# ---------------------------------------------------------------- 数据整理


def group_of(r):
    for t in r.get("topics") or []:
        if t in GROUP_TOPICS:
            return t
    return None


def build_groups(repos):
    buckets = {key: [] for key, *_ in GROUPS}
    other = []
    for r in repos:
        key = group_of(r)
        if key:
            buckets[key].append(r)
        else:
            other.append(r)
    out = []
    for key, title, desc, kind in GROUPS:
        items = sorted(buckets[key], key=lambda r: r.get("pushed_at") or "", reverse=True)
        out.append({
            "key": key,
            "id": key[len("group-"):],
            "title": title,
            "desc": desc,
            "kind": kind,
            "items": items,
        })
    if other:
        other.sort(key=lambda r: r.get("pushed_at") or "", reverse=True)
        out.append({"key": OTHER[0], "id": OTHER[0], "title": OTHER[1], "desc": OTHER[2], "kind": "list", "items": other})
    return out


def slug(title):
    """GitHub 标题锚点规则：小写、去标点、空格转连字符。"""
    out = []
    for ch in title.strip().lower():
        if ch.isalnum() or ch in "-_" or ord(ch) > 127:
            out.append(ch)
        elif ch == " ":
            out.append("-")
    return "".join(out)


# ---------------------------------------------------------------- README.md


def cell(text, limit=96):
    text = " ".join(html.escape(text or "", quote=False).split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text.replace("|", "\\|") or "—"


def badge(label, msg, color):
    q = lambda s: urllib.parse.quote(str(s), safe="")
    return f"![{label}](https://img.shields.io/badge/{q(label)}-{q(msg)}-{color}?style=flat-square&labelColor=141413)"


def build_readme(groups):
    total = sum(len(g["items"]) for g in groups)
    n_pages = sum(1 for g in groups for r in g["items"] if r.get("pages_url"))
    lines = [
        '<div align="center">',
        "",
        f"# {OWNER} · 仓库导航",
        "",
        "游戏策划作品集、系统拆解、社区研究，和打开浏览器就能玩的小游戏。",
        "",
        f"{badge('公开仓库', total, 'd97757')} {badge('分类', len(groups), '6a9bcc')} {badge('在线阅读', n_pages, '788c5d')}",
        "",
        f"**[打开网页版导航]({SITE_URL})**",
        "",
        "</div>",
        "",
        "> 只收录公开仓库：新建的公开仓库自动收入，转为私有则自动撤出。分类由仓库的 `group-*` 标签决定；"
        "暂时没有分组标签的公开仓库先放在「未分类」，打上标签后自动归位。",
        "",
        "## 目录",
        "",
        "| 分类 | 数量 | 对应标签 |",
        "| :--- | ---: | :--- |",
    ]
    for g in groups:
        tag = f"`{g['key']}`" if g["key"].startswith("group-") else "—"
        lines.append(f"| [{g['title']}](#{slug(g['title'])}) | {len(g['items'])} | {tag} |")
    lines.append(f"| **合计** | **{total}** | |")

    for g in groups:
        lines += ["", f"## {g['title']}", "", f"> {g['desc']}", ""]
        if not g["items"]:
            lines.append("_暂无公开仓库_")
            continue
        if g["kind"] == "games":
            lines += ["| 游戏 | 玩法 | 试玩 | 源码 |", "| :--- | :--- | :--- | :--- |"]
            for r in g["items"]:
                meta = GAMES.get(r["full_name"], {})
                name = meta.get("name") or r["name"]
                info = meta.get("desc") or r.get("description")
                play = f"[在线游玩]({r['pages_url']})" if r.get("pages_url") else "—"
                code = "—" if meta.get("play_only") else f"[{r['name']}]({r['html_url']})"
                lines.append(f"| **{cell(name)}** | {cell(info)} | {play} | {code} |")
            continue
        lines += ["| 仓库 | 说明 | 在线阅读 | 语言 | 更新 |", "| :--- | :--- | :--- | :--- | :--- |"]
        for r in g["items"]:
            fork = " ⑂" if r.get("fork") else ""
            extra = ", ".join(f"`{t}`" for t in r.get("topics") or [] if not t.startswith("group-"))
            desc_text = cell(r.get("description"))
            if extra:
                desc_text += f"<br><sub>{extra}</sub>"
            lang = r.get("language") or "—"
            read = f"[阅读]({r['pages_url']})" if r.get("pages_url") else "—"
            date = (r.get("pushed_at") or "")[:10]
            lines.append(
                f"| [{r['name']}]({r['html_url']}){fork} | {desc_text} | {read} | {lang} | {date} |"
            )

    lines += [
        "",
        "---",
        "",
        '<div align="center"><sub>本页由 <a href="./sync_index.py">sync_index.py</a> 自动生成，请勿手改。'
        "只收录公开仓库，转为私有会自动撤出。⑂ 表示 Fork 自上游仓库。</sub></div>",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- index.html（GitHub Pages）

EXT_ICON = (
    '<svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.7" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 11l6-6M6.2 5H11v4.8"/></svg>'
)
SEARCH_ICON = (
    '<svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7" '
    'stroke-linecap="round" aria-hidden="true"><circle cx="9" cy="9" r="5.5"/><path d="M13.2 13.2L17 17"/></svg>'
)
# 站点图标：陶土色圆角方块里三行索引线，自绘的原始图形
FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" rx="16" fill="#d97757"/>'
    '<g fill="none" stroke="#faf9f5" stroke-width="5" stroke-linecap="round">'
    '<path d="M18 21h28M18 32h28M18 43h16"/></g></svg>'
)


SITE_CSS = r"""
:root {
  --bg: #faf9f5;
  --surface: #ffffff;
  --surface-warm: #f0eee6;
  --ink: #141413;
  --ink-2: #57554f;
  --ink-3: #6b6960;
  --line: #e8e6dc;
  --line-strong: #d8d5ca;
  --clay: #d97757;
  --clay-text: #a94e2c;
  --clay-btn: #d97757;
  --clay-btn-hover: #cd6a4a;
  --chip-bg: #f3f1ea;
  --shadow: 0 1px 2px rgba(20, 20, 19, .04), 0 18px 40px -20px rgba(20, 20, 19, .18);
  --font-display: "Lora", "Songti SC", "Noto Serif SC", "Source Han Serif SC", "STSong", Georgia, "SimSun", serif;
  --font-sans: "Poppins", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei UI", "Microsoft YaHei", "Noto Sans SC", system-ui, -apple-system, sans-serif;
  --container: 1120px;
  --pill: 999px;
  color-scheme: light dark;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #262624;
    --surface: #30302e;
    --surface-warm: #34332f;
    --ink: #f5f4ef;
    --ink-2: #c9c5bb;
    --ink-3: #a6a299;
    --line: #3d3c39;
    --line-strong: #4d4b46;
    --clay: #e08a6a;
    --clay-text: #e9a084;
    --clay-btn: #e08a6a;
    --clay-btn-hover: #ea9b7e;
    --chip-bg: #34332f;
    --shadow: 0 1px 2px rgba(0, 0, 0, .3), 0 18px 40px -20px rgba(0, 0, 0, .55);
  }
}
*, *::before, *::after { box-sizing: border-box; }
[hidden] { display: none !important; }
html { scroll-behavior: smooth; scroll-padding-top: 98px; -webkit-text-size-adjust: 100%; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font-family: var(--font-sans);
  font-size: 16px;
  line-height: 1.65;
  -webkit-font-smoothing: antialiased;
  -moz-osx-font-smoothing: grayscale;
}
::selection { background: #f3d3c4; color: #141413; }
@media (prefers-color-scheme: dark) { ::selection { background: #6b4333; color: #faf9f5; } }
a { color: inherit; }
:focus-visible { outline: 2px solid var(--clay); outline-offset: 3px; border-radius: 6px; }
img { max-width: 100%; }
.wrap { width: 100%; max-width: var(--container); margin: 0 auto; padding: 0 32px; }
.skip { position: absolute; left: -9999px; top: 0; }
.skip:focus { left: 16px; top: 12px; z-index: 100; padding: 8px 14px; border-radius: 8px; background: var(--ink); color: var(--bg); font-size: 14px; text-decoration: none; }

/* 顶栏 */
.topbar { position: sticky; top: 0; z-index: 50; background: var(--bg); }
@supports (backdrop-filter: blur(1px)) {
  .topbar {
    background: color-mix(in srgb, var(--bg) 86%, transparent);
    -webkit-backdrop-filter: blur(16px) saturate(1.3);
    backdrop-filter: blur(16px) saturate(1.3);
  }
}
.topbar::after { content: ""; position: absolute; left: 0; right: 0; bottom: 0; height: 1px; background: var(--line); opacity: 0; transition: opacity .2s ease; }
.topbar.is-stuck::after { opacity: 1; }
.topbar-inner { display: flex; align-items: center; gap: 24px; height: 68px; }
.brand { display: inline-flex; align-items: center; gap: 10px; flex: none; color: var(--ink); font-size: 15.5px; font-weight: 500; letter-spacing: .01em; text-decoration: none; white-space: nowrap; }
.brand-sub { color: var(--ink-3); font-weight: 400; }
.search { position: relative; flex: 0 1 300px; min-width: 0; margin-left: auto; }
.search > svg { position: absolute; left: 14px; top: 50%; transform: translateY(-50%); color: var(--ink-3); pointer-events: none; }
.search input { width: 100%; height: 40px; padding: 0 38px; border: 1px solid var(--line-strong); border-radius: var(--pill); background: var(--surface); color: var(--ink); font: 400 14px/1 var(--font-sans); outline: none; transition: border-color .15s ease, box-shadow .15s ease; }
.search input::placeholder { color: var(--ink-3); opacity: 1; }
.search input:focus { border-color: var(--clay); box-shadow: 0 0 0 3px color-mix(in srgb, var(--clay) 22%, transparent); }
.search kbd { position: absolute; right: 13px; top: 50%; transform: translateY(-50%); padding: 3px 7px; border: 1px solid var(--line-strong); border-radius: 6px; background: var(--chip-bg); color: var(--ink-3); font: 500 11px/1.2 var(--font-sans); pointer-events: none; }

/* 首屏 */
.hero { padding-top: 92px; padding-bottom: 68px; }
.hero h1 { margin: 0; color: var(--ink); font-family: var(--font-display); font-size: clamp(3.1rem, 7vw, 5.25rem); font-weight: 500; line-height: 1.04; letter-spacing: -.02em; }
.title-period { color: var(--clay); }
.lede { margin: 28px 0 0; max-width: 33em; color: var(--ink-2); font-size: 1.0625rem; line-height: 1.9; text-wrap: pretty; }
.stats { display: flex; flex-wrap: wrap; gap: 20px 48px; max-width: 600px; margin: 44px 0 0; padding-top: 28px; border-top: 1px solid var(--line); }
.stat { display: flex; flex-direction: column; gap: 7px; }
.stat-num { color: var(--ink); font-family: var(--font-display); font-size: 2rem; font-weight: 500; line-height: 1; letter-spacing: -.01em; }
.stat-label { color: var(--ink-3); font-size: 13px; letter-spacing: .02em; }

/* 两栏：目录 + 分类 */
.layout { display: grid; grid-template-columns: 204px minmax(0, 1fr); gap: 72px; align-items: start; padding-bottom: 104px; }
.toc { position: sticky; top: 98px; }
.toc-label { margin: 0 0 14px; color: var(--ink-3); font-size: 12.5px; letter-spacing: .04em; }
.toc ol { display: grid; gap: 2px; margin: 0; padding: 0; border-left: 1px solid var(--line); list-style: none; }
.toc a { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; margin-left: -1px; padding: 9px 8px 9px 18px; border-left: 2px solid transparent; color: var(--ink-2); font-size: 14px; line-height: 1.45; text-decoration: none; transition: color .15s ease, border-color .15s ease; }
.toc a:hover { color: var(--ink); }
.toc a.is-active { color: var(--ink); border-left-color: var(--clay); font-weight: 500; }
.toc .n { color: var(--ink-3); font-size: 12px; font-weight: 400; font-variant-numeric: tabular-nums; }

/* 分类 */
.group { scroll-margin-top: 98px; }
.group + .group { margin-top: 88px; }
.group-head { margin-bottom: 24px; }
.group-head h2 { display: flex; align-items: center; gap: 14px; margin: 0; font-family: var(--font-display); font-size: clamp(1.75rem, 2.8vw, 2.3rem); font-weight: 500; line-height: 1.2; letter-spacing: -.01em; }
.group-count { display: inline-flex; align-items: center; justify-content: center; min-width: 28px; height: 24px; padding: 0 9px; border: 1px solid var(--line); border-radius: var(--pill); background: var(--chip-bg); color: var(--ink-2); font-family: var(--font-sans); font-size: 12.5px; font-weight: 500; font-variant-numeric: tabular-nums; }
.group-desc { margin: 10px 0 0; color: var(--ink-2); font-size: 15px; line-height: 1.75; }
.group-empty { margin: 0; padding: 28px 0; border-top: 1px solid var(--line-strong); color: var(--ink-3); font-size: 14.5px; }

/* 小游戏卡片 */
.games { display: grid; gap: 28px; }
.games + .repos { margin-top: 28px; }
.game-card { display: grid; grid-template-columns: minmax(0, 1.03fr) minmax(0, .97fr); overflow: hidden; border: 1px solid var(--line); border-radius: 28px; background: var(--surface); box-shadow: var(--shadow); }
.game-card.no-cover { grid-template-columns: minmax(0, 1fr); }
.game-card.no-cover .game-cover { display: none; }
.game-body { display: flex; flex-direction: column; align-items: flex-start; min-width: 0; padding: 28px 32px 26px 36px; }
.game-title { margin: 0; color: var(--ink); font-family: var(--font-display); font-size: clamp(1.65rem, 2.5vw, 2.05rem); font-weight: 500; line-height: 1.2; letter-spacing: -.012em; }
.game-desc { max-width: 22em; margin: 10px 0 0; color: var(--ink-2); font-size: 15px; line-height: 1.75; }
.game-note { margin: 8px 0 0; color: var(--ink-3); font-size: 12.5px; line-height: 1.65; }
.game-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-top: auto; padding-top: 22px; }
.game-cover { order: -1; display: flex; align-items: center; justify-content: center; min-width: 0; padding: 18px; background: var(--surface-warm); }
.cover-art { display: block; width: 100%; height: auto; border-radius: 14px; box-shadow: 0 1px 2px rgba(20, 20, 19, .08), 0 14px 30px -16px rgba(20, 20, 19, .45); }

/* 仓库列表 */
.repos { margin: 0; padding: 0; border-top: 1px solid var(--line-strong); list-style: none; }
.repo { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 14px 32px; align-items: start; padding: 28px 0; }
.repo + .repo { border-top: 1px solid var(--line); }
.repo-name { margin: 0; font-family: var(--font-display); font-size: 1.15rem; font-weight: 600; line-height: 1.4; letter-spacing: -.005em; }
.repo-name a { padding-bottom: 2px; color: var(--ink); text-decoration: none; background-image: linear-gradient(var(--clay), var(--clay)); background-repeat: no-repeat; background-position: 0 100%; background-size: 0% 1.5px; transition: background-size .22s ease, color .15s ease; }
.repo-name a:hover, .repo-name a:focus-visible { color: var(--clay-text); background-size: 100% 1.5px; }
.repo-desc { max-width: 62ch; margin: 8px 0 0; color: var(--ink-2); font-size: 15px; line-height: 1.8; text-wrap: pretty; }
.repo-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 10px 18px; margin-top: 14px; color: var(--ink-3); font-size: 12.5px; }
.meta-item { display: inline-flex; align-items: center; gap: 7px; white-space: nowrap; }
.lang-dot { width: 9px; height: 9px; border-radius: 50%; background: var(--ink-3); }
.topics { display: flex; flex-wrap: wrap; gap: 6px; margin: 0; padding: 0; list-style: none; }
.topics li { padding: 3px 9px; border: 1px solid var(--line); border-radius: var(--pill); background: var(--chip-bg); color: var(--ink-2); font-size: 11.5px; line-height: 1.35; letter-spacing: .01em; }
.repo-side { display: flex; flex-direction: column; align-items: flex-end; gap: 8px; padding-top: 2px; }

/* 按钮 */
.pill { display: inline-flex; align-items: center; justify-content: center; gap: 6px; height: 36px; padding: 0 15px; border: 1px solid transparent; border-radius: var(--pill); font-family: var(--font-sans); font-size: 13px; font-weight: 500; line-height: 1; text-decoration: none; white-space: nowrap; transition: background-color .15s ease, border-color .15s ease, color .15s ease; }
.pill svg { flex: none; transition: transform .18s ease; }
.pill:hover svg { transform: translate(1.5px, -1.5px); }
.pill-primary { background: var(--clay-btn); color: #141413; font-weight: 600; }
.pill-primary:hover { background: var(--clay-btn-hover); }
.pill-ghost { border-color: var(--line-strong); background: transparent; color: var(--ink); }
.pill-ghost:hover { border-color: var(--ink); background: var(--surface); }
.pill-lg { height: 44px; padding: 0 20px; gap: 8px; font-size: 14px; }

/* 空状态与页脚 */
.empty { padding: 20px 0 8px; }
.empty-title { margin: 0 0 8px; font-family: var(--font-display); font-size: 1.5rem; font-weight: 500; }
.empty-hint { margin: 0; color: var(--ink-3); font-size: 14px; line-height: 1.8; }
.empty code, .footer code { padding: 1px 6px; border: 1px solid var(--line); border-radius: 6px; background: var(--chip-bg); font-family: ui-monospace, "SF Mono", "Cascadia Mono", Menlo, Consolas, monospace; font-size: .88em; }
.link-btn { padding: 0; border: 0; background: none; color: var(--clay-text); font: inherit; text-decoration: underline; text-underline-offset: 3px; cursor: pointer; }
.footer { padding: 36px 0 56px; border-top: 1px solid var(--line); color: var(--ink-3); font-size: 13px; line-height: 1.8; }
.footer-inner { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: 16px 40px; }
.footer p { max-width: 48em; margin: 0; }
.footer-meta { display: flex; flex-wrap: wrap; gap: 8px 22px; white-space: nowrap; }
.footer a { color: var(--ink-2); text-underline-offset: 3px; text-decoration-color: var(--line-strong); }
.footer a:hover { color: var(--clay-text); text-decoration-color: currentColor; }

/* 响应式 */
@media (max-width: 960px) {
  .layout { grid-template-columns: minmax(0, 1fr); gap: 40px; padding-bottom: 80px; }
  .toc { position: static; }
  .toc-label { display: none; }
  .toc ol { display: flex; gap: 8px; overflow-x: auto; padding: 2px 2px 6px; border-left: 0; scrollbar-width: none; }
  .toc ol::-webkit-scrollbar { display: none; }
  .toc li { flex: none; }
  .toc a { gap: 8px; margin: 0; padding: 8px 14px; border: 1px solid var(--line-strong); border-radius: var(--pill); background: transparent; white-space: nowrap; }
  .toc a.is-active { border-color: var(--clay); background: var(--surface); }
}
@media (max-width: 800px) {
  .hero { padding-top: 56px; padding-bottom: 48px; }
  .game-card { grid-template-columns: minmax(0, 1fr); }
  .game-cover { padding: 0; }
  .cover-art { border-radius: 0; box-shadow: none; }
  .game-body { padding: 24px 26px 26px; }
}
@media (max-width: 640px) {
  .wrap { padding: 0 20px; }
  .topbar-inner { gap: 14px; height: 62px; }
  .brand-sub { display: none; }
  .search { flex: 1 1 auto; }
  .search kbd { display: none; }
  .search input { padding-right: 14px; }
  .hero { padding-top: 40px; padding-bottom: 40px; }
  .lede { margin-top: 20px; font-size: 1rem; line-height: 1.85; }
  .stats { gap: 18px 32px; margin-top: 32px; padding-top: 24px; }
  .stat-num { font-size: 1.7rem; }
  .group + .group { margin-top: 64px; }
  .repo { grid-template-columns: minmax(0, 1fr); gap: 16px; padding: 24px 0; }
  .repo-side { flex-direction: row; flex-wrap: wrap; align-items: center; justify-content: flex-start; padding-top: 0; }
}
@media (prefers-reduced-motion: reduce) {
  html { scroll-behavior: auto; }
  *, *::before, *::after { animation-duration: .001ms !important; animation-iteration-count: 1 !important; transition-duration: .001ms !important; }
}
"""

SITE_JS = r"""
(function () {
  'use strict';
  var input = document.getElementById('q');
  var items = Array.prototype.slice.call(document.querySelectorAll('[data-search]'));
  var sections = Array.prototype.slice.call(document.querySelectorAll('.group'));
  var tocLinks = Array.prototype.slice.call(document.querySelectorAll('.toc a'));
  var empty = document.getElementById('empty');
  var clearBtn = document.getElementById('clear');
  var kbd = document.querySelector('.search kbd');

  function apply() {
    var raw = input.value.trim().toLowerCase();
    var terms = raw.split(/\s+/).filter(function (t) { return t.length > 0; });
    var hits = 0;
    items.forEach(function (el) {
      var hay = el.getAttribute('data-search') || '';
      var ok = terms.every(function (t) { return hay.indexOf(t) !== -1; });
      el.hidden = !ok;
      if (ok) hits += 1;
    });
    sections.forEach(function (sec) {
      var visible = !!sec.querySelector('[data-search]:not([hidden])');
      sec.hidden = !visible;
      tocLinks.forEach(function (a) {
        if (a.getAttribute('href') === '#' + sec.id) {
          var li = a.parentNode;
          if (li && li.tagName === 'LI') li.hidden = !visible;
        }
      });
    });
    empty.hidden = hits > 0;
    if (kbd) kbd.hidden = raw.length > 0 || document.activeElement === input;
  }

  input.addEventListener('input', apply);
  input.addEventListener('focus', apply);
  input.addEventListener('blur', apply);
  clearBtn.addEventListener('click', function () { input.value = ''; apply(); input.focus(); });
  document.addEventListener('keydown', function (e) {
    var el = document.activeElement;
    var typing = /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) || el.isContentEditable;
    if (e.key === '/' && !typing) { e.preventDefault(); input.focus(); input.select(); }
    else if (e.key === 'Escape' && el === input) { input.value = ''; apply(); input.blur(); }
  });

  var bar = document.querySelector('.topbar');
  var onScroll = function () { bar.classList.toggle('is-stuck', window.scrollY > 6); };
  window.addEventListener('scroll', onScroll, { passive: true });
  onScroll();

  if ('IntersectionObserver' in window) {
    var onScreen = {};
    var setActive = function (id) {
      tocLinks.forEach(function (a) {
        var on = a.getAttribute('href') === '#' + id;
        a.classList.toggle('is-active', on);
        if (on) a.setAttribute('aria-current', 'true'); else a.removeAttribute('aria-current');
      });
    };
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) { onScreen[entry.target.id] = entry.isIntersecting; });
      for (var i = 0; i < sections.length; i++) {
        var s = sections[i];
        if (!s.hidden && onScreen[s.id]) { setActive(s.id); break; }
      }
    }, { rootMargin: '-90px 0px -62% 0px', threshold: 0 });
    sections.forEach(function (s) { io.observe(s); });
  }

  // 实时封面：每次打开页面都去游戏的线上页面与源码里读一次，
  // 拿到最新的素材地址（带内容哈希）与版式后就地更新卡片里的 SVG。
  // 任何一步失败都保留同步时渲染好的封面，不影响页面。
  (function hydrateLiveCovers() {
    var cards = Array.prototype.slice.call(document.querySelectorAll('[data-live-cover]'));
    if (!cards.length || !window.fetch || !window.Promise) return;
    var stamp = Date.now();
    function grab(url) {
      return fetch(url, { cache: 'no-store' }).then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.text();
      });
    }
    function soft(url) { return grab(url).catch(function () { return ''; }); }
    function basename(p) { return p.split('?')[0].split('/').pop(); }
    function stem(p) { var n = basename(p), i = n.lastIndexOf('.'); return i > 0 ? n.slice(0, i) : n; }
    function leadingNum(expr, fallback) {
      var m = /^\s*([+-]?(?:\d+\.?\d*|\.\d+))/.exec(expr || '');
      return m ? parseFloat(m[1]) : fallback;
    }
    function setAttr(el, name, value) {
      if (el && el.getAttribute(name) !== String(value)) el.setAttribute(name, value);
    }

    cards.forEach(function (card) {
      var repo = card.getAttribute('data-live-cover');
      var pages = card.getAttribute('data-pages');
      var branch = card.getAttribute('data-branch') || 'main';
      var svg = card.querySelector('.cover-art');
      if (!repo || !pages || !svg) return;
      if (card.hasAttribute('data-play-only')) {
        grab(pages + 'index.html?t=' + stamp).then(function (page) {
          var layers = {'paris-g': '.cover-bg', 'logo-g': '.cover-logo', 'dad-reference': '.cover-overlay'};
          var re = /"(assets\/([\w-]+)\.webp\?v=[a-f0-9]+)"/g, m;
          while ((m = re.exec(page))) {
            if (layers[m[2]]) setAttr(svg.querySelector(layers[m[2]]), 'href', new URL(m[1], pages).href);
          }
          m = /new Path2D\("(M 448 400 [^"]+)"\)/.exec(page);
          if (m) setAttr(svg.querySelector('.cover-clip-d'), 'd', m[1]);
        }).catch(function () {});
        return;
      }
      var raw = 'https://raw.githubusercontent.com/' + repo + '/' + branch + '/src';
      Promise.all([
        grab(pages + 'index.html?t=' + stamp),
        soft(raw + '/manifest.json?t=' + stamp),
        soft(raw + '/art/sprites.js?t=' + stamp),
        soft(raw + '/ui/home.js?t=' + stamp)
      ]).then(function (res) {
        var page = res[0] || '', manifestTxt = res[1] || '', sprites = res[2] || '', home = res[3] || '';
        var um = /(?:const|let|var)\s+urls\s*=\s*(\[[^\]]*\])/.exec(page);
        if (!um) return;
        var urls;
        try { urls = JSON.parse(um[1]); } catch (e) { return; }
        if (!Array.isArray(urls)) return;
        var byStem = {};
        urls.forEach(function (u) {
          if (typeof u !== 'string') return;
          try { byStem[stem(u)] = new URL(u, pages).href; } catch (e) {}
        });
        var art = [];
        try { art = (JSON.parse(manifestTxt) || {}).art || []; } catch (e) { art = []; }
        if (!Array.isArray(art)) art = [];
        function artAt(idx) {
          var i = parseInt(idx, 10);
          return (i >= 0 && i < art.length && typeof art[i] === 'string' && art[i].indexOf('cover/') === 0) ? art[i] : null;
        }
        var coverParts = art.filter(function (p) { return typeof p === 'string' && p.indexOf('cover/') === 0; });
        var bgPath = coverParts.filter(function (p) { return !/logo|reference|dad/.test(p); })[0] || null;
        var logoPath = coverParts.filter(function (p) { return p.indexOf('logo') >= 0; })[0] || null;
        var overlayPath = coverParts.filter(function (p) { return /reference|dad/.test(p); })[0] || null;

        var clip = null, aw = 0, ah = 0, bgBox = null, pose = null, mm;
        var ca = /function\s+coverArt\s*\([^)]*\)\s*\{([\s\S]*?)\}/.exec(sprites);
        if (ca) {
          var body = ca[1];
          mm = /drawImage\(\s*art\[(\d+)\]\s*,\s*x\s*,\s*y\s*,\s*w\s*,\s*h\s*\)/.exec(body);
          if (mm && artAt(mm[1])) bgPath = artAt(mm[1]);
          mm = /clip\(\s*\w+\s*\)\s*;\s*c\.drawImage\(\s*art\[(\d+)\]/.exec(body);
          if (mm && artAt(mm[1])) overlayPath = artAt(mm[1]);
          mm = /scale\(\s*w\s*\/\s*([\d.]+)\s*,\s*h\s*\/\s*([\d.]+)\s*\)/.exec(body);
          if (mm) { aw = parseFloat(mm[1]); ah = parseFloat(mm[2]); }
          mm = /clip\(\s*([A-Za-z_$][\w$]*)\s*\)/.exec(body);
          if (mm) {
            var pname = mm[1].replace(/\$/g, '\\$');
            var pm = new RegExp(pname + '\\s*=\\s*new\\s+Path2D\\(\\s*([\'"])([\\s\\S]*?)\\1\\s*\\)').exec(sprites);
            if (pm) clip = pm[2];
          }
        }
        if (home) {
          mm = /coverArt\(\s*(-?[\d.]+)\s*(?:\+[^,]*)?,\s*(-?[\d.]+)\s*(?:\+[^,]*)?,\s*([\d.]+)\s*,\s*([\d.]+)\s*\)/.exec(home);
          if (mm) bgBox = { x: parseFloat(mm[1]), y: parseFloat(mm[2]), w: parseFloat(mm[3]), h: parseFloat(mm[4]) };
          mm = /at\(\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*,\s*([^,]+?)\s*,\s*\(\)\s*=>\s*c\.drawImage\(\s*art\[(\d+)\]\s*,\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*\)\s*\)/.exec(home);
          if (mm) {
            if (artAt(mm[4])) logoPath = artAt(mm[4]);
            pose = {
              x: parseFloat(mm[1]), y: parseFloat(mm[2]), rot: leadingNum(mm[3], -0.063),
              dx: parseFloat(mm[5]), dy: parseFloat(mm[6]), w: parseFloat(mm[7]), h: parseFloat(mm[8])
            };
          }
        }

        var bgEl = svg.querySelector('.cover-bg');
        var bgUrl = bgPath ? byStem[stem(bgPath)] : null;
        if (bgEl && bgUrl) setAttr(bgEl, 'href', bgUrl);
        if (bgEl && bgBox) {
          setAttr(bgEl, 'x', bgBox.x); setAttr(bgEl, 'y', bgBox.y);
          setAttr(bgEl, 'width', bgBox.w); setAttr(bgEl, 'height', bgBox.h);
        }

        var ovEl = svg.querySelector('.cover-overlay');
        var ovUrl = overlayPath ? byStem[stem(overlayPath)] : null;
        if (ovEl && ovUrl) setAttr(ovEl, 'href', ovUrl);
        if (clip) setAttr(svg.querySelector('.cover-clip-d'), 'd', clip);
        if (ovEl && aw && ah && bgBox) {
          setAttr(
            svg.querySelector('.cover-overlay-wrap'), 'transform',
            'translate(' + bgBox.x + ' ' + bgBox.y + ') scale(' + (bgBox.w / aw).toFixed(6) + ' ' + (bgBox.h / ah).toFixed(6) + ')'
          );
        }

        var logoEl = svg.querySelector('.cover-logo');
        var logoUrl = logoPath ? byStem[stem(logoPath)] : null;
        if (logoEl && logoUrl) setAttr(logoEl, 'href', logoUrl);
        if (logoEl && pose) {
          setAttr(svg.querySelector('.cover-logo-wrap'), 'transform', 'translate(' + pose.x + ' ' + pose.y + ') rotate(' + (pose.rot * 180 / Math.PI).toFixed(4) + ')');
          setAttr(logoEl, 'x', pose.dx); setAttr(logoEl, 'y', pose.dy);
          setAttr(logoEl, 'width', pose.w); setAttr(logoEl, 'height', pose.h);
        }
      }).catch(function () {});
    });
  })();
})();
"""


def esc(s):
    return html.escape(str(s), quote=True)


def search_blob(*parts):
    return " ".join(p for p in parts if p).lower()


def render_repo_item(r, group):
    topics = "".join(f"<li>{esc(t)}</li>" for t in r.get("topics") or [] if not t.startswith("group-"))
    lang = r.get("language") or ""
    meta = []
    if lang:
        color = LANG_COLORS.get(lang, "#b0aea5")
        meta.append(f'<span class="meta-item"><i class="lang-dot" style="background:{color}"></i>{esc(lang)}</span>')
    date = (r.get("pushed_at") or "")[:10]
    if date:
        meta.append(f'<span class="meta-item">更新于 <time datetime="{date}">{date}</time></span>')
    if r.get("fork"):
        meta.append('<span class="meta-item">Fork 自上游</span>')
    if r.get("archived"):
        meta.append('<span class="meta-item">已归档</span>')
    chips = f'<ul class="topics" aria-label="标签">{topics}</ul>' if topics else ""

    side = []
    if r.get("pages_url"):
        side.append(f'<a class="pill pill-primary" href="{esc(r["pages_url"])}" target="_blank" rel="noopener">在线阅读 {EXT_ICON}</a>')
    side.append(f'<a class="pill pill-ghost" href="{esc(r["html_url"])}" target="_blank" rel="noopener">GitHub {EXT_ICON}</a>')

    blob = search_blob(r["full_name"], r.get("description"), " ".join(r.get("topics") or []), lang, group["title"], group["desc"])
    desc = r.get("description") or "暂无说明。"
    return (
        f'\n        <li class="repo" data-search="{esc(blob)}">'
        f'\n          <div class="repo-main">'
        f'\n            <h3 class="repo-name"><a href="{esc(r["html_url"])}" target="_blank" rel="noopener">{esc(r["name"])}</a></h3>'
        f'\n            <p class="repo-desc">{esc(desc)}</p>'
        f'\n            <div class="repo-meta">{"".join(meta)}{chips}</div>'
        f'\n          </div>'
        f'\n          <div class="repo-side">{"".join(side)}</div>'
        f'\n        </li>'
    )


def _fmt(v):
    return f"{v:g}" if isinstance(v, float) else str(v)


def cover_svg(spec, title):
    """把封面图层拼成一张内联 SVG（与游戏标题页的静态画面一致）。

    图层与 canvas 里的顺序相同：背景铺满 → 按裁切路径叠上原画覆盖层 → 旋转叠上标题 Logo。
    打开页面后，前端脚本还会重新取一次最新素材地址并就地替换这些属性。
    """
    clip_id = "cover-clip-" + re.sub(r"[^a-z0-9]+", "-", spec["repo"].lower())
    box, pose = spec["bg_box"], spec["logo_pose"]
    aw, ah = spec["art_size"]
    has_overlay = bool(spec.get("overlay") and spec.get("clip"))
    defs = ""
    if has_overlay:
        defs = (
            f'<defs><clipPath id="{clip_id}"><path class="cover-clip-d" '
            f'd="{esc(spec["clip"])}"/></clipPath></defs>'
        )
    layers = [
        f'<image class="cover-bg" href="{esc(spec["bg"])}" x="{_fmt(box["x"])}" y="{_fmt(box["y"])}" '
        f'width="{_fmt(box["w"])}" height="{_fmt(box["h"])}" preserveAspectRatio="none"/>'
    ]
    if has_overlay and aw and ah:
        sx, sy = box["w"] / aw, box["h"] / ah
        layers.append(
            f'<g class="cover-overlay-wrap" transform="translate({_fmt(box["x"])} {_fmt(box["y"])}) '
            f'scale({sx:.6f} {sy:.6f})">'
            f'<image class="cover-overlay" href="{esc(spec["overlay"])}" width="{_fmt(aw)}" height="{_fmt(ah)}" '
            f'preserveAspectRatio="none" clip-path="url(#{clip_id})"/></g>'
        )
    if spec.get("logo"):
        rot = math.degrees(pose["rot"])
        layers.append(
            f'<g class="cover-logo-wrap" transform="translate({_fmt(pose["x"])} {_fmt(pose["y"])}) rotate({rot:.4f})">'
            f'<image class="cover-logo" href="{esc(spec["logo"])}" x="{_fmt(pose["dx"])}" y="{_fmt(pose["dy"])}" '
            f'width="{_fmt(pose["w"])}" height="{_fmt(pose["h"])}" preserveAspectRatio="none"/></g>'
        )
    return (
        f'<svg class="cover-art" viewBox="0 0 1280 720" width="1280" height="720" role="img" '
        f'aria-label="{esc(title)} 最新封面" xmlns="http://www.w3.org/2000/svg">'
        f'{defs}{"".join(layers)}</svg>'
    )


def render_game_card(r, group):
    meta = GAMES.get(r["full_name"], {})
    title = meta.get("name") or r["name"]
    desc = meta.get("desc") or r.get("description") or ""
    note = meta.get("note") or ""
    pages = r.get("pages_url")

    cover = ""
    live_attrs = ""
    spec = r.get("cover_spec")
    if spec and spec.get("bg"):
        live_attrs = (
            f' data-live-cover="{esc(spec["repo"])}"'
            f' data-pages="{esc(spec["pages"])}"'
            f' data-branch="{esc(spec["branch"])}"'
        )
        if meta.get("play_only"):
            live_attrs += " data-play-only"
        cover = f'<div class="game-cover">{cover_svg(spec, title)}</div>'

    actions = []
    if pages:
        actions.append(f'<a class="pill pill-primary pill-lg" href="{esc(pages)}" target="_blank" rel="noopener">在线游玩 {EXT_ICON}</a>')
    if not meta.get("play_only"):
        actions.append(f'<a class="pill pill-ghost pill-lg" href="{esc(r["html_url"])}" target="_blank" rel="noopener">查看源码 {EXT_ICON}</a>')

    blob = search_blob(title, desc, note, r["full_name"], " ".join(r.get("topics") or []), group["title"], group["desc"])
    note_html = f'<p class="game-note">{esc(note)}</p>' if note else ""
    no_cover = " no-cover" if not cover else ""
    return (
        f'\n        <article class="game-card{no_cover}" data-search="{esc(blob)}"{live_attrs}>'
        f'\n          <div class="game-body">'
        f'\n            <h3 class="game-title">{esc(title)}</h3>'
        f'\n            <p class="game-desc">{esc(desc)}</p>'
        f'{note_html}'
        f'\n            <div class="game-actions">{"".join(actions)}</div>'
        f'\n          </div>'
        f'{cover}'
        f'\n        </article>'
    )


def render_section(g):
    items = g["items"]
    body = ""
    if items and g["kind"] == "games":
        games = [r for r in items if r["full_name"] in GAMES]
        rest = [r for r in items if r["full_name"] not in GAMES]
        if games:
            body += '<div class="games">' + "".join(render_game_card(r, g) for r in games) + "\n</div>"
        if rest:
            body += '\n        <ul class="repos">' + "".join(render_repo_item(r, g) for r in rest) + "\n        </ul>"
    elif items:
        body = '<ul class="repos">' + "".join(render_repo_item(r, g) for r in items) + "\n        </ul>"
    else:
        body = '<p class="group-empty">这个分类暂时还没有公开仓库。</p>'
    return (
        f'\n      <section class="group" id="{esc(g["id"])}" aria-labelledby="t-{esc(g["id"])}">'
        f'\n        <header class="group-head">'
        f'\n          <h2 id="t-{esc(g["id"])}">{esc(g["title"])}<span class="group-count" aria-label="{len(items)} 个仓库">{len(items)}</span></h2>'
        f'\n          <p class="group-desc">{esc(g["desc"])}</p>'
        f'\n        </header>'
        f'\n        {body}'
        f'\n      </section>'
    )


def build_site(groups, today):
    visible = [g for g in groups if g["items"]]
    total = sum(len(g["items"]) for g in visible)
    n_pages = sum(1 for g in visible for r in g["items"] if r.get("pages_url"))

    favicon = "data:image/svg+xml," + urllib.parse.quote(FAVICON_SVG, safe="")
    toc = "".join(
        f'<li><a href="#{esc(g["id"])}"><span>{esc(g["title"])}</span><span class="n">{len(g["items"])}</span></a></li>'
        for g in visible
    )
    sections = "".join(render_section(g) for g in visible)

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<meta name="theme-color" content="#faf9f5" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#262624" media="(prefers-color-scheme: dark)">
<title>仓库导航 · {OWNER}</title>
<meta name="description" content="{OWNER} 的公开仓库导航：游戏策划作品集、系统拆解、社区研究，和打开浏览器就能玩的小游戏。">
<link rel="icon" href="{favicon}">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Lora:wght@400..700&family=Poppins:wght@400;500;600&display=swap" rel="stylesheet">
<style>{SITE_CSS}</style>
</head>
<body>
<a class="skip" href="#main">跳到内容</a>
<header class="topbar">
  <div class="wrap topbar-inner">
    <a class="brand" href="#top" aria-label="{OWNER} 仓库导航"><span>{OWNER}</span><span class="brand-sub">/ 仓库导航</span></a>
    <div class="search" role="search">
      {SEARCH_ICON}
      <label class="skip" for="q">搜索仓库</label>
      <input id="q" type="search" placeholder="搜索仓库、说明或标签" autocomplete="off" spellcheck="false">
      <kbd aria-hidden="true">/</kbd>
    </div>
  </div>
</header>
<main id="main">
  <section class="hero wrap" id="top">
    <div class="hero-copy">
      <h1>仓库导航<span class="title-period" aria-hidden="true">。</span></h1>
      <p class="lede">这里收着 {OWNER} 的公开仓库：游戏策划作品集、战斗与系统拆解、玩家社区与政策研究，还有打开浏览器就能玩的小游戏。按类别摆好，也可以直接搜。</p>
      <div class="stats" role="list" aria-label="概览">
        <div class="stat" role="listitem"><span class="stat-num">{total}</span><span class="stat-label">个公开仓库</span></div>
        <div class="stat" role="listitem"><span class="stat-num">{len(visible)}</span><span class="stat-label">个分类</span></div>
        <div class="stat" role="listitem"><span class="stat-num">{n_pages}</span><span class="stat-label">个可在线阅读</span></div>
      </div>
    </div>
  </section>
  <div class="wrap">
    <div class="layout">
      <nav class="toc" aria-label="分类导航">
        <p class="toc-label">分类</p>
        <ol>{toc}</ol>
      </nav>
      <div class="sections">{sections}
        <div class="empty" id="empty" hidden>
          <p class="empty-title">没有找到匹配的仓库</p>
          <p class="empty-hint">换个关键词试试，比如仓库名、分类名，或者 <code>genshin</code>、<code>policy</code>。<button type="button" class="link-btn" id="clear">清除搜索</button></p>
        </div>
      </div>
    </div>
  </div>
</main>
<footer class="footer">
  <div class="wrap footer-inner">
    <p>本页由 <code>sync_index.py</code> 根据 GitHub 上的公开仓库自动生成，只收录公开仓库：新建的自动收入，转为私有自动撤出。</p>
    <div class="footer-meta">
      <span>最近同步 {esc(today)}</span>
      <a href="https://github.com/{OWNER}/{SELF_REPO}" target="_blank" rel="noopener">在 GitHub 查看</a>
    </div>
  </div>
</footer>
<script>{SITE_JS}</script>
</body>
</html>
"""


# ---------------------------------------------------------------- 入口


def main():
    tok = token()
    repos = list_public_repos(tok)
    attach_pages(repos, tok)
    attach_live_covers(repos)
    groups = build_groups(repos)
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")

    here = os.path.dirname(os.path.abspath(__file__))
    outputs = {
        "README.md": build_readme(groups),
        "index.html": build_site(groups, today),
    }
    for name, text in outputs.items():
        with open(os.path.join(here, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    total = sum(len(g["items"]) for g in groups)
    n_pages = sum(1 for g in groups for r in g["items"] if r.get("pages_url"))
    print(f"写入 README.md 与 index.html（{total} 个公开仓库，其中 {n_pages} 个有在线页面）")


if __name__ == "__main__":
    main()

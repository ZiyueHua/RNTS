"""报告生成 —— 生成 Markdown 格式的产物报告（近一月更新 / 近一年作者精选）。

把原本写在 routes.py 报告路由里的生成逻辑抽成本模块，
供「Web 下载 API」与「调度器每日自动落盘」两处复用，避免重复代码。
"""

from datetime import datetime, timezone, timedelta
from sqlalchemy import desc
import html
import re
import shutil

from app import __version__
from app.models import Paper
from app.config import load_config
from app.filters import classify_papers


def _fmt_paper_compact(p, source_names, index=None):
    """精简版论文格式化，用于报告。

    接受 dict（classify_papers 的结果），字段：title/link/authors/
    date_added/source/summary/matched_keywords。
    """
    date_str = p.get("date_added", "")[:10] if p.get("date_added") else ""
    source_disp = source_names.get(p.get("source"), p.get("source"))

    keywords = [f"`{kw}`" for kw in p.get("matched_keywords", [])]

    prefix = f"{index}. " if index else "### "
    lines = []
    lines.append(f"{prefix}**[{p.get('title')}]({p.get('link')})**")
    lines.append("")
    # 行尾两个空格是 Markdown 硬换行：html 渲染器已改为每行一个 <p>，
    # 但 md 报告要靠这两个空格，四项才会各占一行（否则会被合并成一段）。
    lines.append(f"**作者**: {p.get('authors') or '未知'}  ")
    lines.append(f"**日期**: {date_str}  ")
    lines.append(f"**来源**: {p.get('source')}  ")
    lines.append(f"**关键词**: " + (" ".join(keywords) if keywords else "无"))
    lines.append("")
    if p.get("summary"):
        lines.append("> " + p.get("summary").replace("\n", "\n> "))
        lines.append("")
    return "\n".join(lines)


def _load_classified_in_window(db, cutoff):
    """取时间窗内全部原始词条，并用【当前】配置实时判定命中。

    返回 list[dict]（classify_papers 结果），按 date_added 降序。
    命中判定在展示时完成，因此加/删关键词、加/删作者对历史数据 retroactive 生效。
    """
    config = load_config()
    rows = (
        db.query(Paper)
        .filter(Paper.date_added >= cutoff)
        .order_by(desc(Paper.date_added))
        .all()
    )
    items = [r.to_dict() for r in rows]
    return classify_papers(
        items,
        config.keywords,
        config.highlight_authors_1,
        config.highlight_authors_2,
        min_arxiv_authors=config.filters.min_arxiv_authors,
    )


def build_monthly_report(db) -> str:
    """近一月更新报告。

    取 date_added 在最近 30 天内的【全部原始词条】，用当前配置实时筛选命中项，
    按命中关键词分组（顺序同配置中的关键词顺序，组内按日期降序）。
    同一篇论文可命中多个关键词，会分别列在各关键词区块下；
    仅命中高亮作者、未命中任何关键词的论文单独归入「仅高亮作者匹配」区块。
    加/删关键词后次日报告即 retroactive 正确。
    """
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=30)).isoformat()

    classified = _load_classified_in_window(db, cutoff)
    papers = [c for c in classified if c["is_match"]]

    config = load_config()
    source_names = {s.name: s.display_name for s in config.rss_sources}

    date_from = cutoff[:10]
    date_to = now.strftime("%Y-%m-%d")

    # 按关键词归组（顺序同配置；无命中的关键词不列出）
    kw_groups = []
    for kw in config.keywords:
        kw_clean = kw.strip()
        if not kw_clean:
            continue
        hit = [p for p in papers if kw_clean in p.get("matched_keywords", [])]
        if hit:
            kw_groups.append((kw_clean, hit))

    # 仅高亮作者匹配（未命中任何关键词）
    author_only = [p for p in papers if not p.get("matched_keywords")]

    md = ["# 量子物理学术新闻 — 近一月更新\n"]
    md.append(f"> **生成时间**: {now.strftime('%Y-%m-%d %H:%M')}  ")
    md.append(f"> **时间范围**: {date_from} ~ {date_to}  ")
    md.append(f"> **命中论文数（当前配置）**: {len(papers)} 篇  ")
    md.append(f"> **原始词条数（同窗口）**: {len(classified)} 篇  ")
    md.append(f"> **命中关键词**: {len(kw_groups)} 个  ")
    md.append("\n---\n\n")

    if not papers:
        md.append("*该时间段内暂无命中论文*\n")
    else:
        # 按关键词分组列出，组内按日期降序
        for kw, hit in kw_groups:
            md.append(f"## {kw} ({len(hit)} 篇)\n")
            for i, p in enumerate(hit, 1):
                md.append(_fmt_paper_compact(p, source_names, index=i))
                md.append("")
            md.append("\n---\n")

        if author_only:
            md.append(f"## 👤 仅高亮作者匹配（未命中关键词） ({len(author_only)} 篇)\n")
            for i, p in enumerate(author_only, 1):
                md.append(_fmt_paper_compact(p, source_names, index=i))
                md.append("")
            md.append("\n---\n")

    # 汇总统计
    md.append("\n## 📊 汇总统计\n\n")
    md.append("| 关键词 | 论文数 |\n|--------|--------|")
    for kw, hit in kw_groups:
        md.append(f"| {kw} | {len(hit)} |")
    if author_only:
        md.append(f"| 👤 仅高亮作者匹配（未命中关键词） | {len(author_only)} |")
    md.append(f"| **合计（去重）** | **{len(papers)}** |")
    md.append("")
    md.append("*注：同一篇论文可命中多个关键词，会分别列在各关键词区块下；上表合计为去重后的命中论文数。*")
    md.append("")

    md.append("### 来源分布\n")
    md.append("| 来源 | 论文数 |\n|------|--------|")
    source_count = {}
    for p in papers:
        src = p.get("source")
        source_count[src] = source_count.get(src, 0) + 1
    for src, cnt in sorted(source_count.items(), key=lambda x: -x[1]):
        md.append(f"| {source_names.get(src, src)} | {cnt} |")
    md.append(f"| **合计** | **{len(papers)}** |")
    md.append("")

    md.append("\n---\n")
    md.append(f"\n*RNTS v{__version__} — Research News Tracking System for Quantum Physics*\n")

    return "\n".join(md)


def build_authors_report(db) -> str:
    """近一年作者精选报告。

    取 date_added 在最近 365 天内的【全部原始词条】，用当前配置实时筛选
    作者命中项（author_group != 0），按当前高亮作者分组。
    同一篇论文可出现在多位高亮作者的区块下。加/删作者后次日报告即 retroactive 正确。
    """
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=365)).isoformat()

    classified = _load_classified_in_window(db, cutoff)
    papers = [c for c in classified if c["author_group"] != 0]

    config = load_config()
    source_names = {s.name: s.display_name for s in config.rss_sources}

    date_from = cutoff[:10]
    date_to = now.strftime("%Y-%m-%d")

    md = ["# 量子物理学术新闻 — 近一年作者精选\n"]
    md.append(f"> **生成时间**: {now.strftime('%Y-%m-%d %H:%M')}  ")
    md.append(f"> **时间范围**: {date_from} ~ {date_to}  ")
    md.append(f"> **作者匹配论文数（当前配置）**: {len(papers)} 篇  ")
    md.append(f"> **国际高亮作者**: {len(config.highlight_authors_1)} 人  ")
    md.append(f"> **国内高亮作者**: {len(config.highlight_authors_2)} 人  ")
    md.append("\n---\n\n")

    if not papers:
        md.append("*该时间段内暂无作者匹配论文*\n")
    else:
        # 国际高亮作者区块
        md.append("## 🌐 国际高亮作者\n\n")
        intl_total = 0
        for author in config.highlight_authors_1:
            author_papers = [
                p for p in papers if author in p.get("matched_authors", [])
            ]
            if not author_papers:
                continue
            intl_total += len(author_papers)
            md.append(f"### {author} ({len(author_papers)} 篇)\n")
            for i, p in enumerate(author_papers, 1):
                md.append(_fmt_paper_compact(p, source_names, index=i))
                md.append("")
            md.append("---\n\n")

        if intl_total == 0:
            md.append("*暂无国际高亮作者命中*\n\n---\n\n")

        # 国内高亮作者区块
        md.append("## 🇨🇳 国内高亮作者\n\n")
        cn_total = 0
        for author in config.highlight_authors_2:
            author_papers = [
                p for p in papers if author in p.get("matched_authors", [])
            ]
            if not author_papers:
                continue
            cn_total += len(author_papers)
            md.append(f"### {author} ({len(author_papers)} 篇)\n")
            for i, p in enumerate(author_papers, 1):
                md.append(_fmt_paper_compact(p, source_names, index=i))
                md.append("")
            md.append("---\n\n")

        if cn_total == 0:
            md.append("*暂无国内高亮作者命中*\n\n---\n\n")

    # 汇总统计
    md.append("## 📊 汇总统计\n\n")
    md.append("| 分组 | 命中论文数 |\n|------|-----------|")
    md.append(f"| 🌐 国际高亮作者 | {intl_total if papers else 0} |")
    md.append(f"| 🇨🇳 国内高亮作者 | {cn_total if papers else 0} |")
    md.append(f"| **作者匹配论文总计** | **{len(papers)}** |")
    md.append("")

    md.append("\n---\n")
    md.append(f"\n*RNTS v{__version__} — Research News Tracking System for Quantum Physics*\n")

    return "\n".join(md)


# 固定文件名（覆盖式更新，作为稳定产物）
MONTHLY_FILENAME = "RNTS_近一月更新报告.md"
AUTHORS_FILENAME = "RNTS_近一年作者精选报告.md"
MONTHLY_HTML = "RNTS_近一月更新报告.html"
AUTHORS_HTML = "RNTS_近一年作者精选报告.html"


def generate_report_artifacts(db=None) -> dict:
    """生成两份 Markdown 报告并落盘到 data/reports/。

    返回各文件绝对路径。调用方负责传入或创建 Session。
    """
    import os

    own_session = False
    if db is None:
        from app.database import SessionLocal
        db = SessionLocal()
        own_session = True

    try:
        # 定位 data/reports 目录（项目根下的 data/reports）
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        out_dir = os.path.join(base_dir, "data", "reports")
        os.makedirs(out_dir, exist_ok=True)

        monthly = build_monthly_report(db)
        authors = build_authors_report(db)

        monthly_path = os.path.join(out_dir, MONTHLY_FILENAME)
        authors_path = os.path.join(out_dir, AUTHORS_FILENAME)
        monthly_html_path = os.path.join(out_dir, MONTHLY_HTML)
        authors_html_path = os.path.join(out_dir, AUTHORS_HTML)

        with open(monthly_path, "w", encoding="utf-8") as f:
            f.write(monthly)
        with open(authors_path, "w", encoding="utf-8") as f:
            f.write(authors)

        # 同步生成 HTML 版本（零依赖），便于手机端直接预览
        monthly_html = build_html_report(monthly, "量子物理学术新闻 — 近一月更新", source=MONTHLY_FILENAME)
        authors_html = build_html_report(authors, "量子物理学术新闻 — 近一年作者精选", source=AUTHORS_FILENAME)
        with open(monthly_html_path, "w", encoding="utf-8") as f:
            f.write(monthly_html)
        with open(authors_html_path, "w", encoding="utf-8") as f:
            f.write(authors_html)

        # 云盘同步（坚果云等）：把报告复制到同步目录，手机端用云盘 App 打开。
        # 放在 try/except 中，任何失败只记录、不影响报告生成与返回。
        sync_extra: dict = {}
        try:
            cfg = load_config()
            cs = cfg.cloud_sync
            if getattr(cs, "enabled", False):
                target = (getattr(cs, "dir", "") or "").strip()
                if not target:
                    # 用户启用了云同步但没填目录：跳过，不影响报告生成
                    sync_extra = {
                        "cloud_sync_error": (
                            "云同步已启用但未设置 cloud_sync.dir（同步目录），本次跳过同步"
                        )
                    }
                else:
                    target_dir = os.path.abspath(os.path.expanduser(target))
                    os.makedirs(target_dir, exist_ok=True)
                    fmts = getattr(cs, "formats", ["html"])
                    src_by_fmt = {
                        "html": [monthly_html_path, authors_html_path],
                        "md": [monthly_path, authors_path],
                    }
                    synced = []
                    for fmt in fmts:
                        for src in src_by_fmt.get(fmt, []):
                            if src and os.path.exists(src):
                                dst = os.path.join(target_dir, os.path.basename(src))
                                shutil.copy2(src, dst)
                                synced.append(os.path.basename(src))
                    sync_extra = {"cloud_sync_dir": target_dir, "cloud_sync_files": synced}
        except Exception as e:  # noqa: BLE001
            sync_extra = {"cloud_sync_error": str(e)}

        res = {
            "monthly": monthly_path,
            "authors": authors_path,
            "monthly_html": monthly_html_path,
            "authors_html": authors_html_path,
            "monthly_bytes": len(monthly.encode("utf-8")),
            "authors_bytes": len(authors.encode("utf-8")),
            "status": "success",
        }
        res.update(sync_extra)
        return res
    except Exception as e:
        return {"status": "error", "error": str(e)}
    finally:
        if own_session:
            db.close()


# ---------------------------------------------------------------------------
# Markdown -> HTML（零依赖，覆盖报告用到的固定语法子集）
# 仅用于生成可在手机端直接预览的 .html 产物；.md 仍保留供桌面端下载。
# ---------------------------------------------------------------------------
_CSS = """
:root{
  --bg:#f4f6fb; --panel:#fff; --ink:#16203a; --ink2:#42506c; --ink3:#7b88a3;
  --line:#e3e9f4; --line2:#dbe3f0; --accent:#3b5bdb; --accent-bg:#eaf2ff;
  --code:#f4f6fb; --code-ink:#a3276b;
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--ink);font-size:15px;line-height:1.85;
     font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans SC",
     -apple-system,"Segoe UI",Roboto,sans-serif;word-wrap:break-word}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
.layout{display:grid;grid-template-columns:288px minmax(0,1fr);max-width:1640px;
        margin:0 auto;align-items:start}

/* ── 侧边目录（桌面常开；窄屏折成可展开的 details）────────────── */
aside{position:sticky;top:0;align-self:start;max-height:100vh;overflow-y:auto;
      background:linear-gradient(180deg,#0f1a33,#18264c);color:#cbd6ee;padding:22px 14px 30px}
aside .brand{font-size:11px;letter-spacing:.14em;color:#8ba0cc;text-transform:uppercase}
aside .ttl{font-size:15px;line-height:1.5;color:#fff;font-weight:600;margin:6px 0 14px}
aside .ttl a{color:#fff}
aside details>summary{display:none}
aside nav a{display:block;padding:4px 9px;margin:1px 0;border-radius:7px;font-size:13px;
            color:#c2cee8;line-height:1.5}
aside nav a:hover{background:rgba(255,255,255,.09);color:#fff;text-decoration:none}
aside nav a.lv3{padding-left:22px;font-size:12.4px;color:#a7b6d6}
aside nav a.lv4{padding-left:34px;font-size:11.6px;color:#8fa2c6}
aside nav a.active{background:rgba(103,143,255,.26);color:#fff;font-weight:600}
aside .foot{margin-top:18px;padding-top:12px;border-top:1px solid rgba(255,255,255,.13);
            font-size:11.5px;line-height:1.75;color:#8397c0}

/* ── 正文卡片 ────────────────────────────────────────────── */
main{padding:0 30px 110px;min-width:0}
.topbar{position:sticky;top:0;z-index:20;display:flex;flex-wrap:wrap;gap:10px;
        align-items:center;justify-content:space-between;padding:9px 2px;margin-bottom:16px;
        background:var(--bg);border-bottom:1px solid var(--line);
        font-size:.84em;color:var(--ink3)}
.badge{background:var(--accent-bg);color:var(--accent);border-radius:20px;
       padding:1px 10px;font-size:.92em}
article{background:var(--panel);border:1px solid var(--line);border-radius:14px;
        padding:38px 44px 56px;box-shadow:0 8px 26px rgba(22,32,58,.06)}

h1{font-size:26px;line-height:1.45;margin:.1em 0 .6em;padding-bottom:.42em;
   border-bottom:3px solid var(--accent)}
h2{font-size:20px;line-height:1.5;margin:2.1em 0 .7em;padding-left:11px;
   border-left:5px solid var(--accent);scroll-margin-top:64px}
h3{font-size:16.5px;margin:1.7em 0 .55em;color:#1d2b52;scroll-margin-top:64px}
h4{font-size:15px;margin:1.35em 0 .45em;color:var(--ink2);scroll-margin-top:64px}
p{margin:.75em 0}
strong{color:#0f1a35;font-weight:600}
hr{border:none;border-top:1px dashed #cfd9ea;margin:2.4em 0}

code{background:var(--code);color:var(--code-ink);padding:.12em .38em;border-radius:4px;
     font-size:.88em;font-family:"Cascadia Mono",Consolas,"SF Mono",Menlo,monospace}

blockquote{margin:1.1em 0;padding:.72em 1.15em;background:var(--accent-bg);
           border-left:5px solid var(--accent);border-radius:0 9px 9px 0;color:#2b3a5e}

/* ── 表格：外层可横向滚动（构建期包裹），单元格正常换行 ───────── */
.table-wrap{overflow-x:auto;margin:1.1em 0;border:1px solid var(--line);border-radius:9px}
table{border-collapse:collapse;width:100%;min-width:640px;font-size:.9em}
th,td{border-bottom:1px solid var(--line);border-right:1px solid var(--line);
      padding:7px 11px;text-align:left;vertical-align:top;line-height:1.7}
th{background:#f2f6ff;font-weight:600;color:#1d2b52;white-space:nowrap}
tr:last-child td{border-bottom:none}
th:last-child,td:last-child{border-right:none}
tbody tr:nth-child(even) td{background:#fafcff}
tbody tr:hover td{background:#f1f6ff}

/* ── 回到顶部 ────────────────────────────────────────────── */
#toTop{position:fixed;right:20px;bottom:22px;width:42px;height:42px;border-radius:50%;
       background:var(--accent);color:#fff;display:none;align-items:center;justify-content:center;
       box-shadow:0 6px 18px rgba(59,91,219,.4);font-size:17px;cursor:pointer;
       user-select:none;z-index:30}
#toTop.on{display:flex}

/* ── 窄屏（手机 / 平板）：单列 + 目录折起 ─────────────────── */
@media (max-width:1080px){
  .layout{grid-template-columns:1fr}
  aside{position:static;max-height:none;padding:16px 14px}
  aside details>summary{display:block;cursor:pointer;font-size:13px;color:#cbd6ee;
                        padding:6px 9px;background:rgba(255,255,255,.08);
                        border-radius:8px;list-style:none}
  aside details>summary::-webkit-details-marker{display:none}
  aside details[open]>summary{margin-bottom:6px}
  aside nav{max-height:52vh;overflow-y:auto}
  main{padding:0 12px 80px}
  article{padding:20px 16px 34px;border-radius:12px}
  h1{font-size:22px}
  h2{font-size:18px}
  h2,h3,h4{scroll-margin-top:58px}
  table{min-width:520px;font-size:.86em}
}

/* ── 打印 ────────────────────────────────────────────────── */
@media print{
  body{background:#fff}
  aside,.topbar,#toTop{display:none}
  .layout{grid-template-columns:1fr;max-width:none}
  main{padding:0}
  article{border:none;box-shadow:none;padding:0}
  h2,h3{page-break-after:avoid}
  table,.table-wrap{page-break-inside:avoid}
}
"""

# 页面交互（渐进增强）：窄屏默认折起目录、目录滚动高亮、回到顶部。
# 侧栏目录 / 锚点 / 表格容器均在构建期写入 HTML，关掉 JS 仍可读。
_PAGE_JS = """
(function(){
  var box = document.getElementById('toc-box');
  if (box && window.innerWidth <= 1080) box.removeAttribute('open');

  var links = Array.prototype.slice.call(document.querySelectorAll('#toc a'));
  var heads = links.map(function(a){
    var h = a.getAttribute('href') || '';
    return h.charAt(0) === '#' ? document.getElementById(decodeURIComponent(h.slice(1))) : null;
  });
  var tops = [];
  function measure(){
    tops = heads.map(function(el){
      if (!el) return Infinity;
      var r = el.getBoundingClientRect();
      return r.top + (window.scrollY || window.pageYOffset || 0);
    });
  }
  var top = document.getElementById('toTop');
  function sync(){
    if (heads.length) {
      var y = (window.scrollY || window.pageYOffset || 0) + 120, cur = 0;
      for (var i = 0; i < tops.length; i++) if (tops[i] <= y) cur = i;
      for (var j = 0; j < links.length; j++) links[j].classList.toggle('active', j === cur);
    }
    if (top) top.classList.toggle('on', (window.scrollY || window.pageYOffset || 0) > 500);
  }
  if (top) top.addEventListener('click', function(){
    window.scrollTo({ top: 0, behavior: 'smooth' });
  });
  window.addEventListener('scroll', sync);
  window.addEventListener('resize', function(){ measure(); sync(); });
  window.addEventListener('load', function(){ measure(); sync(); });
  measure(); sync();
  setTimeout(function(){ measure(); sync(); }, 400);
})();
"""


def _md_inline(text: str) -> str:
    """行内 Markdown：`**粗体**`、`*斜体*`、`` `代码` ``、`[文字](链接)`。

    先转义 HTML 特殊字符，再还原上述行内语法（链接/代码需保留真实字符）。
    """
    # 保护链接与代码，避免其中内容被误转义
    tokens = []

    def _stash(s):
        tokens.append(s)
        return f"\x00{len(tokens) - 1}\x00"

    # 链接 [text](url)
    text = re.sub(
        r"\[([^\]]+)\]\(([^)\s]+)\)",
        lambda m: _stash(f'<a href="{m.group(2)}" target="_blank" rel="noopener">{m.group(1)}</a>'),
        text,
    )
    # 行内代码 `code`
    text = re.sub(r"`([^`]+)`", lambda m: _stash(f"<code>{html.escape(m.group(1))}</code>"), text)
    # 转义其余 HTML
    text = html.escape(text)
    # 粗体 **x**
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    # 斜体 *x*（不误伤已转成 <strong> 的粗体）
    text = re.sub(r"(?<!\*)\*(?!\*)([^*]+?)\*(?!\*)", r"<em>\1</em>", text)
    # 还原占位符
    text = re.sub(r"\x00(\d+)\x00", lambda m: tokens[int(m.group(1))], text)
    return text


# ---------------------------------------------------------------------------
# 侧栏目录（与《报告生成统一规范》网页版报告同款：中文锚点 + 三级目录）
# ---------------------------------------------------------------------------
def _plain_heading(raw: str) -> str:
    """标题去掉 Markdown 行内标记后的纯文本（用于锚点与目录标签）。"""
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", raw)
    s = re.sub(r"[*_`~]", "", s)
    return s.strip()


def _heading_slug(text: str, level: int, used: set) -> str:
    """生成锚点 `h<级别>-<标题去标点>`（保留中文；重名追加 -2/-3，保证唯一）。"""
    v = re.sub(r"[^\w\s-]", "", text).strip().lower()
    v = re.sub(r"[\s_-]+", "-", v).strip("-")
    base = f"h{level}-{v}" if v else f"h{level}"
    anchor = base
    k = 2
    while anchor in used:
        anchor = f"{base}-{k}"
        k += 1
    used.add(anchor)
    return anchor


def _toc_html(toc: list) -> str:
    """把 [(level, anchor, text)] 转成侧栏目录条目（h2 一级，h3/h4 缩进）。"""
    items = []
    for level, anchor, text in toc:
        cls = {3: ' class="lv3"', 4: ' class="lv4"'}.get(level, "")
        label = text if len(text) <= 44 else text[:44].rstrip() + "…"
        items.append(f'<a href="#{anchor}"{cls}>{html.escape(label)}</a>')
    return "\n        ".join(items) or '<a href="#top-anchor">正文</a>'


def md_to_html(md: str, title: str = "", source: str = "") -> str:
    """将报告使用的 Markdown 子集转换为完整自包含 HTML 文档。

    版式对齐《报告生成统一规范》网页版：侧栏目录（h2/h3/h4，中文锚点）、
    正文卡片、表格构建期 `.table-wrap` 包裹、回到顶部、打印样式；
    零外部请求，单文件可离线查看。
    """
    lines = md.split("\n")
    out = []
    toc = []
    used = set()
    i = 0
    n = len(lines)
    in_table = False

    def _close_table():
        nonlocal in_table
        if in_table:
            out.append("</tbody></table></div>")
            in_table = False

    while i < n:
        line = lines[i]

        # 表格：以 | 开头且下一行是分隔行
        if line.strip().startswith("|") and i + 1 < n and re.match(r"^\s*\|?[\s:|-]+\|?\s*$", lines[i + 1]):
            _close_table()
            header_cells = [c.strip() for c in line.strip().strip("|").split("|")]
            out.append('<div class="table-wrap"><table><thead><tr>')
            for c in header_cells:
                out.append(f"<th>{_md_inline(c)}</th>")
            out.append("</tr></thead><tbody>")
            i += 2  # 跳过表头与分隔行
            in_table = True
            continue

        if in_table:
            if line.strip().startswith("|") and line.strip().endswith("|"):
                cells = [c.strip() for c in line.strip().strip("|").split("|")]
                out.append("<tr>" + "".join(f"<td>{_md_inline(c)}</td>" for c in cells) + "</tr>")
                i += 1
                continue
            else:
                _close_table()

        # 水平线
        if re.match(r"^\s*---\s*$", line):
            out.append("<hr>")
            i += 1
            continue

        # 标题：h1 不进目录；h2/h3/h4 生成唯一中文锚点并收入侧栏目录
        m = re.match(r"^(#{1,4})\s+(.*)$", line)
        if m:
            level = len(m.group(1))
            raw = m.group(2)
            if level == 1:
                out.append(f"<h1>{_md_inline(raw)}</h1>")
            else:
                plain = _plain_heading(raw)
                anchor = _heading_slug(plain, level, used)
                out.append(f'<h{level} id="{html.escape(anchor)}">{_md_inline(raw)}</h{level}>')
                toc.append((level, anchor, plain))
            i += 1
            continue

        # 引用块（连续 > 行）
        if line.lstrip().startswith(">"):
            quote = []
            while i < n and lines[i].lstrip().startswith(">"):
                quote.append(_md_inline(lines[i].lstrip()[1:].strip()))
                i += 1
            out.append('<blockquote>' + "<br>".join(quote) + "</blockquote>")
            continue

        # 空行
        if not line.strip():
            i += 1
            continue

        # 普通段落
        # 每一行单独处理，避免作者、日期、来源等信息被合并
        if line.strip():
            out.append("<p>" + _md_inline(line) + "</p>")
            i += 1
            continue
        else:
            # 兜底：若本行未被任何分支消费（例如孤立的 | 行），
            # 必须推进 i，避免主循环死循环。
            i += 1

    _close_table()

    body_html = "\n".join(out)
    toc_html = _toc_html(toc)
    n_toc = len(toc)

    page_title = title or "RNTS 报告"
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    mt = re.search(r"\*\*生成时间\*\*:\s*([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2})", md)
    md_time = mt.group(1) if mt else now_str

    meta_lines = []
    if source:
        meta_lines.append(f"源文件 {html.escape(source)}")
    meta_lines.append(f"md 更新 {md_time}")
    meta_lines.append(f"HTML 生成 {now_str}")
    meta_lines.append("图 0 张 · 公式 0 处")
    meta_lines.append(f"目录 {n_toc} 条")
    meta_lines.append("单文件自包含 · 离线可读")
    meta_html = "<br>".join(meta_lines)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta http-equiv="Cache-Control" content="no-cache, no-store, must-revalidate">
<meta http-equiv="Pragma" content="no-cache">
<meta http-equiv="Expires" content="0">
<!-- BUILD style=st3 toc=1-4 tool={__version__} -->
<title>{html.escape(page_title)}</title>
<style>{_CSS}</style>
</head>
<body>
<div class="layout">
  <aside>
    <div class="brand">RNTS &middot; 报告</div>
    <div class="ttl"><a href="#top-anchor">{html.escape(page_title)}</a></div>
    <details id="toc-box" open>
      <summary>目录（{n_toc} 节）</summary>
      <nav id="toc">
        {toc_html}
      </nav>
    </details>
    <div class="foot">{meta_html}</div>
  </aside>
  <main>
    <div class="topbar"><span>RNTS v{__version__} — Research News Tracking System for Quantum Physics</span><span class="badge">生成于 {now_str}</span></div>
    <article class="wrap" id="top-anchor">
{body_html}
    </article>
  </main>
</div>
<div id="toTop" title="回到顶部">&#8593;</div>
<script>{_PAGE_JS}</script>
</body>
</html>"""


def build_html_report(md: str, title: str, source: str = "") -> str:
    """由 Markdown 报告生成 HTML 文档字符串。"""
    return md_to_html(md, title=title, source=source)

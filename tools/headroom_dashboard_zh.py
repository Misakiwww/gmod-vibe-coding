#!/usr/bin/env python3
"""
headroom_dashboard_zh.py — 汉化 headroom dashboard 为中文。

headroom 的 dashboard 是单文件 HTML(由 proxy 的 /dashboard 路由 serve),
文本分布在 HTML 标签和 Alpine.js JS 字符串里。本脚本做精确字符串替换。

特点:
- 可重复执行(幂等):先还原备份再替换,多次跑结果一致。
- headroom 更新后重跑即可重新汉化。
- 保留所有 class/属性/JS 逻辑,只改可见文本。

用法:
  python tools/headroom_dashboard_zh.py           # 汉化
  python tools/headroom_dashboard_zh.py --restore # 还原英文
  python tools/headroom_dashboard_zh.py --check   # 查看当前状态
"""
import os, sys, re, shutil, glob

HTML_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    *[],
) if False else None  # placeholder

# headroom 安装路径
import headroom
HTML_PATH = os.path.join(
    os.path.dirname(headroom.__file__),
    "dashboard", "templates", "dashboard.html"
)

# === 翻译映射表(英文 → 中文)===
# 注意:长字符串优先替换,避免短串误伤子串。
TRANSLATIONS = [
    # --- 标题/品牌 ---
    ("Headroom Dashboard", "Headroom 控制台"),
    ("HEADROOM", "HEADROOM"),  # 品牌名保留
    # --- 视图切换 ---
    ("Session", "本次会话"),
    ("Lifetime", "累计"),
    ("Per-Project", "按项目"),
    ("Per-Provider", "按供应商"),
    ("History", "历史"),
    # --- 状态 ---
    ("Anon Telemetry", "匿名遥测"),
    ("Status", "状态"),
    ("Healthy", "健康"),
    ("Context Tool", "上下文工具"),
    # --- 核心指标卡 ---
    ("Proxy $ Saved", "代理节省 $"),
    ("Token Savings", "Token 节省"),
    ("Output Tokens Saved", "输出 Token 节省"),
    ("Overhead", "开销"),
    ("Overhead Range", "开销范围"),
    ("Throughput", "吞吐量"),
    # --- 延迟 ---
    ("Latency", "延迟"),
    ("Input (wall / active p50)", "输入(墙钟/活跃 p50)"),
    ("Compression (p50 / p95)", "压缩(p50 / p95)"),
    ("Forward (p50 / p95)", "转发(p50 / p95)"),
    ("Generation (p50 / p95)", "生成(p50 / p95)"),
    ("TTFB (upstream)", "TTFB(上游)"),
    ("TTFB Range", "TTFB 范围"),
    ("Current 5m (active p50):", "当前 5 分钟(活跃 p50):"),
    # --- Token 流 ---
    ("Token flow", "Token 流向"),
    ("Token Usage", "Token 用量"),
    ("Tokens Sent", "已发送 Token"),
    ("Tokens Removed", "已移除 Token"),
    ("Tokens Saved", "已节省 Token"),
    ("Tokens", "Token"),
    ("Before", "压缩前"),
    ("After", "压缩后"),
    ("Saved", "节省"),
    ("Sent", "已发送"),
    ("Reduction", "降幅"),
    # --- Before/After 对比 ---
    ("Before Compression", "压缩前"),
    ("After Compression (sent)", "压缩后(已发送)"),
    ("What Headroom Removed", "Headroom 移除内容"),
    ("Raw vs Submitted", "原始 vs 提交"),
    ("Original Tokens", "原始 Token"),
    ("Compressed Tokens", "压缩后 Token"),
    # --- Agent 用量 ---
    ("Agent Usage", "Agent 用量"),
    ("Before and after token usage by detected client", "各客户端的压缩前后 Token 用量"),
    ("Per-Model Breakdown", "按模型明细"),
    ("Per-Model Token Savings", "各模型 Token 节省"),
    ("Exact tokens saved per model", "每个模型的精确节省 Token"),
    ("Show all models", "显示所有模型"),
    ("Show only this model", "仅显示此模型"),
    ("Show only this model in the chart", "图表中仅显示此模型"),
    # --- 节省明细 ---
    ("Savings Breakdown", "节省明细"),
    ("Savings %", "节省 %"),
    ("Savings Over Time", "节省趋势"),
    ("Savings", "节省"),
    ("Saved $", "节省 $"),
    ("Saved by Compression", "压缩节省"),
    ("Saved by Headroom", "Headroom 节省"),
    ("Compression", "压缩"),
    ("Prefix Cache Discount", "前缀缓存折扣"),
    ("Provider-native caching", "供应商原生缓存"),
    ("Anthropic Subscription Window", "Anthropic 订阅窗口"),
    ("GitHub Copilot Quota", "GitHub Copilot 配额"),
    ("OpenAI Codex Rate-Limit Window", "OpenAI Codex 限流窗口"),
    ("Extra Usage (Overage)", "额外用量(超额)"),
    ("Cost with Headroom", "使用 Headroom 成本"),
    ("Expected cost without Headroom", "不使用 Headroom 预期成本"),
    # --- 历史 ---
    ("Historical Summary", "历史汇总"),
    ("Historical Savings Trend", "历史节省趋势"),
    ("Historical Proxy Compression", "历史代理压缩"),
    ("Historical savings", "历史节省"),
    ("Lifetime Compression Savings", "累计压缩节省"),
    ("Lifetime Tokens Saved", "累计节省 Token"),
    ("Daily Savings", "每日节省"),
    ("Weekly Savings", "每周节省"),
    ("Monthly Savings", "每月节省"),
    ("Daily cumulative savings", "每日累计节省"),
    ("Weekly cumulative savings", "每周累计节省"),
    ("Monthly cumulative savings", "每月累计节省"),
    ("Average Saved / Day", "日均节省"),
    ("Average Saved / Week", "周均节省"),
    ("Average / month", "月均"),
    ("Cumulative proxy compression savings", "代理压缩累计节省"),
    ("Based on persisted daily buckets", "基于持久化的每日统计桶"),
    ("Based on persisted weekly buckets", "基于持久化的每周统计桶"),
    ("Recent Historical Checkpoints", "近期历史检查点"),
    ("Checkpoint history", "检查点历史"),
    ("Checkpoints", "检查点"),
    ("No persisted savings history yet", "尚无持久化的节省记录"),
    ("Waiting for saved requests", "等待已保存的请求"),
    # --- 缓存 ---
    ("Cache Efficiency", "缓存效率"),
    ("Cache Reads", "缓存读取"),
    ("Cache Writes", "缓存写入"),
    ("Cache Busts", "缓存失效"),
    ("Cache Miss Attribution", "缓存未命中归因"),
    ("Hit Rate", "命中率"),
    ("Prefix Cache Impact", "前缀缓存影响"),
    ("Prefix Change", "前缀变化"),
    ("Prefix Freeze Net", "前缀冻结净值"),
    ("Compression vs Cache", "压缩 vs 缓存"),
    ("Lost to Cache Busts", "因缓存失效损失"),
    ("Total Misses", "总未命中"),
    ("Bucket Mix", "统计桶分布"),
    ("Observed TTL Buckets", "观测到的 TTL 统计桶"),
    ("Observed write-token split", "观测到的写入 Token 分布"),
    ("Of total wire input tokens", "占传输输入 Token 总量"),
    ("Dynamic Dates", "动态日期"),
    ("TTL Expiry", "TTL 过期"),
    ("Retention", "保留"),
    ("No TTL bucket data", "无 TTL 统计桶数据"),
    # --- 转换/变换 ---
    ("Message Transformations", "消息变换"),
    ("Transforms Applied", "已应用变换"),
    ("Pipeline Breakdown", "Pipeline 明细"),
    ("Recent Requests", "近期请求"),
    ("Forwarded to Anthropic", "已转发至 Anthropic"),
    # --- 提供商/项目 ---
    ("Providers", "供应商"),
    ("Project", "项目"),
    ("Per-Project Savings", "各项目节省"),
    ("Per-Provider Breakdown", "各供应商明细"),
    ("Model", "模型"),
    # --- 时间 ---
    ("Monthly", "每月"),
    ("Weekly", "每周"),
    ("Monthly Reset", "每月重置"),
    ("Month start", "月初"),
    ("Resets in", "重置倒计时"),
    ("Last Active", "最后活跃"),
    ("Active Days", "活跃天数"),
    ("Active", "活跃"),
    ("Latest total", "最新总计"),
    ("Time", "时间"),
    # --- 订阅/额度 ---
    ("Credits", "额度"),
    ("No Credits", "无额度"),
    ("Unlimited", "无限"),
    ("Premium", "高级"),
    ("Balanced", "均衡"),
    ("Completions", "补全次数"),
    ("Overage allowed", "允许超额"),
    ("No overage", "无超额"),
    ("Net positive", "净收益"),
    ("Net negative", "净亏损"),
    ("Headroom Contribution This Window", "本窗口 Headroom 贡献"),
    ("Pay-as-you-go credits balance", "按量付费额度余额"),
    # --- 废弃检测 ---
    ("Waste Detected", "检测到浪费"),
    ("HTML Noise", "HTML 噪音"),
    ("JSON Bloat", "JSON 冗余"),
    ("Repetition", "重复内容"),
    ("Whitespace", "空白字符"),
    # --- 性能 ---
    ("Performance", "性能"),
    ("Efficiency", "效率"),
    ("Optimization Time", "优化耗时"),
    ("Headroom Overhead", "Headroom 开销"),
    ("Proxy Removed", "代理移除"),
    ("Proxy", "代理"),
    # --- 请求 ---
    ("Requests", "请求"),
    ("Failed Requests", "失败请求"),
    ("No requests yet", "暂无请求"),
    ("Input", "输入"),
    ("Output", "输出"),
    ("Output Tokens", "输出 Token"),
    ("Showing", "显示"),
    ("Selected points", "已选点数"),
    ("Selected series", "已选系列"),
    # --- 杂项 ---
    ("Unknown", "未知"),
    ("Mostly TTL lapse", "主要是 TTL 过期"),
    ("Mostly prefix change", "主要是前缀变化"),
    ("Documentation", "文档"),
    ("Share", "分享"),
    ("Persisted locally", "本地持久化"),
    ("Failed to export history", "导出历史失败"),
    ("Toggle light/dark mode", "切换明暗主题"),
    # --- CLI 过滤 ---
    ("CLI output filtering (lifetime)", "CLI 输出过滤(累计)"),
]


def find_backup():
    baks = sorted(glob.glob(f"{HTML_PATH}.zh-pre.*.bak"))
    return baks[-1] if baks else None


def localize():
    if not os.path.exists(HTML_PATH):
        sys.exit(f"dashboard.html 未找到: {HTML_PATH}")
    bak = find_backup()
    if bak:
        shutil.copy2(bak, HTML_PATH)
        print(f"还原自备份后汉化: {os.path.basename(bak)}")
    else:
        ts = __import__("datetime").datetime.now().strftime("%Y%m%d%H%M%S")
        bak = f"{HTML_PATH}.zh-pre.{ts}.bak"
        shutil.copy2(HTML_PATH, bak)
        print(f"首次汉化,备份: {os.path.basename(bak)}")
    html = open(HTML_PATH, encoding="utf-8").read()
    count = 0
    for en, zh in TRANSLATIONS:
        # 同时替换:HTML 标签间 >Text<、JS 字符串 'Text'/"Text"、属性值
        for pat in [f">{en}<", f"'{en}'", f'"{en}"']:
            n = html.count(pat)
            if n:
                html = html.replace(pat, pat.replace(en, zh) if pat[0] != ">" else f">{zh}<")
                count += n
    open(HTML_PATH, "w", encoding="utf-8").write(html)
    print(f"汉化完成,替换 {count} 处文本")


def restore():
    bak = find_backup()
    if not bak:
        sys.exit("无备份可还原")
    shutil.copy2(bak, HTML_PATH)
    print(f"已还原英文: {os.path.basename(bak)}")


def check():
    if not os.path.exists(HTML_PATH):
        sys.exit(f"dashboard.html 未找到: {HTML_PATH}")
    html = open(HTML_PATH, encoding="utf-8").read()
    en_hits = sum(html.count(f">{en}<") + html.count(f"'{en}'") for en, _ in TRANSLATIONS[:20])
    zh_hits = sum(html.count(zh) for _, zh in TRANSLATIONS[:20])
    print(f"前 20 条映射: 英文残留 {en_hits} 处 | 中文 {zh_hits} 处")
    bak = find_backup()
    print(f"备份: {os.path.basename(bak) if bak else '无'}")
    print("状态:", "已汉化" if zh_hits > en_hits else "未汉化/英文")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "localize"
    {"localize": localize, "--restore": restore, "--check": check,
     "restore": restore, "check": check}.get(mode, localize)()

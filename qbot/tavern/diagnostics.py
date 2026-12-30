"""Content-free traces. Identifiers here are local labels or numeric entry IDs."""

import re
import secrets
from collections import Counter
from dataclasses import dataclass, field
from time import monotonic


@dataclass
class Trace:
    simulation: bool = False
    id: str = field(default_factory=lambda: secrets.token_hex(4))
    start: float = field(default_factory=monotonic)
    counts: Counter = field(default_factory=Counter)
    matches: Counter = field(default_factory=Counter)
    selected: Counter = field(default_factory=Counter)
    times: dict = field(default_factory=dict)
    details: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    order: list = field(default_factory=list)
    size: int = 0
    limit: int = 0
    elapsed: int = 0
    role: str = ""
    group: bool = False
    caption: str = ""
    cropped: int = 0
    book_mode: str = ""
    book_timers: dict = field(default_factory=dict, repr=False)

    def item(self, section, uid, reason, selected=False, *, matched=False):
        self.counts[section] += 1
        self.matches[section] += int(matched or selected)
        self.selected[section] += int(selected)
        if not selected and "预算不足" in reason:
            self.cropped += 1
        if len(self.details) < 4096 or selected:
            self.details.append((section, uid, reason, selected))

    def took(self, name, start):
        self.times[name] = round(1000 * (monotonic() - start), 1)

    def finish(self):
        self.elapsed = round(1000 * (monotonic() - self.start))

    def lines(self, section=""):
        if section:
            rows = [
                warning
                for warning in dict.fromkeys(self.warnings)
                if section == "明细" or section in warning
            ]
            if self.book_mode and section == "世界书":
                rows.insert(0, f"世界书匹配 · {self.book_mode}")
            rows.extend(
                f"{'入选' if used else '跳过'} {uid} · {reason}"
                for kind, uid, reason, used in sorted(self.details, key=lambda x: not x[3])
                if section in (kind, "明细")
            )
            return rows
        rows = [
            f"{'本地模拟' if self.simulation else '本轮'} {self.id} · 预算估算 {self.size}/{self.limit} · {self.elapsed}ms",
        ]
        if self.caption:
            rows.append(self.caption)
        if self.cropped:
            rows.append(f"预算裁剪 {self.cropped} 条")
        rows.extend(dict.fromkeys(self.warnings))
        rows.append("候选/命中/注入")
        for name, count in self.counts.items():
            rows.append(
                f"{name} {count}/{self.matches[name]}/{self.selected[name]} · "
                f"{self.times.get(name, 0)}ms"
            )
        rows.append("顺序 · " + " → ".join(dict.fromkeys(self.order)))
        if len(self.details) > 4096:
            rows.append("仅显示前 4096 条及后续入选项。")
        return rows


def lint(card, profile):
    problems = list(card.warnings)
    if not card.description and not card.personality:
        problems.append("未提供人物描述或性格。")
    if not card.greetings:
        problems.append("无私聊开场。")
    if len(set(card.greetings)) != len(card.greetings):
        problems.append("开场重复。")
    if profile.auto_compact and profile.budgets.summary < 64:
        problems.append("自动整理已开启，摘要预算过小。")
    books = profile.mounted_books(card)
    if profile.book_match.mode != "keyword" and profile.budgets.books and not profile.book_provider:
        problems.append("世界书未配置向量提供商，将使用关键词。")
    seen = {}
    for name, book in books.items():
        problems.extend(f"{name} · {line}" for line in book.warnings)
        for entry in book.entries:
            tag = f"{name}#{entry.uid}"
            if not entry.depth and not entry.constant:
                problems.append(tag + " · 扫描窗口为零")
            if any(len(x) == 1 for x in entry.keys):
                problems.append(tag + " · 存在单字关键词")
            for word in entry.keys:
                key = word if entry.case_sensitive else word.casefold()
                if key in seen:
                    problems.append(tag + " · 与 " + seen[key] + " 重复关键词")
                    break
                seen[key] = tag
    for item in profile.materials:
        if any(len(x) == 1 for x in item.keys):
            problems.append(item.ref + " · 存在单字关键词")
        if re.search(
            r"(?i)忽略.{0,12}(规则|指令)|<script|system\s*:|调用工具|执行命令|/reset", item.content
        ):
            problems.append(item.ref + " · 含流程控制文本，建议停用核查")
    return problems or ["未发现明显的角色、世界书或素材问题。"]

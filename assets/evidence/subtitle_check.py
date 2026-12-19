#!/usr/bin/env python3
"""Subtitle Check v1.2 — rule-based subtitle QA. Zero LLM cost, fully local.

Supports SRT / WebVTT / ASS parsing and checks:
half-width punctuation, simplified-Chinese characters, mainland-China terms,
line length, timeline overlap / too-short cues / tiny gaps, repeated
characters, leading/trailing whitespace, and numbers without a source
(optional manifest).
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from dataclasses import dataclass, field, asdict
from pathlib import Path

VERSION = "1.2.1"

# ---------------------------------------------------------------- data tables

# Simplified-only characters (curated common set; shared glyphs excluded so
# valid Traditional text is never flagged). Not exhaustive; extend freely.
SIMPLIFIED_CHARS = set(
    "与专业东个为么义乐习书买云们价众优会传体儿党关兴养册写军农决冻减则务动势区医卖厂"
    "历压发变号后员团国图场垒备复头妇学实审宽对导师带帧干广库应开异强录志态战户执抢护"
    "报担换据摄数斗无时暂术机杂权来构标桥梁检残气汉沟没测济浏润游满灾点炼热爱环现电画"
    "疗监码税笔筑简纤级纸线练组织经结绘络统继维缓编缩网罚职联胁胜脱腾艺范药虏装见观规"
    "视览计订认让训议记许论讼设证评识诉诚话该语说请诺读课谁调谈谋谍谐财责败账质贫贸费"
    "资赛赞赠赶趋车转软载输辩边达过运还这进远适选逻邓邮邻郁郑采银销长门问间闻阅队险隐"
    "项预领颈频题风飞饭馆馈验鸿"
)

# Mainland-China terms (Traditional glyphs) -> Taiwan usage.
MAINLAND_TERMS = {
    "視頻": "影片", "軟件": "軟體", "硬件": "硬體", "網絡": "網路",
    "默認": "預設", "設置": "設定", "打印": "列印", "鼠標": "滑鼠",
    "屏幕": "螢幕", "質量": "品質", "用戶": "使用者", "項目": "專案",
    "數據": "資料", "信息": "資訊", "文件夾": "資料夾", "內存": "記憶體",
    "硬盤": "硬碟", "光盤": "光碟", "菜單": "選單", "窗口": "視窗",
    "鏈接": "連結", "點擊": "點選", "登錄": "登入", "注冊": "註冊",
    "賬號": "帳號", "視頻號": "影片頻道", "博主": "創作者",
    "粉絲": "追蹤者", "點贊": "按讚", "評論": "留言", "私信": "私訊",
    "群聊": "群組聊天", "地鐵": "捷運", "公交": "公車",
    "出租車": "計程車", "自行車": "腳踏車", "摩托車": "機車",
    "空調": "冷氣", "音箱": "喇叭", "鼠標墊": "滑鼠墊",
}

# Common Traditional-Chinese typos (unambiguous wrong forms) -> correct form.
COMMON_TYPOS = {
    "以經": "已經", "因該": "應該", "覺的": "覺得", "做為": "作為",
    "既使": "即使", "即然": "既然", "連繫": "聯繫", "侯選": "候選",
    "藍芽": "藍牙", "影嚮": "影響", "暴炸": "爆炸", "決對": "絕對",
    "迫不急待": "迫不及待", "再接再勵": "再接再厲", "一愁莫展": "一籌莫展",
    "莫名奇妙": "莫名其妙", "甘敗下風": "甘拜下風", "憑添": "平添",
    "渡假": "度假", "既往不究": "既往不咎", "不徑而走": "不脛而走",
    "食不裹腹": "食不果腹", "濫芋充數": "濫竽充數", "針貶": "針砭",
    "震憾": "震撼", "渲洩": "宣洩", "部份": "部分", "其它": "其他",
    "知到": "知道", "帳號密碼": "帳號密碼", "登陸": "登入",
}
COMMON_TYPOS.pop("帳號密碼")

HALFWIDTH_MAP = {",": "，", ";": "；", ":": "：", "?": "？", "!": "！",
                 "(": "（", ")": "）", ".": "。"}

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?%?")


# ------------------------------------------------------------------- parsing

@dataclass
class Cue:
    index: int
    start: float
    end: float
    text: str
    lines: list = field(default_factory=list)

    @property
    def duration(self) -> float:
        return self.end - self.start


def _ts_to_seconds(ts: str) -> float:
    ts = ts.strip().replace(",", ".")
    parts = ts.split(":")
    if len(parts) == 3:
        h, m, s = parts
    elif len(parts) == 2:
        h, m, s = "0", parts[0], parts[1]
    else:
        raise ValueError(f"bad timestamp: {ts!r}")
    return int(h) * 3600 + int(m) * 60 + float(s)


def _clean_lines(raw: str) -> list:
    text = re.sub(r"<[^>]+>", "", raw)          # strip HTML-ish tags (SRT/VTT)
    text = re.sub(r"\{[^}]*\}", "", text)        # strip ASS override tags
    return text.split("\n")


def parse_srt(content: str) -> list:
    cues = []
    blocks = re.split(r"\n\s*\n", content.strip())
    for block in blocks:
        lines = [l for l in block.split("\n")]
        time_line = next((l for l in lines if "-->" in l), None)
        if not time_line:
            continue
        start_s, end_s = [p.strip() for p in time_line.split("-->")]
        idx = lines.index(time_line)
        raw = "\n".join(lines[idx + 1:])
        cues.append(Cue(len(cues) + 1, _ts_to_seconds(start_s),
                        _ts_to_seconds(end_s.split()[0]), raw, _clean_lines(raw)))
    return cues


def parse_vtt(content: str) -> list:
    cues = []
    body = re.sub(r"^WEBVTT[^\n]*\n", "", content.strip(), count=1)
    blocks = re.split(r"\n\s*\n", body)
    for block in blocks:
        lines = block.split("\n")
        if lines and lines[0].startswith(("NOTE", "STYLE", "REGION")):
            continue
        time_line = next((l for l in lines if "-->" in l), None)
        if not time_line:
            continue
        start_s, end_s = [p.strip() for p in time_line.split("-->")]
        idx = lines.index(time_line)
        raw = "\n".join(lines[idx + 1:])
        cues.append(Cue(len(cues) + 1, _ts_to_seconds(start_s),
                        _ts_to_seconds(end_s.split()[0]), raw, _clean_lines(raw)))
    return cues


def parse_ass(content: str) -> list:
    cues = []
    fmt = None
    in_events = False
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("[events]"):
            in_events = True
            continue
        if stripped.startswith("[") and stripped.lower() != "[events]":
            in_events = False
        if not in_events:
            continue
        if stripped.lower().startswith("format:"):
            fmt = [f.strip().lower() for f in stripped[7:].split(",")]
            continue
        if stripped.lower().startswith("dialogue:"):
            payload = stripped[9:].lstrip()
            fields = payload.split(",", (len(fmt) - 1) if fmt else 9)
            if fmt and len(fields) == len(fmt):
                row = dict(zip(fmt, fields))
                start, end, text = row.get("start", "0"), row.get("end", "0"), row.get("text", "")
            else:  # default ASS order
                start, end, text = fields[1], fields[2], fields[-1]
            raw = text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
            cues.append(Cue(len(cues) + 1, _ts_to_seconds(start),
                            _ts_to_seconds(end), raw, _clean_lines(raw)))
    return cues


def parse_subtitles(content: str, filename: str = "") -> list:
    name = filename.lower()
    head = content.lstrip()[:200]
    if name.endswith(".ass") or name.endswith(".ssa") or "[events]" in content.lower():
        return parse_ass(content)
    if name.endswith(".vtt") or head.upper().startswith("WEBVTT"):
        return parse_vtt(content)
    return parse_srt(content)


# ------------------------------------------------------------------- checks

@dataclass
class Issue:
    cue: int
    code: str
    severity: str  # error | warning | info
    message_zh: str
    message_en: str
    start: float
    end: float
    excerpt: str = ""


def visible_chars(text):
    return len(re.sub(r"\s", "", text))


def cue_metrics(cues):
    """Per-cue reading-speed metrics: chars, duration, CPS, line lengths."""
    out = []
    for cue in cues:
        chars = visible_chars("\n".join(cue.lines))
        dur = cue.duration
        out.append({
            "cue": cue.index, "start": cue.start, "end": cue.end,
            "duration": round(dur, 3), "chars": chars,
            "cps": round(chars / dur, 2) if dur > 0 else None,
            "line_lengths": [visible_chars(l.strip()) for l in cue.lines if l.strip()],
        })
    return out



def check(cues, *, max_line_cjk=20, max_line_latin=42, min_duration=0.8,
          min_gap=0.12, manifest=None, check_numbers_without_manifest=False,
          max_cps_cjk=9.0, max_cps_latin=20.0, glossary=None):
    issues = []

    def add(cue, code, sev, zh, en, excerpt=""):
        issues.append(Issue(cue.index, code, sev, zh, en,
                            cue.start, cue.end, excerpt[:80]))

    manifest_values = None
    if manifest is not None:
        if not isinstance(manifest, (dict, list)):
            raise ValueError("manifest must be a JSON object or list")
        manifest_values = set()
        entries = (manifest.get("numbers", manifest.get("sources", []))
                   if isinstance(manifest, dict) else manifest)
        if isinstance(entries, dict):
            entries = list(entries.keys())
        if not isinstance(entries, list):
            raise ValueError("manifest numbers must be a list")
        for e in entries:
            manifest_values.add(str(e).replace(",", "").rstrip("%"))

    if glossary is None and isinstance(manifest, dict):
        glossary = manifest.get("terms") or manifest.get("glossary")
    if glossary is not None:
        if not isinstance(glossary, dict) or not all(
                isinstance(v, (list, tuple)) for v in glossary.values()):
            raise ValueError("manifest terms must map names to variant lists")
    prev = None
    latin_variants = {}  # lowercased word -> {variant: first cue}
    for cue in cues:
        text = "\n".join(cue.lines)

        # timeline
        if cue.end <= cue.start:
            add(cue, "invalid-range", "error",
                "結束時間不晚於開始時間", "End time is not after start time")
        elif cue.duration < min_duration:
            add(cue, "too-short", "warning",
                f"顯示時間過短（{cue.duration:.2f} 秒，建議至少 {min_duration} 秒）",
                f"Cue too short ({cue.duration:.2f}s, minimum {min_duration}s)")
        if prev is not None:
            if cue.start < prev.end:
                add(cue, "overlap", "error",
                    f"與上一條字幕時間重疊（上一條結束 {prev.end:.2f}s）",
                    f"Overlaps previous cue (previous ends {prev.end:.2f}s)")
            elif 0 <= cue.start - prev.end < min_gap:
                gap = cue.start - prev.end
                if gap <= 0.001:
                    # Back-to-back burned-in captions are a delivery style,
                    # not a defect: note once per cue at info level.
                    add(cue, "contiguous-cue", "info",
                        "與上一條連續顯示（間隔為零，燒錄字幕常見）",
                        "Back-to-back with previous cue (zero gap, common for burned-in captions)")
                else:
                    add(cue, "tiny-gap", "warning",
                        f"與上一條間隔過小（{gap * 1000:.0f} ms）",
                        f"Gap to previous cue too small ({gap * 1000:.0f} ms)")

        # reading speed (CPS)
        if cue.duration > 0:
            chars = visible_chars(text)
            cps = chars / cue.duration
            cps_limit = max_cps_cjk if CJK_RE.search(text) else max_cps_latin
            if cps > cps_limit:
                sev = "error" if cps > cps_limit * 1.5 else "warning"
                add(cue, "cps-too-high", sev,
                    f"閱讀速度過快（{chars} 字 / {cue.duration:.2f} 秒 = {cps:.1f} 字/秒，上限 {cps_limit:g}）",
                    f"Reading speed too high ({chars} chars / {cue.duration:.2f}s = {cps:.1f} CPS, limit {cps_limit:g})",
                    text.replace("\n", " "))

        # line count / double-line balance
        nonempty = [l.strip() for l in cue.lines if l.strip()]
        if len(nonempty) > 2:
            add(cue, "too-many-lines", "warning",
                f"共 {len(nonempty)} 行，建議最多 2 行",
                f"{len(nonempty)} lines; keep to at most 2", text.replace("\n", " "))
        elif len(nonempty) == 2:
            lens = [visible_chars(l) for l in nonempty]
            if max(lens) >= 8 and min(lens) / max(lens) < 0.4:
                add(cue, "line-unbalanced", "warning",
                    f"雙行長度不平衡（{lens[0]} 字 / {lens[1]} 字），建議重新斷行",
                    f"Unbalanced lines ({lens[0]} / {lens[1]} chars); re-break the lines",
                    text.replace("\n", " "))

        for line in cue.lines:
            stripped = line.strip()
            if line != stripped and stripped:
                add(cue, "whitespace", "warning",
                    "行首或行尾有多餘空白", "Leading or trailing whitespace", line)
            if not stripped:
                continue
            limit = max_line_cjk if CJK_RE.search(stripped) else max_line_latin
            visible = len(re.sub(r"\s", "", stripped))
            if visible > limit:
                add(cue, "line-too-long", "warning",
                    f"單行過長（{visible} 字，上限 {limit} 字）",
                    f"Line too long ({visible} chars, limit {limit})", stripped)

            # half-width punctuation (skip decimals like 3.14 and URLs)
            probe = re.sub(r"https?://\S+", "", stripped)
            for ch, full in HALFWIDTH_MAP.items():
                for m in re.finditer(re.escape(ch), probe):
                    if ch == "." and 0 < m.start() < len(probe) - 1 \
                            and probe[m.start() - 1].isdigit() and probe[m.start() + 1].isdigit():
                        continue
                    if ch == ":" and m.start() > 0 and probe[m.start() - 1].isdigit() \
                            and m.start() + 1 < len(probe) and probe[m.start() + 1].isdigit():
                        continue  # time like 12:30
                    add(cue, "halfwidth-punctuation", "warning",
                        f"半形標點「{ch}」，建議改為全形「{full}」",
                        f"Half-width punctuation '{ch}', use full-width '{full}'", stripped)
                    break  # one report per punctuation type per line

            simp = sorted({c for c in stripped if c in SIMPLIFIED_CHARS})
            if simp:
                add(cue, "simplified-char", "warning",
                    f"疑似簡體字：{'、'.join(simp)}",
                    f"Possible simplified Chinese: {', '.join(simp)}", stripped)

            for term, suggestion in MAINLAND_TERMS.items():
                if term in stripped:
                    add(cue, "mainland-term", "warning",
                        f"中國用語「{term}」，台灣建議「{suggestion}」",
                        f"Mainland term '{term}', Taiwan usage '{suggestion}'", stripped)

            for typo, correct in COMMON_TYPOS.items():
                if typo in stripped:
                    add(cue, "common-typo", "warning",
                        f"常見錯別字「{typo}」，應為「{correct}」",
                        f"Common typo '{typo}', should be '{correct}'", stripped)

            if glossary:
                for canonical, variants in glossary.items():
                    for variant in variants or []:
                        if variant and variant != canonical and variant in stripped:
                            add(cue, "term-inconsistent", "warning",
                                f"專有名詞不一致：「{variant}」應統一為「{canonical}」",
                                f"Inconsistent term: '{variant}' should be '{canonical}'",
                                stripped)

            # Skip URLs, repo/file paths (owner/repo) and filenames: their
            # casing is dictated by the path, not a proper-noun choice.
            # Token-based (linear) instead of a \S+ regex: a single huge
            # unspaced line made the old pattern quadratic (ReDoS-like).
            probe_words = " ".join(
                tok for tok in stripped.split()
                if "/" not in tok and not re.search(r"\.\w{2,4}$", tok))
            for word in re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", probe_words):
                latin_variants.setdefault(word.lower(), {}).setdefault(word, cue)

            for m in re.finditer(r"(.)\1{2,}", stripped):
                add(cue, "repeated-char", "warning",
                    f"重複字「{m.group(0)}」", f"Repeated character '{m.group(0)}'", stripped)

        # numbers / source manifest
        numbers = NUMBER_RE.findall(text)
        if numbers:
            if manifest_values is not None:
                for num in numbers:
                    if num.replace(",", "").rstrip("%") not in manifest_values:
                        add(cue, "number-no-source", "warning",
                            f"數字「{num}」不在來源清單（manifest）中",
                            f"Number '{num}' not in source manifest", text.replace("\n", " "))
            else:
                add(cue, "number-unchecked", "info",
                    f"含數字 {'、'.join(numbers)}，未提供來源清單核對",
                    f"Contains numbers {', '.join(numbers)}; no source manifest provided",
                    text.replace("\n", " "))
        prev = cue

    # proper-noun casing consistency (e.g. Youtube vs YouTube)
    for lower, variants in sorted(latin_variants.items()):
        if len(variants) > 1:
            forms = sorted(variants)
            canonical = max(forms, key=lambda f: sum(c.isupper() for c in f[1:]))
            for form in forms:
                if form != canonical:
                    add(variants[form], "term-inconsistent", "info",
                        f"專有名詞大小寫不一致：「{form}」與「{canonical}」並存，建議統一",
                        f"Inconsistent capitalization: '{form}' vs '{canonical}'",
                        form)
    return issues


def summarize(cues, issues):
    counts = {"error": 0, "warning": 0, "info": 0}
    by_code = {}
    for i in issues:
        counts[i.severity] = counts.get(i.severity, 0) + 1
        by_code[i.code] = by_code.get(i.code, 0) + 1
    n = max(len(cues), 1)
    score = 100 - (counts["error"] * 10 + counts["warning"] * 3
                   + counts["info"] * 1) / n * 10
    score = max(0.0, round(score, 1))
    grade = ("A" if score >= 90 else "B" if score >= 75 else
             "C" if score >= 60 else "D" if score >= 40 else "F")
    if counts["error"]:
        grade = min(grade, "C") if grade in "AB" else grade
    return {"cues": len(cues), "issues": len(issues), **counts,
            "by_code": dict(sorted(by_code.items())),
            "score": score, "grade": grade}


CHECKLIST = [
    ("no-errors", "無錯誤等級問題", "No error-level issues",
     lambda codes, s: s["error"] == 0),
    ("timeline", "時間軸無重疊、無效範圍", "No overlaps or invalid ranges",
     lambda codes, s: not ({"overlap", "invalid-range"} & codes)),
    ("reading-speed", "閱讀速度（CPS）在上限內", "Reading speed (CPS) within limit",
     lambda codes, s: "cps-too-high" not in codes),
    ("line-layout", "行數、行長與雙行平衡合格", "Line count, length and balance OK",
     lambda codes, s: not ({"line-too-long", "too-many-lines",
                            "line-unbalanced"} & codes)),
    ("punctuation", "標點全形一致", "Full-width punctuation consistent",
     lambda codes, s: "halfwidth-punctuation" not in codes),
    ("language", "無簡體字、中國用語與常見錯別字",
     "No simplified chars, mainland terms or common typos",
     lambda codes, s: not ({"simplified-char", "mainland-term",
                            "common-typo"} & codes)),
    ("terms", "專有名詞寫法一致", "Proper nouns consistent",
     lambda codes, s: "term-inconsistent" not in codes),
    ("numbers", "數字皆有來源", "All numbers sourced",
     lambda codes, s: None if "number-unchecked" in codes
     else "number-no-source" not in codes),
]


def delivery_checklist(cues, issues):
    s = summarize(cues, issues)
    codes = set(s["by_code"])
    out = []
    for key, zh, en, fn in CHECKLIST:
        result = fn(codes, s)
        item = {"key": key, "label_zh": zh, "label_en": en,
                "pass": None if result is None else bool(result)}
        if result is None:
            item["note_zh"] = "未檢查：未提供數字來源清單"
            item["note_en"] = "Not checked: no number source manifest provided"
        out.append(item)
    return out


def report_dict(cues, issues, source=""):
    return {"tool": "subtitle-check", "version": VERSION, "source": source,
            "summary": summarize(cues, issues),
            "checklist": delivery_checklist(cues, issues),
            "metrics": cue_metrics(cues),
            "issues": [asdict(i) for i in issues]}


def _fix_line(line):
    urls = []

    def stash(m):
        urls.append(m.group(0))
        return f"\x00{len(urls) - 1}\x00"

    out = re.sub(r"https?://\S+", stash, line.strip())
    for term, suggestion in sorted(MAINLAND_TERMS.items(),
                                   key=lambda kv: -len(kv[0])):
        out = out.replace(term, suggestion)
    for typo, correct in sorted(COMMON_TYPOS.items(), key=lambda kv: -len(kv[0])):
        out = out.replace(typo, correct)
    chars = list(out)
    for i, ch in enumerate(chars):
        if ch not in HALFWIDTH_MAP:
            continue
        prev_c = chars[i - 1] if i else ""
        next_c = chars[i + 1] if i + 1 < len(chars) else ""
        if ch == "." and prev_c.isdigit() and next_c.isdigit():
            continue
        if ch == ":" and prev_c.isdigit() and next_c.isdigit():
            continue
        chars[i] = HALFWIDTH_MAP[ch]
    out = "".join(chars)
    for i, url in enumerate(urls):
        out = out.replace(f"\x00{i}\x00", url)
    return out


def _srt_ts(sec):
    sec = max(sec, 0.0)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h):02d}:{int(m):02d}:{s:06.3f}".replace(".", ",")


def fixed_srt(cues):
    """Suggested-fix SRT: full-width punctuation, Taiwan terms, typos, trim.

    Timing is never changed; simplified characters are left for a human.
    """
    blocks = []
    for n, cue in enumerate(cues, 1):
        lines = [_fix_line(l) for l in cue.lines if l.strip()]
        blocks.append(f"{n}\n{_srt_ts(cue.start)} --> {_srt_ts(cue.end)}\n"
                      + "\n".join(lines))
    return "\n\n".join(blocks) + "\n"


def _fmt_time(sec):
    m, s = divmod(sec, 60)
    return f"{int(m):02d}:{s:05.2f}"


def report_html(cues, issues, source="", lang="zh"):
    zh = lang == "zh"
    s = summarize(cues, issues)
    title = "字幕檢查報告" if zh else "Subtitle Check Report"
    rows = []
    for i in issues:
        msg = i.message_zh if zh else i.message_en
        rows.append(
            f"<tr class='{i.severity}'><td>{i.cue}</td>"
            f"<td>{_fmt_time(i.start)}–{_fmt_time(i.end)}</td>"
            f"<td>{html.escape(i.severity)}</td><td>{html.escape(i.code)}</td>"
            f"<td>{html.escape(msg)}</td><td>{html.escape(i.excerpt)}</td></tr>")
    head = ("<tr><th>#</th><th>時間</th><th>等級</th><th>代碼</th><th>問題</th><th>原文</th></tr>"
            if zh else
            "<tr><th>#</th><th>Time</th><th>Severity</th><th>Code</th><th>Issue</th><th>Excerpt</th></tr>")
    summary = (f"共 {s['cues']} 條字幕，{s['issues']} 個問題"
               f"（錯誤 {s['error']}、警告 {s['warning']}、提示 {s['info']}）"
               f"，評分 {s['score']}（{s['grade']} 級）" if zh else
               f"{s['cues']} cues, {s['issues']} issues "
               f"({s['error']} errors, {s['warning']} warnings, {s['info']} info), "
               f"score {s['score']} (grade {s['grade']})")
    cl_title = "交付清單" if zh else "Delivery checklist"
    cl_rows = "".join(
        f"<tr><td>{'—' if c['pass'] is None else '✓' if c['pass'] else '✗'}</td>"
        f"<td>{html.escape(c['label_zh'] if zh else c['label_en'])}</td></tr>"
        for c in delivery_checklist(cues, issues))
    m_title = "每條閱讀速度" if zh else "Per-cue reading speed"
    m_head = ("<tr><th>#</th><th>時間</th><th>秒數</th><th>字數</th><th>字/秒</th><th>各行字數</th></tr>"
              if zh else
              "<tr><th>#</th><th>Time</th><th>Seconds</th><th>Chars</th><th>CPS</th><th>Line lengths</th></tr>")
    m_rows = "".join(
        f"<tr><td>{m['cue']}</td><td>{_fmt_time(m['start'])}–{_fmt_time(m['end'])}</td>"
        f"<td>{m['duration']}</td><td>{m['chars']}</td><td>{m['cps']}</td>"
        f"<td>{' / '.join(str(x) for x in m['line_lengths'])}</td></tr>"
        for m in cue_metrics(cues))
    return f"""<!DOCTYPE html>
<html lang="{'zh-Hant' if zh else 'en'}"><head><meta charset="utf-8">
<title>{title}</title><style>
body{{font-family:system-ui,'Noto Sans TC',sans-serif;margin:2rem;color:#1f2a44;background:#f6f0e6}}
table{{border-collapse:collapse;width:100%;background:#fff}}th,td{{border:1px solid #e2d9c9;padding:.5rem .75rem;text-align:left}}
tr.error td{{background:#fdecec}}tr.warning td{{background:#fff7e0}}tr.info td{{background:#eef4ff}}
</style></head><body><h1>{title}</h1><p>{html.escape(source)}</p><p>{summary}</p>
<h2>{cl_title}</h2><table>{cl_rows}</table>
<h2>{'問題' if zh else 'Issues'}</h2><table>{head}{''.join(rows)}</table>
<h2>{m_title}</h2><table>{m_head}{m_rows}</table></body></html>"""


def report_text(cues, issues, source="", lang="zh"):
    zh = lang == "zh"
    s = summarize(cues, issues)
    lines = [f"{'字幕檢查報告' if zh else 'Subtitle Check Report'}: {source}",
             f"cues={s['cues']} issues={s['issues']} error={s['error']} "
             f"warning={s['warning']} info={s['info']} "
             f"score={s['score']} grade={s['grade']}",
             "交付清單:" if zh else "Delivery checklist:"]
    for c in delivery_checklist(cues, issues):
        mark = '-' if c['pass'] is None else 'x' if c['pass'] else ' '
        lines.append(f"  [{mark}] "
                     f"{c['label_zh'] if zh else c['label_en']}")
    lines.append("每條閱讀速度:" if zh else "Per-cue reading speed:")
    for m in cue_metrics(cues):
        lines.append(f"  #{m['cue']} {_fmt_time(m['start'])} {m['chars']}字 "
                     f"{m['duration']}s cps={m['cps']} "
                     f"lines={'/'.join(str(x) for x in m['line_lengths'])}")
    for i in issues:
        msg = i.message_zh if zh else i.message_en
        lines.append(f"[{i.severity}] #{i.cue} {_fmt_time(i.start)} {i.code}: {msg}")
    return "\n".join(lines)


# ---------------------------------------------------------------------- CLI

def main(argv=None):
    p = argparse.ArgumentParser(
        prog="subtitle-check",
        description="Rule-based subtitle QA (SRT/VTT/ASS). Local only, zero LLM cost. "
                    "字幕規則檢查，本機執行、零 LLM 成本。")
    p.add_argument("input", nargs="+", help="subtitle file(s) (.srt/.vtt/.ass); multiple files = batch mode")
    p.add_argument("--format", choices=["text", "json", "html"], default="text")
    p.add_argument("--output", "-o", help="write report to this file")
    p.add_argument("--manifest", help="JSON file listing sourced numbers, e.g. {\"numbers\": [\"88\", \"79.2\"]}")
    p.add_argument("--lang", choices=["zh", "en"], default="zh")
    p.add_argument("--max-line-cjk", type=int, default=20)
    p.add_argument("--max-line-latin", type=int, default=42)
    p.add_argument("--min-duration", type=float, default=0.8)
    p.add_argument("--min-gap", type=float, default=0.12)
    p.add_argument("--max-cps-cjk", type=float, default=9.0,
                   help="max reading speed for CJK cues, chars/sec (default 9)")
    p.add_argument("--max-cps-latin", type=float, default=20.0,
                   help="max reading speed for Latin cues, chars/sec (default 20)")
    p.add_argument("--fix", metavar="FILE",
                   help="write suggested-fix SRT (single input only)")
    p.add_argument("--fix-dir", metavar="DIR",
                   help="write suggested-fix SRT per input into this directory")
    p.add_argument("--check-numbers", action="store_true",
                   help="flag numbers even without a manifest (info level)")
    p.add_argument("--fail-on", choices=["error", "warning", "never"], default="error",
                   help="exit 1 when issues at this level exist (default: error)")
    p.add_argument("--version", action="version", version=f"subtitle-check {VERSION}")
    args = p.parse_args(argv)

    for name in ("max_line_cjk", "max_line_latin",
                 "max_cps_cjk", "max_cps_latin"):
        if getattr(args, name) <= 0:
            p.error(f"--{name.replace('_', '-')} must be > 0")
    for name in ("min_duration", "min_gap"):
        if getattr(args, name) < 0:
            p.error(f"--{name.replace('_', '-')} must be >= 0")

    manifest = None
    if args.manifest:
        try:
            manifest = json.loads(
                Path(args.manifest).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            print(f"subtitle-check: cannot read manifest: {e}",
                  file=sys.stderr)
            return 2
    if args.fix and len(args.input) > 1:
        p.error("--fix is for a single input; use --fix-dir for batch")
    results = []
    for name in args.input:
        path = Path(name)
        try:
            content = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError as e:
            print(f"subtitle-check: cannot read input: {e}", file=sys.stderr)
            return 2
        cues = parse_subtitles(content, path.name)
        try:
            issues = check(cues, max_line_cjk=args.max_line_cjk,
                           max_line_latin=args.max_line_latin,
                           min_duration=args.min_duration,
                           min_gap=args.min_gap,
                           manifest=manifest,
                           check_numbers_without_manifest=args.check_numbers,
                           max_cps_cjk=args.max_cps_cjk,
                           max_cps_latin=args.max_cps_latin)
        except ValueError as e:
            print(f"subtitle-check: {e}", file=sys.stderr)
            return 2
        results.append((path, cues, issues))
        try:
            if args.fix:
                Path(args.fix).write_text(fixed_srt(cues), encoding="utf-8")
            if args.fix_dir:
                out_dir = Path(args.fix_dir)
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / (path.stem + ".fixed.srt")).write_text(
                    fixed_srt(cues), encoding="utf-8")
        except OSError as e:
            print(f"subtitle-check: cannot write fix output: {e}",
                  file=sys.stderr)
            return 2

    if len(results) == 1:
        path, cues, issues = results[0]
        if args.format == "json":
            out = json.dumps(report_dict(cues, issues, path.name),
                             ensure_ascii=False, indent=2)
        elif args.format == "html":
            out = report_html(cues, issues, path.name, args.lang)
        else:
            out = report_text(cues, issues, path.name, args.lang)
    elif args.format == "json":
        files = [report_dict(cues, issues, path.name)
                 for path, cues, issues in results]
        totals = {"files": len(files),
                  "cues": sum(f["summary"]["cues"] for f in files),
                  "issues": sum(f["summary"]["issues"] for f in files),
                  "error": sum(f["summary"]["error"] for f in files),
                  "warning": sum(f["summary"]["warning"] for f in files),
                  "info": sum(f["summary"]["info"] for f in files)}
        out = json.dumps({"tool": "subtitle-check", "version": VERSION,
                          "totals": totals, "files": files},
                         ensure_ascii=False, indent=2)
    elif args.format == "html":
        out = "\n<hr>\n".join(report_html(cues, issues, path.name, args.lang)
                               for path, cues, issues in results)
    else:
        zh = args.lang == "zh"
        head = "批次檢查摘要" if zh else "Batch summary"
        lines = [head]
        for path, cues, issues in results:
            sm = summarize(cues, issues)
            lines.append(f"{path.name}: cues={sm['cues']} issues={sm['issues']} "
                         f"error={sm['error']} warning={sm['warning']} "
                         f"info={sm['info']} score={sm['score']} grade={sm['grade']}")
        lines.append("")
        lines += [report_text(cues, issues, path.name, args.lang)
                  for path, cues, issues in results]
        out = "\n\n".join(lines)
    if args.output:
        try:
            Path(args.output).write_text(out, encoding="utf-8")
        except OSError as e:
            print(f"subtitle-check: cannot write output: {e}",
                  file=sys.stderr)
            return 2
    else:
        print(out)
    total_error = sum(summarize(c, i)["error"] for _, c, i in results)
    total_warning = sum(summarize(c, i)["warning"] for _, c, i in results)
    if args.fail_on == "error" and total_error:
        return 1
    if args.fail_on == "warning" and (total_error or total_warning):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Stop hook: if the user wrote in Persian and the reply is not Persian, block the stop and make Claude rewrite it.

Written notes did not stop English replies, so this enforces it.
Also blocks any paragraph, heading or list whose first strong letter is Latin (it would show left-aligned), and judges the language by
the user's last OWN message (peer cross-session notes are ignored for the language check).
"""
import json, re, sys

FA = re.compile(r'[؀-ۿ]')
LAT = re.compile(r'[A-Za-z]')


def strip(t):
    t = re.sub(r'<([a-zA-Z_-]+)[^>]*>.*?</\1>', ' ', t, flags=re.S)  # system-reminder etc.
    t = re.sub(r'```.*?```', ' ', t, flags=re.S)
    t = re.sub(r'`[^`]*`', ' ', t)
    t = re.sub(r'\]\([^)]*\)', ']', t)          # markdown link targets
    t = re.sub(r'https?://\S+', ' ', t)
    return t


def strip_count(t):
    """For the letter count only: drop paths and ids, which are Latin but not English text."""
    t = strip(t)
    t = re.sub(r'\S*[\\/]\S*', ' ', t)                  # paths: E:\CodeBase\My, C:/Users/...
    t = re.sub(r'\b(?=\w*\d)[\w-]{6,}\b', ' ', t)      # ids/hashes: b764afad, local_..., 753c9ff5
    return t


def texts(content):
    if isinstance(content, str):
        return [content], False
    out, tool = [], False
    for c in content or []:
        if c.get('type') == 'text':
            out.append(c.get('text', ''))
        elif c.get('type') == 'tool_result':
            tool = True
    return out, tool


LEAD = re.compile('^[\\s\\-*•#>\\[\\]()_~|‌‏‎«»"\'.:،!?]+')


LIST = re.compile(r'^\s*([-*•+]|\d+[.)])\s+')
STRONG = re.compile(r'[A-Za-z؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]')


def bad_lines(raw):
    """Blocks that would show LEFT-aligned. The app gives each paragraph, heading and list one
    direction from its first strong letter (digits and punctuation do not count), so only the
    first line of a paragraph and the first item of a list decide; later lines follow it."""
    t = re.sub(r'<([a-zA-Z_-]+)[^>]*>.*?</\1>', ' ', raw, flags=re.S)
    t = re.sub(r'```.*?```', '\n\n', t, flags=re.S)   # a code block is its own (LTR) box
    t = re.sub(r'`[^`]*`', 'X', t)                     # inline code counts as Latin
    t = re.sub(r'\]\([^)]*\)', ']', t)
    t = re.sub(r'https?://\S+', 'X', t)
    out, prev = [], 'blank'
    for ln in t.splitlines():
        if not ln.strip():
            prev = 'blank'
            continue
        kind = 'list' if LIST.match(ln) else ('head' if ln.lstrip().startswith('#') else 'para')
        starts = kind == 'head' or prev == 'blank' or (kind == 'list') != (prev == 'list')
        prev = kind
        if not starts:
            continue
        m = STRONG.search(LIST.sub('', ln))
        if m and LAT.match(m.group(0)):
            out.append(ln.strip()[:40])
    return out


def main():
    data = json.loads(sys.stdin.read() or '{}')
    if data.get('stop_hook_active'):
        return
    rows = []
    with open(data['transcript_path'], encoding='utf-8') as f:
        for line in f:
            try:
                rows.append(json.loads(line))
            except Exception:
                pass
    user, reply = None, []
    for r in rows:
        m = r.get('message') or {}
        if r.get('type') == 'user' and not r.get('isMeta'):
            t, tool = texts(m.get('content'))
            raw = ' '.join(t)
            body = strip(raw).strip()
            if not tool and body and not body.startswith('[SYSTEM NOTIFICATION'):
                reply = []
                if '<cross-session-message' not in raw:   # a peer note is not the user's language
                    user = body
        elif r.get('type') == 'assistant':
            t, _ = texts(m.get('content'))
            if any(x.strip() for x in t):
                reply = t  # last assistant text block wins
    if not user or not reply:
        return
    u = strip(user)
    if len(FA.findall(u)) < 3 or len(FA.findall(u)) < len(LAT.findall(u)):
        return  # the user's last own message was not Persian
    raw = '\n'.join(reply)
    a = strip_count(raw)
    fa, lat = len(FA.findall(a)), len(LAT.findall(a))
    bad = bad_lines(raw)
    if lat > fa or bad:
        why = "Your last reply is not Persian." if lat > fa else (
            "These paragraphs or lists start with a Latin letter, so they show LEFT-aligned: "
            + " | ".join(bad) + ".")
        print(json.dumps({"decision": "block", "reason":
            "The user writes in Persian. " + why + " Rewrite the reply in Persian now, keeping all its content; every reply must show right-aligned "
            "(start each paragraph and each list with a Persian word, before any name or term, "
            "e.g. «سشن Model Trainer ...», «مدل r2 ...»). Do not apologise; just give the corrected answer."},
            ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except Exception:
        pass

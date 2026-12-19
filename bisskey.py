import json
import os
import re
import sys
import time

import requests
from playwright.sync_api import sync_playwright

URL = "https://live-feed.net/"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

EMOJI_RE = re.compile(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")

# 16 خانة hex (8 بايت) - مسموح فواصل (مسافة / : / -) أو من غير فواصل خالص
_KEY = r"(?<![0-9A-Fa-f])((?:[0-9A-Fa-f]{2}[ \t:\-]?){7}[0-9A-Fa-f]{2})(?![0-9A-Fa-f])"
_KEY_ML = r"(?<![0-9A-Fa-f])((?:[0-9A-Fa-f]{2}[\s:\-]{0,3}){7}[0-9A-Fa-f]{2})(?![0-9A-Fa-f])"
KEY_LABELED_RE = re.compile(r"(?:CW|BISS|KEY)[\s:\-]*" + _KEY_ML, re.IGNORECASE)
KEY_ML_RE = re.compile(_KEY_ML)
KEY_VALUE_RE = re.compile(r"\s*((?:[0-9A-Fa-f]{2}[\s:\-]?){7}[0-9A-Fa-f]{2})\s*")
KEY_ANY_RE = re.compile(_KEY)
KEY_ATTR_RE = re.compile(
    r"""(?:value|data-[\w-]+|content|title|aria-label)\s*=\s*["']\s*(?:CW[\s:\-]*)?"""
    r"""((?:[0-9A-Fa-f]{2}[ :\-]?){7}[0-9A-Fa-f]{2})\s*["']""",
    re.IGNORECASE,
)
FREQ_RE = re.compile(r"(\d{4,5})\s*([VHLR])\s*(\d{3,5})(?!\d)", re.IGNORECASE)
FREQ_TP_RE = re.compile(r"TP[\s:]*(\d{4,5})\s*([VHLR])\s*(\d{3,5})(?!\d)", re.IGNORECASE)
SAT_VALUE_RE = re.compile(r"Satellite[ \t:]*\n?\s*([^\n]+)", re.IGNORECASE)
SERVICES_RE = re.compile(r"Services\s*(\d+)\s*/\s*(\d+)", re.IGNORECASE)
LABELS = {
    "cw", "tp", "satellite", "video", "bitrate", "last seen", "services",
    "on air", "offline", "details", "close", "audio", "status",
}


def format_key(raw_key):
    clean = re.sub(r"[^0-9A-Fa-f]", "", raw_key).upper()
    return " ".join(clean[i:i + 2] for i in range(0, len(clean), 2))


def _clean(s):
    s = EMOJI_RE.sub("", s or "").replace("\xa0", " ")
    return re.sub(r"[ \t]{2,}", " ", s).strip()


# ----------------------------------------------------------------------
# قراءة بيانات النافذة (Modal)
# ----------------------------------------------------------------------
def extract_key(inner_text, text_content, html):
    """بيدوّر على الشفرة بأكتر من طريقة، من الأدق للأوسع."""
    for src in (inner_text, text_content):
        m = KEY_LABELED_RE.search(src or "")
        if m:
            return format_key(m.group(1))
    # سطر كله شفرة
    for line in (inner_text or "").splitlines():
        line = line.strip()
        m = KEY_ANY_RE.fullmatch(line)
        if m and re.search(r"[A-Fa-f]", line):
            return format_key(m.group(1))
    # الشفرة جوه attribute (زرار نسخ / input readonly ...)
    m = KEY_ATTR_RE.search(html or "")
    if m:
        return format_key(m.group(1))
    # آخر محاولة: أي 16 خانة hex في نص النافذة (لازم يكون فيها حرف A-F)، حتى لو على أسطر منفصلة
    cands = {format_key(m.group(1)) for m in KEY_ML_RE.finditer(inner_text or "")
             if re.search(r"[A-Fa-f]", m.group(1))}
    if len(cands) == 1:
        return cands.pop()
    return None


def parse_modal(inner_text, text_content, html, title_hint=""):
    key = extract_key(inner_text, text_content, html)
    if not key:
        return None

    text = inner_text or ""

    m = FREQ_TP_RE.search(text) or FREQ_RE.search(text)
    freq = f"{m.group(1)} {m.group(2).upper()} {m.group(3)}" if m else "N/A"

    sat = "Unknown"
    m = SAT_VALUE_RE.search(text)
    if m:
        cand = _clean(m.group(1))
        if cand and cand.lower() not in LABELS:
            sat = cand

    ch_id = _clean(title_hint)
    if not ch_id or ch_id.lower() in LABELS:
        ch_id = ""
        lines = [_clean(l) for l in text.splitlines()]
        lines = [l for l in lines if l]
        for i, l in enumerate(lines):
            if l.lower() == "satellite" or l.lower().startswith("satellite "):
                for k in range(i - 1, max(i - 6, -1), -1):
                    c = lines[k]
                    if c.lower() in LABELS or re.fullmatch(r"\d+(\s*/\s*\d+)?", c):
                        continue
                    ch_id = c
                    break
                break

    return {"satellite": sat, "frequency": freq, "id": ch_id or "N/A", "key": key}


# ----------------------------------------------------------------------
# JavaScript المساعد
# ----------------------------------------------------------------------
FIND_DETAILS_JS = r"""
() => {
  document.querySelectorAll('[data-detidx]').forEach(el => el.removeAttribute('data-detidx'));
  const all = [...document.querySelectorAll('button, a, div, span, [role="button"]')];
  const matches = all.filter(el => {
    const txt = (el.innerText || '').trim();
    if (!/^Details(\s*[›>•\-–—»]+)?$/i.test(txt)) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.width < 300 && r.height < 120;
  });
  const leaf = matches.filter(el => !matches.some(o => o !== el && el.contains(o)));
  leaf.forEach((el, idx) => el.setAttribute('data-detidx', String(idx)));
  return leaf.length;
}
"""

# بيحدد النافذة المفتوحة ويعلّم عليها data-lfmodal (ويرجّع true لو لقيها)
MODAL_JS = r"""
() => {
  document.querySelectorAll('[data-lfmodal]').forEach(e => e.removeAttribute('data-lfmodal'));
  const looksRight = t => /Satellite/i.test(t) && /TP|Services|Close/i.test(t);
  let root = null;
  for (const d of document.querySelectorAll('[role="dialog"], [aria-modal="true"], dialog[open]')) {
    if (looksRight(d.innerText || '')) { root = d; break; }
  }
  if (!root) {
    const leaves = [...document.querySelectorAll('body *')].filter(
      e => e.children.length === 0 && /^Satellite$/i.test((e.textContent || '').trim()));
    for (const leaf of leaves) {
      let el = leaf.parentElement;
      while (el && el !== document.body) {
        const t = el.innerText || '';
        if (/Close/.test(t) && /TP/.test(t)) { root = el; break; }
        el = el.parentElement;
      }
      if (root) break;
    }
  }
  if (!root) return false;
  root.setAttribute('data-lfmodal', '1');
  return true;
}
"""

MODAL_DATA_JS = r"""
el => {
  const h = el.querySelector('h1, h2, h3, h4');
  return {
    inner: el.innerText || '',
    content: el.textContent || '',
    html: el.outerHTML || '',
    title: h ? (h.innerText || '').trim() : '',
  };
}
"""

# بيعلّم على زرار الخدمة رقم n جوه النافذة بس (مش في الصفحة اللي ورا)
MARK_SVC_JS = r"""
(n) => {
  document.querySelectorAll('[data-lfsvc]').forEach(e => e.removeAttribute('data-lfsvc'));
  const root = document.querySelector('[data-lfmodal]');
  if (!root) return false;
  const c = [...root.querySelectorAll('button, a, div, span, [role="button"]')].filter(el => {
    if ((el.innerText || '').trim() !== String(n)) return false;
    const r = el.getBoundingClientRect();
    return r.width >= 16 && r.width <= 130 && r.height >= 16 && r.height <= 130;
  });
  if (!c.length) return false;
  const leaf = c.filter(el => !c.some(o => o !== el && el.contains(o)));
  (leaf[0] || c[0]).setAttribute('data-lfsvc', '1');
  return true;
}
"""


# ----------------------------------------------------------------------
# التحكم في الصفحة
# ----------------------------------------------------------------------
def _wait_modal(page, timeout_ms=3500):
    waited = 0
    while waited <= timeout_ms:
        try:
            if page.evaluate(MODAL_JS):
                return True
        except Exception:
            pass
        page.wait_for_timeout(250)
        waited += 250
    return False


def _modal_closed(page, timeout_ms=2000):
    waited = 0
    while waited <= timeout_ms:
        try:
            if not page.evaluate(MODAL_JS):
                return True
        except Exception:
            return True
        page.wait_for_timeout(200)
        waited += 200
    return False


def _open_card(page, idx):
    """يفتح كارت رقم idx. بيجرّب أكتر من طريقة ضغط، وبيتأكد إن النافذة ظهرت فعلاً."""
    btn = page.locator(f'[data-detidx="{idx}"]').first
    if not btn.count():
        return False
    try:
        btn.scroll_into_view_if_needed(timeout=4000)
    except Exception:
        pass

    attempts = [
        lambda: btn.click(timeout=3000),
        lambda: btn.click(timeout=3000, force=True),
        lambda: btn.evaluate("e => e.click()"),
        lambda: btn.evaluate(
            "e => { const c = e.closest('article, li, [class*=card], [class*=Card]')"
            " || e.parentElement.parentElement; c.click(); }"
        ),
    ]
    for attempt in attempts:
        try:
            attempt()
        except Exception:
            pass
        if _wait_modal(page):
            return True
    return False


def _close_modal(page):
    for _ in range(3):
        if _modal_closed(page, 300):
            return
        try:
            loc = page.locator("[data-lfmodal]").get_by_text("Close", exact=True).first
            if loc.count():
                loc.click(timeout=1500, force=True)
        except Exception:
            pass
        if _modal_closed(page, 1200):
            return
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        if _modal_closed(page, 1200):
            return
    try:
        page.mouse.click(5, 5)  # الضغط على الخلفية المعتمة
    except Exception:
        pass


SCROLL_MODAL_JS = r"""
() => {
  const root = document.querySelector('[data-lfmodal]');
  if (!root) return;
  [root, ...root.querySelectorAll('*')].forEach(e => {
    if (e.scrollHeight > e.clientHeight + 5) e.scrollTop = e.scrollHeight;
  });
}
"""

REVEAL_JS = r"""
() => {
  const root = document.querySelector('[data-lfmodal]');
  if (!root) return 0;
  let n = 0;
  root.querySelectorAll('button, [role="button"], a').forEach(b => {
    const t = (b.innerText || b.getAttribute('aria-label') || '').trim();
    if (/^(show|reveal|view|unlock|display)\b/i.test(t) || /show (key|cw)/i.test(t)) { b.click(); n++; }
  });
  return n;
}
"""


def _read_modal(page):
    loc = page.locator("[data-lfmodal]").first
    return loc.evaluate(MODAL_DATA_JS)


def _read_modal_wait(page, timeout_ms=5000):
    """يقرأ النافذة ويستنى لحد ما الشفرة تظهر (لو بتتحمّل متأخر أو محتاجة scroll / زرار Show)."""
    waited = 0
    revealed = False
    data, item = None, None
    while True:
        try:
            page.evaluate(SCROLL_MODAL_JS)
        except Exception:
            pass
        data = _read_modal(page)
        item = parse_modal(data["inner"], data["content"], data["html"], data["title"])
        if item or waited >= timeout_ms:
            return data, item
        if not revealed and waited >= 1000:
            revealed = True
            try:
                if page.evaluate(REVEAL_JS):
                    page.wait_for_timeout(400)
            except Exception:
                pass
        page.wait_for_timeout(300)
        waited += 300


def _save_debug(debug_dir, name, data):
    if not debug_dir:
        return
    os.makedirs(debug_dir, exist_ok=True)
    with open(os.path.join(debug_dir, name), "w", encoding="utf-8") as f:
        f.write(data)


# ----------------------------------------------------------------------
# خطة بديلة: لو الصفحة بتجيب البيانات من API (JSON) نقرأ الشفرة منه
# ----------------------------------------------------------------------
def _field(chain, name_re, want=(str, int, float)):
    for d in chain:                      # الأقرب للشفرة الأول
        for k, v in d.items():
            if re.search(name_re, k, re.IGNORECASE) and isinstance(v, want) and not isinstance(v, bool):
                if str(v).strip():
                    return str(v).strip()
    return None


def _items_from_json(obj, chain=None, out=None):
    chain = chain or []
    out = [] if out is None else out
    if isinstance(obj, dict):
        here = [obj] + chain
        for k, v in obj.items():
            if isinstance(v, str) and re.search(r"cw|key|biss", k, re.IGNORECASE):
                m = KEY_VALUE_RE.fullmatch(v)
                if m:
                    freq = _field(here, r"^(freq|frequency|tp|transponder)")
                    fm = FREQ_RE.search(freq or "")
                    if fm:
                        freq = f"{fm.group(1)} {fm.group(2).upper()} {fm.group(3)}"
                    else:
                        pol = _field(here, r"^pol")
                        sr = _field(here, r"^(sr|symbol)")
                        freq = " ".join(x for x in (freq, (pol or "").upper(), sr) if x) or "N/A"
                    out.append({
                        "satellite": _field(here, r"sat", (str,)) or "Unknown",
                        "frequency": freq,
                        "id": _field(here, r"^(name|title|service|label|id)$", (str,)) or "N/A",
                        "key": format_key(m.group(1)),
                    })
        for v in obj.values():
            if isinstance(v, (dict, list)):
                _items_from_json(v, here, out)
    elif isinstance(obj, list):
        for v in obj:
            _items_from_json(v, chain, out)
    return out



def gh_note(title, msg, limit=1800):
    """بيكتب رسالة تشخيص تظهر في صفحة الـ run (Annotations) على GitHub Actions."""
    msg = re.sub(r"\s*\n\s*", " ⏎ ", str(msg)).strip()[:limit]
    msg = msg.replace("%", "%25").replace("\r", "").replace("\n", "%0A")
    print(f"::warning title={title}::{msg}")


def _html_around_cw(html, width=700):
    i = (html or "").find("CW")
    if i < 0:
        return "مفيش كلمة CW خالص في HTML النافذة"
    return html[max(0, i - 150): i + width]


def _launch(p):
    args = ["--disable-blink-features=AutomationControlled", "--no-sandbox"]
    try:  # الـ headless الجديد (أقل عرضة لإن الموقع يكتشفه)
        return p.chromium.launch(headless=True, channel="chromium", args=args)
    except Exception:
        return p.chromium.launch(headless=True, args=args)


def _excerpt(text, n=25):
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    return "\n".join("      | " + l[:120] for l in lines[:n])


def scrape(debug_dir=None):
    """يرجّع list من dicts: satellite / frequency / id / key. (من غير تكرار)"""
    feeds = []

    def add(item):
        if item and item not in feeds:
            feeds.append(item)
            return 1
        return 0

    with sync_playwright() as p:
        browser = _launch(p)
        ctx = browser.new_context(
            viewport={"width": 1400, "height": 900}, user_agent=UA, locale="en-US"
        )
        ctx.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
        page = ctx.new_page()

        net_log, api_json = [], []

        def on_response(resp):
            try:
                if resp.request.resource_type not in ("xhr", "fetch"):
                    return
                net_log.append(f"{resp.status} {resp.url}")
                body = resp.text()
                if body.lstrip()[:1] in ("{", "[") and len(body) < 5_000_000:
                    api_json.append((resp.url, json.loads(body)))
            except Exception:
                pass

        page.on("response", on_response)

        page.goto(URL, wait_until="domcontentloaded", timeout=90000)
        try:
            page.wait_for_function(
                "() => /Details/i.test(document.body.innerText)", timeout=60000
            )
        except Exception:
            print("تحذير: زر Details ما ظهرش خلال 60 ثانية (الموقع ممكن يكون حاجب السيرفر)")
        page.wait_for_timeout(2000)

        # تمرير للأسفل عشان أي أقسام بتتحمّل بالتدريج
        for _ in range(4):
            page.mouse.wheel(0, 4000)
            page.wait_for_timeout(500)
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(500)

        total = page.evaluate(FIND_DETAILS_JS)
        print(f"لقيت {total} كارت")
        if debug_dir:
            _save_debug(debug_dir, "page.html", page.content())
            page.screenshot(path=os.path.join(debug_dir, "page.png"))

        failed_saved = 0
        opened_fail = 0
        no_key = 0
        diag_first = False
        for idx in range(total):
            try:
                _close_modal(page)
                page.evaluate(FIND_DETAILS_JS)
                if not _open_card(page, idx):
                    opened_fail += 1
                    print(f"  كارت {idx + 1}/{total}: النافذة ما اتفتحتش")
                    if debug_dir and failed_saved < 2:
                        failed_saved += 1
                        _save_debug(debug_dir, f"not_opened_{idx + 1}.html", page.content())
                        page.screenshot(path=os.path.join(debug_dir, f"not_opened_{idx + 1}.png"))
                    continue

                added = 0
                data, item = _read_modal_wait(page, 5000)
                if debug_dir and idx == 0:
                    _save_debug(debug_dir, "modal_first.html", data["html"])
                    _save_debug(debug_dir, "modal_first.txt", data["inner"])
                    page.screenshot(path=os.path.join(debug_dir, "modal_first.png"))

                added += add(item)
                if not diag_first:
                    diag_first = True
                    gh_note("DIAG modal text", _excerpt(data["inner"], 60).replace("      | ", ""))
                    gh_note("DIAG modal html around CW", _html_around_cw(data["html"]))
                if not item:
                    no_key += 1
                    if no_key == 1:
                        print("  النافذة اتفتحت بس ما لقيتش فيها شفرة. ده اللي مكتوب فيها:")
                        print(_excerpt(data["inner"]))
                    if debug_dir and failed_saved < 2:
                        failed_saved += 1
                        _save_debug(debug_dir, f"no_key_{idx + 1}.txt", data["inner"])
                        _save_debug(debug_dir, f"no_key_{idx + 1}.html", data["html"])

                m = SERVICES_RE.search(data["inner"])
                n_services = min(int(m.group(2)), 16) if m else 1
                for s_num in range(2, n_services + 1):
                    if not page.evaluate(MARK_SVC_JS, s_num):
                        break
                    try:
                        page.locator("[data-lfsvc]").first.click(timeout=2500, force=True)
                    except Exception:
                        break
                    try:
                        page.wait_for_function(
                            "(n) => { const r = document.querySelector('[data-lfmodal]');"
                            " return r && new RegExp('Services\\\\s*' + n + '\\\\s*/').test(r.innerText); }",
                            arg=s_num, timeout=3000,
                        )
                    except Exception:
                        page.wait_for_timeout(700)
                    page.wait_for_timeout(250)
                    page.evaluate(MODAL_JS)
                    _, it2 = _read_modal_wait(page, 3000)
                    added += add(it2)

                print(f"  كارت {idx + 1}/{total}: +{added}")
                _close_modal(page)
            except Exception as e:
                print(f"  كارت {idx + 1}/{total}: فشل ({str(e)[:100]})")
                _close_modal(page)

        # خطة بديلة: الشفرات من استجابات الـ API (JSON) لو الصفحة ما فيهاش شفرات
        if not feeds and api_json:
            for url, obj in api_json:
                for it in _items_from_json(obj):
                    add(it)
            if feeds:
                print(f"الشفرات اتقرت من الـ API بدل الصفحة: {len(feeds)}")

        # تشخيص: الصفحة نفسها + زرار Settings + الطلبات
        try:
            body_before = page.evaluate("document.body.innerText")
            gh_note("DIAG summary",
                    f"title={page.title()!r} cards={total} not_opened={opened_fail} "
                    f"no_key={no_key} feeds={len(feeds)} xhr={len(net_log)} | page: {body_before[:350]}")
            _close_modal(page)
            s = page.get_by_text("Settings", exact=True).first
            if s.count():
                s.click(timeout=3000, force=True)
                page.wait_for_timeout(800)
                body_after = page.evaluate("document.body.innerText")
                old_lines = set(body_before.splitlines())
                new_lines = [l.strip() for l in body_after.splitlines() if l.strip() and l not in old_lines]
                gh_note("DIAG settings", "\n".join(new_lines[:50]) or "(مفيش نص جديد بعد الضغط على Settings)")
                if debug_dir:
                    page.screenshot(path=os.path.join(debug_dir, "settings.png"))
            gh_note("DIAG requests", "\n".join(net_log[:15]) or "(مفيش طلبات xhr/fetch)")
        except Exception as e:
            gh_note("DIAG error", str(e)[:300])

        if debug_dir:
            _save_debug(debug_dir, "requests.txt", "\n".join(net_log))
            for i, (url, obj) in enumerate(api_json[:12]):
                _save_debug(debug_dir, f"api_{i}.json",
                            json.dumps({"url": url, "data": obj}, ensure_ascii=False)[:400000])
            _save_debug(debug_dir, "summary.json", json.dumps(
                {"cards": total, "not_opened": opened_fail, "no_key": no_key,
                 "feeds": len(feeds)}, indent=2))
        browser.close()

    return feeds

# ======================================================================
# السكربت نفسه
# ======================================================================
# الإعدادات من Secrets
TOKEN = os.getenv("BOT_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")

DB_FILE = "last_keys_list.txt"
JSON_FILE = "for me.json"
DEBUG_DIR = os.path.join("debug", "forme")  # بيتحط في .gitignore ومش بيتعمله commit


def load_seen():
    """الفيدات اللي اتبعتت قبل كده. كل سطر: الشفرة|التردد|الـ ID."""
    if not os.path.exists(DB_FILE):
        return set()
    with open(DB_FILE, "r", encoding="utf-8") as f:
        return {line.strip() for line in f if "|" in line}


def item_id(it):
    """هوية الفيد = الشفرة + التردد + الـ ID، عشان القنوات اللي بتشارك نفس الشفرة ماتضيعش."""
    raw = re.sub(r"\s+", "", it["key"]).upper()
    return f"{raw}|{it['frequency']}|{it['id']}"


def update_json_file(new_data_list):
    current_data = []
    if os.path.exists(JSON_FILE):
        try:
            with open(JSON_FILE, "r", encoding="utf-8") as f:
                current_data = json.load(f)
        except Exception:
            current_data = []
    updated_data = (new_data_list + current_data)[:100]
    with open(JSON_FILE, "w", encoding="utf-8") as f:
        json.dump(updated_data, f, ensure_ascii=False, indent=4)


def get_feeds(debug=False):
    try:
        feeds = scrape(DEBUG_DIR if debug else None)
    except Exception as e:
        print(f"[live-feed] خطأ: {e}")
        return [], [], []

    seen = load_seen()
    messages, json_entries, new_keys = [], [], []
    for it in feeds:
        raw_key = re.sub(r"\s+", "", it["key"]).upper()
        ident = item_id(it)
        if len(raw_key) == 16 and ident not in seen and ident not in new_keys:
            new_keys.append(ident)
            messages.append(
                f"📡 Sat: {it['satellite']}\n📶 Freq: {it['frequency']}\n"
                f"🆔 Id: {it['id']}\n🔑 CW: {it['key']}"
            )
            json_entries.append(it)
    print(f"[live-feed] {len(feeds)} فيد، الجديد: {len(json_entries)}")
    if not feeds:
        print("::warning::Forme: ما لقيتش أي شفرة من live-feed.net")
    return messages, json_entries, new_keys


def send_telegram(messages):
    if not (TOKEN and CHAT_ID):
        print("BOT_TOKEN/CHAT_ID مش موجودين، مفيش إرسال لتلجرام")
        return
    for m in messages:
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                data={"chat_id": CHAT_ID, "text": m},
                timeout=30,
            )
            if r.status_code != 200:
                print(f"تلجرام رجّع {r.status_code}: {r.text[:120]}")
        except Exception as e:
            print(f"تلجرام: خطأ في الإرسال ({e})")
        time.sleep(1)  # تأخير لتفادي حظر التلجرام


if __name__ == "__main__":
    messages, json_entries, new_keys = get_feeds(debug=True)
    print(f"إجمالي الشفرات الجديدة: {len(new_keys)}")

    if new_keys:
        with open(DB_FILE, "a", encoding="utf-8") as f:
            for k in new_keys:
                f.write(k + "\n")
        update_json_file(json_entries)
        send_telegram(messages)

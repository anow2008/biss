import json
import os
import re
import sys
import cloudscraper
from bs4 import BeautifulSoup

URL = "https://live-feed.net/"
OUT_FILE = "bisskeys.json"

EMOJI_RE = re.compile(r'[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]')
FREQ_LINE = re.compile(r'^(?:TP\s*)?(\d{4,5})\s*([VHLR])\s*(\d{3,5})$', re.IGNORECASE)
# يدعم 7 بايت (مثل الصورة: D8 94 67 D3 92 39 82 4D = 8 بايت) أو 6-16 بايت مفصولة بمسافات/: /-
KEY_LINE = re.compile(
    r'^(?:CW\s*[:\-]?\s*)?((?:[0-9A-Fa-f]{2}[\s:\-]){5,15}[0-9A-Fa-f]{2})$'
)
KEY_INLINE_RE = re.compile(
    r'\bCW\s*[:\-]?\s*((?:[0-9A-Fa-f]{2}[\s:\-]){5,15}[0-9A-Fa-f]{2})',
    re.IGNORECASE
)
SAT_LINE = re.compile(r'[\d.]+\s*°?\s*[EW](?:\s*[·•\-–|@]\s*.+)?$', re.IGNORECASE)
BITRATE_RE = re.compile(r'\bM(?:bit|B)/s\b', re.IGNORECASE)
SVC_COUNTER_RE = re.compile(r'\b(\d+)\s*/\s*(\d+)\b')
FIELD_LABEL_RE = re.compile(
    r'^(CW|TP|Satellite|Video|Bitrate|Last seen|Services|On air|Offline|Details|Close)$',
    re.IGNORECASE
)


def format_key(raw_key):
    clean = re.sub(r'[^0-9A-Fa-f]', '', raw_key).upper()
    return " ".join(clean[i:i + 2] for i in range(0, len(clean), 2))


def _clean_line(s):
    s = EMOJI_RE.sub('', s or '').strip()
    return re.sub(r'\s{2,}', ' ', s)


def _normalize_lines_with_cw(text):
    raw_lines = [_clean_line(l) for l in (text or "").splitlines()]
    raw_lines = [l for l in raw_lines if l]
    out = []
    i = 0
    while i < len(raw_lines):
        cur = raw_lines[i]
        # لو سطر CW لوحده والشفرة في السطر اللي بعده
        if re.fullmatch(r'CW\s*[:\-]?', cur, flags=re.IGNORECASE) and i + 1 < len(raw_lines):
            nxt = raw_lines[i + 1]
            if KEY_LINE.match(nxt):
                out.append(f"CW {nxt}")
                i += 2
                continue
        # لو CW والشفرة جايين في نفس السطر مع كلام زيادة
        m_inline = KEY_INLINE_RE.search(cur)
        if m_inline and not KEY_LINE.match(cur):
            out.append(f"CW {m_inline.group(1)}")
        out.append(cur)
        i += 1
    return out


def parse_text(text, strict_bitrate=True, svc_hint=None):
    lines = _normalize_lines_with_cw(text)
    items = []

    svc_counter = None
    for l in lines:
        mc = SVC_COUNTER_RE.search(l)
        if mc:
            svc_counter = f"{mc.group(1)}/{mc.group(2)}"
            break

    for i, line in enumerate(lines):
        m = KEY_LINE.match(line)
        if not m:
            continue

        ch_id = None
        freq = None
        sat = None
        freq_idx = None

        for j in range(i - 1, max(i - 30, -1), -1):
            cur = lines[j]
            if freq is None:
                fm = FREQ_LINE.match(cur)
                if fm:
                    freq = f"{fm.group(1)} {fm.group(2).upper()} {fm.group(3)}"
                    freq_idx = j
                    continue
            if freq is not None and sat is None and SAT_LINE.search(cur):
                sat = re.sub(r'^Satellite\s*', '', cur, flags=re.IGNORECASE).strip()
                for k in range(j - 1, max(j - 6, -1), -1):
                    cand = lines[k]
                    if not FIELD_LABEL_RE.match(cand) and not re.match(r'^\d+\s*/\s*\d+$', cand):
                        ch_id = cand
                        break
                break

        if not freq or freq_idx is None:
            continue

        if strict_bitrate:
            if not any(BITRATE_RE.search(lines[x]) for x in range(freq_idx, min(i + 8, len(lines)))):
                continue

        if not ch_id:
            for k in range(i - 1, max(i - 10, -1), -1):
                cand = lines[k]
                if (
                    not FIELD_LABEL_RE.match(cand)
                    and not SAT_LINE.search(cand)
                    and not FREQ_LINE.match(cand)
                    and not re.match(r'^\d+\s*/\s*\d+$', cand)
                ):
                    ch_id = cand
                    break

        key_fmt = format_key(m.group(1))
        hex_len = len(key_fmt.replace(" ", ""))
        if hex_len < 12 or hex_len > 32 or hex_len % 2 != 0:
            continue

        item = {
            "satellite": sat or "Unknown",
            "frequency": freq,
            "id": ch_id or "N/A",
            "key": key_fmt,
        }
        svc_num = svc_hint or (svc_counter.split("/")[0] if svc_counter else None)
        if svc_num:
            item["service"] = str(svc_num)
        items.append(item)

    return items


def add_unique(target, new_items):
    for it in new_items:
        if it not in target:
            target.append(it)


def scrape_static():
    scraper = cloudscraper.create_scraper(
        browser={'browser': 'chrome', 'platform': 'windows', 'desktop': True})
    r = scraper.get(URL, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"فشل الوصول للموقع: {r.status_code}")
    soup = BeautifulSoup(r.text, 'html.parser')
    text = soup.get_text(separator="\n")
    with open("debug_page.txt", "w", encoding="utf-8") as f:
        f.write(text)
    parsed = parse_text(text, strict_bitrate=True)
    return parsed if parsed else parse_text(text, strict_bitrate=False)


FIND_DETAILS_JS = r"""
() => {
  document.querySelectorAll('[data-detidx]').forEach(el => el.removeAttribute('data-detidx'));
  const all = [...document.querySelectorAll('button, a, div, span')];
  const matches = all.filter(el => {
    const txt = (el.innerText || '').trim();
    if (!/^Details(\s*[›>•\-–—>]+)?$/i.test(txt)) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.width < 250 && r.height < 100;
  });
  const leaf = matches.filter(el => !matches.some(other => other !== el && el.contains(other)));
  leaf.forEach((el, idx) => el.setAttribute('data-detidx', String(idx)));
  return leaf.length;
}
"""

GET_SVC_COUNT_JS = r"""
() => {
  const m = (document.body.innerText || '').match(/\b(\d+)\s*\/\s*(\d+)\b/);
  return m ? parseInt(m[2], 10) : 0;
}
"""

CLICK_SVC_BTN_JS = r"""
(numStr) => {
  const targets = [...document.querySelectorAll('button, a, div, span')].filter(el => {
    const t = (el.innerText || '').trim();
    if (t !== numStr) return false;
    const r = el.getBoundingClientRect();
    return r.width >= 16 && r.width <= 120 && r.height >= 16 && r.height <= 120 && !el.querySelector('button');
  });
  if (!targets.length) return false;
  const cx = window.innerWidth / 2;
  const cy = window.innerHeight / 2;
  targets.sort((a, b) => {
    const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
    const da = Math.hypot((ra.left + ra.right) / 2 - cx, (ra.top + ra.bottom) / 2 - cy);
    const db = Math.hypot((rb.left + rb.right) / 2 - cx, (rb.top + rb.bottom) / 2 - cy);
    return da - db;
  });
  const leaf = targets.filter(el => !targets.some(o => o !== el && el.contains(o)));
  const el = leaf[0] || targets[0];
  el.scrollIntoView({block: 'center', inline: 'nearest'});
  el.click();
  return true;
}
"""


def _close_modal(page):
    for sel in ['button:has-text("Close")', 'text="Close"']:
        try:
            loc = page.locator(sel).first
            if loc.count() and loc.is_visible():
                loc.click(timeout=1500, force=True)
                page.wait_for_timeout(250)
                return
        except Exception:
            pass
    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)
    except Exception:
        pass


def scrape_browser(debug=False):
    from playwright.sync_api import sync_playwright
    feeds = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        requests_log = []
        page.on("response", lambda resp: requests_log.append(
            f"{resp.request.resource_type} {resp.status} {resp.url}")
            if resp.request.resource_type in ("xhr", "fetch") else None)
        page.on("websocket", lambda ws: requests_log.append(f"websocket {ws.url}"))

        page.goto(URL, wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(4500)

        body_initial = page.inner_text("body")
        if debug:
            raw = page.content()
            with open("debug_page.html", "w", encoding="utf-8") as f:
                f.write(raw)
            with open("debug_page.txt", "w", encoding="utf-8") as f:
                f.write(body_initial)
            hexkeys = set(re.findall(r'\b[0-9A-Fa-f]{14,32}\b', raw))
            print(f"[debug] HTML الخام فيه {len(hexkeys)} شفرة hex مختلفة")

        add_unique(feeds, parse_text(body_initial, strict_bitrate=True))
        print(f"قبل فتح الكروت: {len(feeds)} نتيجة")

        total_cards = page.evaluate(FIND_DETAILS_JS)
        print(f"لقيت {total_cards} زر Details")

        for idx in range(total_cards):
            try:
                _close_modal(page)
                page.evaluate(FIND_DETAILS_JS)
                btn = page.locator(f'[data-detidx="{idx}"]').first
                if not btn.count():
                    continue
                btn.scroll_into_view_if_needed(timeout=4000)
                btn.click(timeout=3000, force=True)
                page.wait_for_timeout(900)

                body_txt = page.inner_text("body")
                if idx == 0:
                    with open("debug_modal.txt", "w", encoding="utf-8") as df:
                        df.write(body_txt)

                before_card = len(feeds)
                svc_total = page.evaluate(GET_SVC_COUNT_JS)
                max_svc = max(svc_total, 8)

                add_unique(feeds, parse_text(body_txt, strict_bitrate=True, svc_hint="1"))

                for s_num in range(2, max_svc + 1):
                    clicked = page.evaluate(CLICK_SVC_BTN_JS, str(s_num))
                    if not clicked:
                        break
                    prev_txt = body_txt
                    for _ in range(6):
                        page.wait_for_timeout(250)
                        body_txt = page.inner_text("body")
                        if body_txt != prev_txt:
                            break
                    if idx == 0:
                        with open(f"debug_modal_svc{s_num}.txt", "w", encoding="utf-8") as df:
                            df.write(body_txt)
                    add_unique(feeds, parse_text(body_txt, strict_bitrate=True, svc_hint=str(s_num)))

                print(f"  كارت {idx + 1}/{total_cards} (خدمات: {svc_total or '?'}): +{len(feeds) - before_card}")
                _close_modal(page)
            except Exception as e:
                print(f"  كارت {idx + 1}/{total_cards}: فشل ({str(e)[:100]})")
                _close_modal(page)

        if not feeds and body_initial:
            relaxed = parse_text(body_initial, strict_bitrate=False)
            add_unique(feeds, relaxed)
            print(f"[fallback] parse_text بدون شرط bitrate رجّع: {len(feeds)}")

        browser.close()
        if debug:
            with open("debug_requests.txt", "w", encoding="utf-8") as f:
                f.write("\n".join(requests_log))
            print(f"اتحفظ debug_requests.txt ({len(requests_log)} طلب)")
    return feeds


def load_existing_json(path):
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def merge_feeds(new_feeds, old_feeds, limit=250):
    merged = []
    seen = set()
    for it in (new_feeds + old_feeds):
        if not isinstance(it, dict):
            continue
        ident = (
            re.sub(r'\s+', '', str(it.get("key", ""))).upper(),
            str(it.get("frequency", "")).strip(),
            str(it.get("id", "")).strip(),
            str(it.get("service", "")).strip(),
        )
        if ident in seen:
            continue
        seen.add(ident)
        merged.append(it)
        if len(merged) >= limit:
            break
    return merged


class _Tee:
    def __init__(self, *streams):
        self.streams = streams

    def write(self, data):
        for st in self.streams:
            st.write(data)
            st.flush()

    def flush(self):
        for st in self.streams:
            st.flush()


def main():
    log_fh = open("run_log_bisskey.txt", "w", encoding="utf-8")
    sys.stdout = _Tee(sys.__stdout__, log_fh)
    static_only = "--static" in sys.argv
    debug = "--debug" in sys.argv
    feeds = []
    try:
        if static_only:
            print("[الوضع العادي] قراءة ثابتة")
            feeds = scrape_static()
        else:
            try:
                feeds = scrape_browser(debug)
            except Exception as e:
                print(f"تحذير: المتصفح فشل ({e}) -> تجربة الوضع الثابت")
                try:
                    feeds = scrape_static()
                except Exception as se:
                    print(f"فشل الوضع الثابت أيضاً: {se}")
    finally:
        existing = load_existing_json(OUT_FILE)
        if feeds:
            final_data = merge_feeds(feeds, existing)
            with open(OUT_FILE, "w", encoding="utf-8") as f:
                json.dump(final_data, f, ensure_ascii=False, indent=4)
            print(f"تم بنجاح! الجديد: {len(feeds)} | الإجمالي في {OUT_FILE}: {len(final_data)}")
        else:
            print(f"لم يتم العثور على شفرات جديدة؛ الإبقاء على {OUT_FILE} ({len(existing)} عنصر)")
        sys.stdout = sys.__stdout__
        log_fh.close()


if __name__ == "__main__":
    main()

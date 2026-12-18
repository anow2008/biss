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
KEY_LINE = re.compile(
    r'^(?:CW\s*[:\-]?\s*)?([0-9A-Fa-f]{2}(?:[\s:\-]+[0-9A-Fa-f]{2}){5,15})$',
    re.IGNORECASE
)
SAT_LINE = re.compile(r'[\d.]+\s*°?\s*[EW](?:\s*[·•\-–|@]\s*.+)?$', re.IGNORECASE)
BITRATE_RE = re.compile(r'\bM(?:bit|B)/s\b', re.IGNORECASE)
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


def parse_text(text):
    raw_lines = [_clean_line(l) for l in (text or "").splitlines()]
    raw_lines = [l for l in raw_lines if l]

    lines = []
    idx = 0
    while idx < len(raw_lines):
        cur = raw_lines[idx]
        if re.fullmatch(r'CW\s*[:\-]?', cur, flags=re.IGNORECASE) and idx + 1 < len(raw_lines):
            nxt = raw_lines[idx + 1]
            if KEY_LINE.match(nxt):
                lines.append(f"CW {nxt}")
                idx += 2
                continue
        lines.append(cur)
        idx += 1

    items = []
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

        if not any(BITRATE_RE.search(lines[x]) for x in range(freq_idx, min(i + 8, len(lines)))):
            continue

        if not ch_id:
            for k in range(i - 1, max(i - 10, -1), -1):
                cand = lines[k]
                if not FIELD_LABEL_RE.match(cand) and not SAT_LINE.search(cand) and not FREQ_LINE.match(cand):
                    ch_id = cand
                    break

        items.append({
            "satellite": sat or "Unknown",
            "frequency": freq,
            "id": ch_id or "N/A",
            "key": format_key(m.group(1)),
        })

    return items


def add_unique(target, new_items):
    for it in new_items:
        if it not in target:
            target.append(it)


def scrape_static():
    scraper = cloudscraper.create_scraper(
        browser={'browser': 'chrome', 'platform': 'windows', 'desktop': True})
    r = scraper.get(URL)
    if r.status_code != 200:
        raise RuntimeError(f"فشل الوصول للموقع: {r.status_code}")
    soup = BeautifulSoup(r.text, 'html.parser')
    text = soup.get_text(separator="\n")
    with open("debug_page.txt", "w", encoding="utf-8") as f:
        f.write(text)
    return parse_text(text)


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
                page.wait_for_timeout(300)
                return
        except Exception:
            pass
    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
    except Exception:
        pass


def _read_modal_or_body(page):
    for sel in ['[role="dialog"]', '.modal', '.drawer']:
        try:
            loc = page.locator(sel).last
            if loc.count() and loc.is_visible():
                txt = loc.inner_text(timeout=1500)
                if txt and ("CW" in txt or "Bitrate" in txt or "TP" in txt):
                    return txt
        except Exception:
            pass
    return page.inner_text("body")


def _wait_modal_open(page, prev_body):
    for _ in range(10):
        page.wait_for_timeout(200)
        cur = _read_modal_or_body(page)
        if "Bitrate" in cur or "Last seen" in cur or cur != prev_body:
            return cur
    return _read_modal_or_body(page)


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

        page.goto(URL, wait_until="networkidle", timeout=90000)
        page.wait_for_timeout(3500)

        if debug:
            raw = page.content()
            with open("debug_page.html", "w", encoding="utf-8") as f:
                f.write(raw)
            hexkeys = set(re.findall(r'\b[0-9A-Fa-f]{16}\b', raw))
            print(f"[debug] HTML الخام فيه {len(hexkeys)} شفرة 16-hex مختلفة")

        add_unique(feeds, parse_text(page.inner_text("body")))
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
                prev_body = page.inner_text("body")
                btn.scroll_into_view_if_needed(timeout=4000)
                btn.click(timeout=3500, force=True)

                modal_txt = _wait_modal_open(page, prev_body)
                if idx == 0:
                    with open("debug_modal.txt", "w", encoding="utf-8") as df:
                        df.write(modal_txt)

                before_card = len(feeds)
                add_unique(feeds, parse_text(modal_txt))

                for s_num in range(1, 9):
                    clicked = page.evaluate(CLICK_SVC_BTN_JS, str(s_num))
                    if not clicked:
                        break
                    prev_svc = modal_txt
                    for _ in range(6):
                        page.wait_for_timeout(250)
                        modal_txt = _read_modal_or_body(page)
                        if modal_txt != prev_svc:
                            break
                    add_unique(feeds, parse_text(modal_txt))

                print(f"  كارت {idx + 1}/{total_cards}: +{len(feeds) - before_card}")
                _close_modal(page)
            except Exception as e:
                print(f"  كارت {idx + 1}/{total_cards}: فشل ({str(e)[:100]})")
                _close_modal(page)

        browser.close()
        if debug:
            with open("debug_requests.txt", "w", encoding="utf-8") as f:
                f.write("\n".join(requests_log))
            print(f"اتحفظ debug_requests.txt ({len(requests_log)} طلب)")
    return feeds


def _has_existing_data(path):
    if not os.path.exists(path):
        return False
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return isinstance(data, list) and len(data) > 0
    except Exception:
        return False


def main():
    static_only = "--static" in sys.argv
    debug = "--debug" in sys.argv
    try:
        if static_only:
            print("[الوضع العادي] قد لا تظهر تفاصيل الشفرات المخفية داخل النوافذ")
            feeds = scrape_static()
        else:
            try:
                feeds = scrape_browser(debug)
            except ImportError:
                print("خطأ: Playwright مش متثبت. ثبّته:")
                print("  pip install playwright")
                print("  playwright install --with-deps chromium")
                sys.exit(1)
    except Exception as e:
        print(f"حدث خطأ: {e}")
        return

    if not feeds and _has_existing_data(OUT_FILE):
        print(f"لم يتم العثور على شفرات جديدة؛ الإبقاء على {OUT_FILE} بدون تصفير.")
        return

    with open(OUT_FILE, 'w', encoding='utf-8') as f:
        json.dump(feeds, f, ensure_ascii=False, indent=4)
    print(f"تم بنجاح! تم العثور على {len(feeds)} تردد.")


if __name__ == "__main__":
    main()

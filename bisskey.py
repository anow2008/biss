import re
import sys
import json
import cloudscraper
from bs4 import BeautifulSoup

URL = "https://live-feed.net/"
OUT_FILE = "bisskeys.json"

EMOJI_RE = re.compile(r'[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]')
FREQ_LINE = re.compile(r'^(?:TP\s*)?(\d{5})\s*([VHLR])\s*(\d{4,5})$', re.IGNORECASE)
KEY_LINE = re.compile(r'^(?:CW:?\s*)?((?:[0-9A-Fa-f]{2}\s+){7,15}[0-9A-Fa-f]{2})$')
SAT_LINE = re.compile(r'[\d.]+\s*°?\s*[EW](?:\s*[·•\-–|@]\s*.+)?$', re.IGNORECASE)
BITRATE_RE = re.compile(r'\bM(?:bit|B)/s\b', re.IGNORECASE)


def format_key(raw_key):
    clean = re.sub(r'\s+', '', raw_key).upper()
    return " ".join(clean[i:i + 2] for i in range(0, len(clean), 2))


def parse_text(text):
    lines = [EMOJI_RE.sub('', l).strip() for l in text.splitlines()]
    lines = [l for l in lines if l]
    items = []
    for i, line in enumerate(lines):
        m = KEY_LINE.match(line)
        if not m:
            continue

        ch_id = "N/A"
        freq = sat = None
        freq_idx = None

        for j in range(i - 1, max(i - 20, -1), -1):
            cur = lines[j]
            if freq is None:
                fm = FREQ_LINE.match(cur)
                if fm:
                    freq = f"{fm.group(1)} {fm.group(2).upper()} {fm.group(3)}"
                    freq_idx = j
                    continue
            if freq is not None and sat is None and SAT_LINE.search(cur):
                sat = re.sub(r'^Satellite\s*', '', cur, flags=re.IGNORECASE).strip()
                if j > 0 and lines[j - 1].lower() not in ("on air", "offline", "details", "close"):
                    ch_id = lines[j - 1]
                break

        if not freq or freq_idx is None:
            continue

        if not any(BITRATE_RE.search(lines[x]) for x in range(freq_idx, min(i + 4, len(lines)))):
            continue

        if ch_id == "N/A" and i > 0:
            prev = lines[i - 1]
            if not re.match(r'^(CW|TP|Satellite|Video|Bitrate|Last seen|Services)$', prev, re.IGNORECASE):
                ch_id = prev

        items.append({
            "satellite": sat or "Unknown",
            "frequency": freq,
            "id": ch_id,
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
    if (el.children.length > 1) return false;
    const txt = (el.innerText || '').trim();
    if (!/^Details\s*[›>•]?$/i.test(txt)) return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  });
  // إزالة الحاويات الأب إذا كان الابن متطابقاً
  const leaf = matches.filter(el => !matches.some(other => other !== el && el.contains(other)));
  leaf.forEach((el, idx) => el.setAttribute('data-detidx', String(idx)));
  return leaf.length;
}
"""

CLICK_SVC_BTN_JS = r"""
(numStr) => {
  const targets = [...document.querySelectorAll('button, a, div, span')].filter(el => {
    if (el.children.length > 1) return false;
    const t = (el.innerText || '').trim();
    if (t !== numStr) return false;
    const r = el.getBoundingClientRect();
    return r.width >= 18 && r.width <= 90 && r.height >= 18 && r.height <= 90;
  });
  if (!targets.length) return false;
  // نختار العنصر الأقرب لمنتصف الشاشة (داخل النافذة المفتوحة)
  const cx = window.innerWidth / 2;
  const cy = window.innerHeight / 2;
  targets.sort((a, b) => {
    const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
    const da = Math.hypot((ra.left + ra.right) / 2 - cx, (ra.top + ra.bottom) / 2 - cy);
    const db = Math.hypot((rb.left + rb.right) / 2 - cx, (rb.top + rb.bottom) / 2 - cy);
    return da - db;
  });
  targets[0].click();
  return true;
}
"""


def _close_modal(page):
    try:
        close_loc = page.locator('text="Close"').first
        if close_loc.count() and close_loc.is_visible():
            close_loc.click(timeout=1500, force=True)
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

        page.goto(URL, wait_until="networkidle", timeout=90000)
        page.wait_for_timeout(3000)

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
                btn.scroll_into_view_if_needed(timeout=4000)
                btn.click(timeout=3000, force=True)
                page.wait_for_timeout(600)

                before_card = len(feeds)
                add_unique(feeds, parse_text(page.inner_text("body")))

                # تجربة الضغط على أزرار الخدمات من 1 إلى 8 إن وُجدت
                for s_num in range(1, 9):
                    clicked = page.evaluate(CLICK_SVC_BTN_JS, str(s_num))
                    if not clicked:
                        break
                    page.wait_for_timeout(450)
                    add_unique(feeds, parse_text(page.inner_text("body")))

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
    sys.stdout = _Tee(sys.__stdout__, open("run_log_bisskey.txt", "w", encoding="utf-8"))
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

    with open(OUT_FILE, 'w', encoding='utf-8') as f:
        json.dump(feeds, f, ensure_ascii=False, indent=4)
    print(f"تم بنجاح! تم العثور على {len(feeds)} تردد.")


if __name__ == "__main__":
    main()

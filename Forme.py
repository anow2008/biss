import cloudscraper
from bs4 import BeautifulSoup
import re
import os
import sys
import json
import time

# الإعدادات من Secrets
TOKEN = os.getenv("BOT_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")

DB_FILE = "last_keys_list.txt"
JSON_FILE = "for me.json"

# ======================================================================
# الجزء المشترك مع bisskey.py: قراءة live-feed.net (متصفح + نوافذ Details والخدمات)
# ======================================================================
URL = "https://live-feed.net/"

EMOJI_RE = re.compile(r'[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]')
FREQ_LINE = re.compile(r'^(?:TP\s*)?(\d{5})\s*([VHLR])\s*(\d{4,5})$', re.IGNORECASE)
KEY_LINE = re.compile(r'^(?:CW:?\s*)?((?:[0-9A-Fa-f]{2}\s+){7,15}[0-9A-Fa-f]{2})$')
SAT_LINE = re.compile(r'[\d.]+\s*°?\s*[EW](?:\s*[·•\-–|@]\s*.+)?$', re.IGNORECASE)
BITRATE_RE = re.compile(r'\bM(?:bit|B)/s\b', re.IGNORECASE)
FIELD_LABEL_RE = re.compile(
    r'^(CW|TP|Satellite|Video|Bitrate|Last seen|Services|On air|Offline|Details|Close)$',
    re.IGNORECASE
)


def format_key(raw_key):
    clean = re.sub(r'\s+', '', raw_key).upper()
    return " ".join(clean[i:i + 2] for i in range(0, len(clean), 2))


def _clean_line(s):
    s = EMOJI_RE.sub('', s or '').strip()
    return re.sub(r'\s{2,}', ' ', s)


def parse_text(text):
    """
    يشتغل على ترتيب الأسطر داخل الصفحة أو نافذة التفاصيل:
    يلتقط الشفرة (CW / hex) ويرجع للخلف للوصول إلى التردد والقمر واسم القناة (ID).
    """
    lines = [_clean_line(l) for l in (text or "").splitlines()]
    lines = [l for l in lines if l]
    items = []

    for i, line in enumerate(lines):
        m = KEY_LINE.match(line)
        if not m:
            continue

        ch_id = None
        freq = None
        sat = None
        freq_idx = None

        for j in range(i - 1, max(i - 25, -1), -1):
            cur = lines[j]

            if freq is None:
                fm = FREQ_LINE.match(cur)
                if fm:
                    freq = f"{fm.group(1)} {fm.group(2).upper()} {fm.group(3)}"
                    freq_idx = j
                    continue

            if freq is not None and sat is None and SAT_LINE.search(cur):
                sat = re.sub(r'^Satellite\s*', '', cur, flags=re.IGNORECASE).strip()

                # اسم القناة (مثل NHL Service-1) يظهر مباشرة أعلى سطر Satellite داخل نافذة التفاصيل
                for k in range(j - 1, max(j - 5, -1), -1):
                    cand = lines[k]
                    if not FIELD_LABEL_RE.match(cand) and not re.match(r'^\d+\s*/\s*\d+$', cand):
                        ch_id = cand
                        break
                break

        if not freq or freq_idx is None:
            continue

        # الكارت أو نافذة التفاصيل الحقيقية تحتوي على سطر البت ريت (Mbit/s أو Mb/s)
        if not any(BITRATE_RE.search(lines[x]) for x in range(freq_idx, min(i + 5, len(lines)))):
            continue

        if not ch_id:
            for k in range(i - 1, max(i - 8, -1), -1):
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


# ---------- الوضع 1: بدون متصفح (سريع) ----------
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


# ---------- الوضع 2: بمتصفح حقيقي (يفتح Details ويبدّل أزرار الخدمات 1..N) ----------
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
    return r.width >= 16 && r.width <= 110 && r.height >= 16 && r.height <= 110 && !el.querySelector('button');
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
  (leaf[0] || targets[0]).click();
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
                page.wait_for_timeout(700)

                before_card = len(feeds)
                add_unique(feeds, parse_text(page.inner_text("body")))

                for s_num in range(1, 9):
                    clicked = page.evaluate(CLICK_SVC_BTN_JS, str(s_num))
                    if not clicked:
                        break
                    page.wait_for_timeout(550)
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


# ======================================================================
# أدوات عامة
# ======================================================================
def load_seen():
    """الفيدات اللي اتبعتت قبل كده. كل سطر: الشفرة|التردد|الـ ID (السطور القديمة اللي فيها شفرة بس بتتجاهل)."""
    if not os.path.exists(DB_FILE):
        return set()
    with open(DB_FILE, "r", encoding="utf-8") as f:
        return {line.strip() for line in f if "|" in line}


def item_id(it):
    """هوية الفيد = الشفرة + التردد + الـ ID، عشان القنوات اللي بتشارك نفس الشفرة ماتضيعش."""
    raw = re.sub(r'\s+', '', it["key"]).upper()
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


# ======================================================================
# الموقع الأول: live-feed.net
# ======================================================================
def get_feeds():
    try:
        try:
            feeds = scrape_browser()
        except Exception as e:  # Playwright مش متثبت أو الصفحة ما فتحتش
            print(f"[live-feed] وضع المتصفح فشل ({e}) -> الوضع العادي (تاب 1 بس)")
            feeds = scrape_static()
    except Exception as e:
        print(f"[live-feed] خطأ: {e}")
        return [], [], []

    seen = load_seen()
    messages, json_entries, new_keys = [], [], []
    for it in feeds:
        raw_key = re.sub(r'\s+', '', it["key"]).upper()
        ident = item_id(it)
        if len(raw_key) == 16 and ident not in seen and ident not in new_keys:
            new_keys.append(ident)
            messages.append(
                f"📡 Sat: {it['satellite']}\n📶 Freq: {it['frequency']}\n"
                f"🆔 Id: {it['id']}\n🔑 CW: {it['key']}")
            json_entries.append(it)
    print(f"[live-feed] {len(feeds)} فيد، الجديد: {len(json_entries)}")
    return messages, json_entries, new_keys


# ======================================================================
# الموقع التاني: قناة تلجرام https://t.me/s/Sports_on_Sat
# ======================================================================
DEFAULT_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/124.0 Safari/537.36')
TG_SPORTS_URL = "https://t.me/s/Sports_on_Sat"
TG_SAT_RE = re.compile(r'^(.+?)\s+(\d{1,3}(?:\.\d+)?)\s*°?\s*([EWew])\s*$')
TG_FREQ_RE = re.compile(r'^(\d{4,5})\s+([VHLRvhlr])\s+(\d{3,5})\b')
TG_ID_RE = re.compile(r'^ID\s*[:\-]\s*(.+)$', re.IGNORECASE)
TG_CW_RE = re.compile(r'^(?:CW|KEY|BISS)\s*[:\-]?\s*((?:[0-9A-Fa-f]{2}[\s:\-]*){7}[0-9A-Fa-f]{2})$', re.IGNORECASE)


def parse_tg_sports_messages(texts):
    entries = []
    for raw_text in texts:
        lines = [EMOJI_RE.sub("", ln).strip() for ln in raw_text.splitlines()]
        lines = [ln for ln in lines if ln]

        sat = "Unknown"
        freq = "Unknown"
        ch_id = "N/A"

        for ln in lines:
            m_sat = TG_SAT_RE.match(ln)
            if m_sat:
                deg = m_sat.group(2)
                if "." not in deg:
                    deg = f"{deg}.0"
                sat = f"{m_sat.group(1).strip()} {deg}{m_sat.group(3).upper()}"
                continue

            m_freq = TG_FREQ_RE.match(ln)
            if m_freq:
                freq = f"{m_freq.group(1)} {m_freq.group(2).upper()} {m_freq.group(3)}"
                continue

            m_id = TG_ID_RE.match(ln)
            if m_id:
                ch_id = m_id.group(1).strip()
                continue

            m_cw = TG_CW_RE.match(ln)
            if m_cw:
                entries.append({
                    "satellite": sat,
                    "frequency": freq,
                    "id": ch_id,
                    "key": format_key(m_cw.group(1)),
                })
    return entries


def get_sports_on_sat_feeds():
    messages, json_entries, new_keys = [], [], []
    seen = load_seen()

    try:
        scraper = cloudscraper.create_scraper(
            browser={"browser": "chrome", "platform": "windows", "desktop": True}
        )
        headers = {"User-Agent": DEFAULT_UA, "Accept-Language": "en-US,en;q=0.9,ar;q=0.8"}
        resp = scraper.get(TG_SPORTS_URL, headers=headers, timeout=30)
        if resp.status_code != 200:
            raise RuntimeError(f"فشل فتح القناة: status={resp.status_code}")

        soup = BeautifulSoup(resp.text, "html.parser")
        texts = []
        for div in soup.select("div.tgme_widget_message_text"):
            for br in div.find_all("br"):
                br.replace_with("\n")
            txt = div.get_text().strip()
            if txt:
                texts.append(txt)

        parsed = parse_tg_sports_messages(texts)
    except Exception as e:
        print(f"[Sports_on_Sat] خطأ: {e}")
        return [], [], []

    for it in parsed:
        raw_key = re.sub(r"\s+", "", it["key"]).upper()
        ident = item_id(it)
        if len(raw_key) == 16 and ident not in seen and ident not in new_keys:
            new_keys.append(ident)
            json_entries.append(it)
            messages.append(
                f"📡 Sat: {it['satellite']}\n📶 Freq: {it['frequency']}\n"
                f"🆔 Id: {it['id']}\n🔑 CW: {it['key']}"
            )

    print(f"[Sports_on_Sat] الجديد: {len(json_entries)}")
    return messages, json_entries, new_keys


class _Tee:
    """يطبع في الشاشة وفي run_log.txt في نفس الوقت."""
    def __init__(self, *streams):
        self.streams = streams

    def write(self, data):
        for st in self.streams:
            st.write(data)
            st.flush()

    def flush(self):
        for st in self.streams:
            st.flush()


if __name__ == "__main__":
    log_file = open("run_log.txt", "w", encoding="utf-8")
    sys.stdout = _Tee(sys.__stdout__, log_file)
    try:
        print(f"بدأ التشغيل: {time.strftime('%Y-%m-%d %H:%M:%S')} UTC")
        print(f"BOT_TOKEN: {'موجود' if TOKEN else 'مش موجود'} | CHAT_ID: {'موجود' if CHAT_ID else 'مش موجود'}")
        print(f"last_keys_list.txt: {len(load_seen())} فيد قديم محفوظ")
        m1, j1, k1 = get_feeds()
        m2, j2, k2 = get_sports_on_sat_feeds()

        all_msgs = m1 + m2
        all_json = j1 + j2
        all_keys = k1 + k2
        print(f"إجمالي الشفرات الجديدة: {len(all_keys)}")

        if all_keys:
            with open(DB_FILE, "a", encoding="utf-8") as f:
                for k in all_keys:
                    f.write(k + "\n")
            update_json_file(all_json)
            if TOKEN and CHAT_ID:
                s = cloudscraper.create_scraper()
                for m in all_msgs:
                    r = s.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                               data={"chat_id": CHAT_ID, "text": m})
                    if r.status_code != 200:
                        print(f"تلجرام رجّع {r.status_code}: {r.text[:120]}")
                    time.sleep(1)  # تأخير لتفادي حظر التلجرام
            else:
                print("BOT_TOKEN/CHAT_ID مش موجودين، مفيش إرسال لتلجرام")
    finally:
        sys.stdout = sys.__stdout__
        log_file.close()

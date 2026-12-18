import json
import os
import re
import sys
import cloudscraper
from bs4 import BeautifulSoup

URL = "https://live-feed.net/"
OUT_FILE = "bisskeys.json"

EMOJI_RE = re.compile(r'[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]')
FREQ_RE = re.compile(r'\b(\d{4,5})\s*([VHLR])\s*(\d{3,5})\b', re.IGNORECASE)
SAT_RE = re.compile(r'([0-9]+(?:\.[0-9]+)?\s*°?\s*[EW](?:\s*[·•\-–|@]\s*[^\n]+)?)', re.IGNORECASE)
HEX_PAIR_RE = re.compile(r'(?:[0-9A-Fa-f]{2}[\s:\-\t]*){6,15}[0-9A-Fa-f]{2}')
BITRATE_RE = re.compile(r'\bM(?:bit|B)/s\b', re.IGNORECASE)
FIELD_LABEL_RE = re.compile(
    r'^(CW|TP|Satellite|Video|Bitrate|Last seen|Services|On air|Offline|Details|Close)$',
    re.IGNORECASE
)


def format_key(raw_key):
    clean = re.sub(r'[^0-9A-Fa-f]', '', raw_key or '').upper()
    if len(clean) < 12 or len(clean) > 32 or len(clean) % 2 != 0:
        return ""
    return " ".join(clean[i:i + 2] for i in range(0, len(clean), 2))


def _clean_line(s):
    s = EMOJI_RE.sub('', s or '').strip()
    return re.sub(r'\s+', ' ', s).strip()


def _extract_cw_from_text(text):
    lines = [_clean_line(l) for l in (text or "").splitlines()]
    lines = [l for l in lines if l]
    keys = []

    for i, ln in enumerate(lines):
        if re.fullmatch(r'CW\s*[:\-]?', ln, flags=re.IGNORECASE):
            window = " ".join(lines[i + 1:i + 18])
            m = HEX_PAIR_RE.search(window)
            if m:
                k = format_key(m.group(0))
                if k and k not in keys:
                    keys.append(k)
            continue

        if re.search(r'\bCW\b', ln, flags=re.IGNORECASE):
            m = HEX_PAIR_RE.search(ln)
            if m:
                k = format_key(m.group(0))
                if k and k not in keys:
                    keys.append(k)

    if not keys:
        for ln in lines:
            if BITRATE_RE.search(ln) or re.search(r'\b(TP|Satellite|Video|Services)\b', ln, re.IGNORECASE):
                continue
            m = HEX_PAIR_RE.fullmatch(ln)
            if m:
                k = format_key(m.group(0))
                if k and k not in keys:
                    keys.append(k)

    return keys


def parse_modal_text(text, svc_num="1"):
    lines = [_clean_line(l) for l in (text or "").splitlines()]
    lines = [l for l in lines if l]
    joined = "\n".join(lines)

    sat = "Unknown"
    m_sat = SAT_RE.search(joined)
    if m_sat:
        sat = re.sub(r'^Satellite\s*', '', m_sat.group(1), flags=re.IGNORECASE).strip()

    freq = "Unknown"
    m_freq = FREQ_RE.search(joined)
    if m_freq:
        freq = f"{m_freq.group(1)} {m_freq.group(2).upper()} {m_freq.group(3)}"

    ch_id = "N/A"
    for i, ln in enumerate(lines):
        if re.match(r'^Satellite\b', ln, flags=re.IGNORECASE) and i > 0:
            for k in range(i - 1, max(i - 5, -1), -1):
                cand = lines[k]
                if not FIELD_LABEL_RE.match(cand) and not re.match(r'^\d+\s*/\s*\d+$', cand):
                    ch_id = cand
                    break
            break

    keys = _extract_cw_from_text(joined)
    items = []
    for k in keys:
        items.append({
            "satellite": sat,
            "frequency": freq,
            "id": ch_id,
            "service": str(svc_num),
            "key": k,
        })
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
    return parse_modal_text(text, svc_num="0")


FIND_DETAILS_JS = r"""
() => {
  document.querySelectorAll('[data-detidx]').forEach(el => el.removeAttribute('data-detidx'));
  const all = [...document.querySelectorAll('button, a, div, span')];
  const matches = all.filter(el => {
    const txt = (el.innerText || '').trim();
    if (!/^Details(\s*[›>•\-–—>]+)?$/i.test(txt)) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.width < 260 && r.height < 110;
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
    return r.width >= 16 && r.width <= 130 && r.height >= 16 && r.height <= 130 && !el.querySelector('button');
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
    for sel in ['button:has-text("Close")', '[aria-label*="close" i]', 'text="Close"']:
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


def _get_modal_text(page):
    for sel in ['[role="dialog"]', '[aria-modal="true"]', '.fixed.inset-0', '.modal']:
        try:
            loc = page.locator(sel).last
            if loc.count() and loc.is_visible():
                txt = loc.inner_text(timeout=1500)
                if txt and ("Close" in txt or "Satellite" in txt or "TP" in txt or "CW" in txt):
                    return True, txt
        except Exception:
            pass
    body = page.inner_text("body")
    opened = ("Close" in body and ("Satellite" in body or "Bitrate" in body or "CW" in body))
    return opened, body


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
                try:
                    btn.click(timeout=3500)
                except Exception:
                    btn.click(timeout=3500, force=True)

                opened = False
                modal_txt = ""
                for _ in range(14):
                    page.wait_for_timeout(250)
                    opened, modal_txt = _get_modal_text(page)
                    if opened:
                        break

                if not opened:
                    page.evaluate("el => el && el.click()", btn.element_handle())
                    for _ in range(8):
                        page.wait_for_timeout(250)
                        opened, modal_txt = _get_modal_text(page)
                        if opened:
                            break

                if idx == 0 and debug:
                    with open("debug_modal.txt", "w", encoding="utf-8") as df:
                        df.write(modal_txt)
                    tail = [ln.strip() for ln in modal_txt.splitlines() if ln.strip()][-12:]
                    print(f"[debug modal 0 tail] {tail}")
                    try:
                        page.screenshot(path="debug_card0.png", full_page=False)
                    except Exception:
                        pass

                before_card = len(feeds)
                if opened:
                    add_unique(feeds, parse_modal_text(modal_txt, svc_num="1"))
                    for s_num in range(2, 9):
                        clicked = page.evaluate(CLICK_SVC_BTN_JS, str(s_num))
                        if not clicked:
                            break
                        prev_txt = modal_txt
                        for _ in range(8):
                            page.wait_for_timeout(250)
                            _, modal_txt = _get_modal_text(page)
                            if modal_txt != prev_txt:
                                break
                        add_unique(feeds, parse_modal_text(modal_txt, svc_num=str(s_num)))

                print(f"  كارت {idx + 1}/{total_cards} (open={opened}): +{len(feeds) - before_card}")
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


def main():
    static_only = "--static" in sys.argv
    debug = "--debug" in sys.argv
    feeds = []
    try:
        if static_only:
            feeds = scrape_static()
        else:
            feeds = scrape_browser(debug)
    except Exception as e:
        print(f"حدث خطأ: {e}")

    existing = load_existing_json(OUT_FILE)
    if feeds:
        final_data = merge_feeds(feeds, existing)
        with open(OUT_FILE, "w", encoding="utf-8") as f:
            json.dump(final_data, f, ensure_ascii=False, indent=4)
        print(f"تم بنجاح! الجديد: {len(feeds)} | الإجمالي في {OUT_FILE}: {len(final_data)}")
    else:
        print(f"لم يتم العثور على شفرات جديدة؛ الإبقاء على {OUT_FILE} ({len(existing)} عنصر)")


if __name__ == "__main__":
    main()

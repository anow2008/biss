import datetime as dt
import hashlib
import io
import json
import re
import time
from urllib.parse import urlparse
from collections import Counter
from bs4 import BeautifulSoup
from PIL import Image, ImageOps
import pytesseract
import requests

# في نظام Windows قد تحتاج لتحديد مسار Tesseract يدوياً إذا لم يكن في PATH:
# pytesseract.pytesseract.tesseract_cmd = r'C:\Program Files\Tesseract-OCR\tesseract.exe'


def clean_val(text):
  if not text:
    return ""
  text = text.replace("\xa0", " ").replace("\t", " ")
  clean = re.sub(r"[^\w\s\d\u0600-\u06FF\.\-\/°@]+", "", text)
  return clean.strip()


def extract_key_from_text(text):
  if not text:
    return None, None
  key_pattern = re.compile(r"([A-F0-9]{2}[\s:-]*){7}[A-F0-9]{2}", re.IGNORECASE)
  match = key_pattern.search(text)
  if not match:
    return None, None
  raw_key = re.sub(r"[\s:-]", "", match.group(0)).upper()
  if len(raw_key) != 16:
    return None, None
  formatted_key = " ".join([raw_key[i : i + 2] for i in range(0, 16, 2)])
  return match.group(0), formatted_key


def extract_image_url(message_div):
  # محاولة 1: البحث عن رابط الصورة داخل style="background-image:url('...')"
  photo_wraps = message_div.find_all(
      class_=re.compile(r"tgme_widget_message_photo_wrap")
  )
  for wrap in photo_wraps:
    style = wrap.get("style", "")
    url_match = re.search(r"background-image:\s*url\(['\"]?(.*?)['\"]?\)", style)
    if url_match:
      return url_match.group(1)

  # محاولة 2: البحث عن وسم <img> داخل الصورة
  img_tag = message_div.find("img")
  if img_tag and img_tag.get("src"):
    src = img_tag["src"]
    if "http" in src:
      return src

  return None


def preprocess_variants(crop):
  """توليد نسخ مهيأة للصورة لتحسين دقة OCR على الشفرات السداسية العشرية."""
  scale = 4 if max(crop.size) < 400 else 3
  resized = crop.resize(
      (crop.width * scale, crop.height * scale), Image.Resampling.LANCZOS
  )
  gray = ImageOps.autocontrast(ImageOps.grayscale(resized), cutoff=1)
  inv = ImageOps.invert(gray)  # النص فاتح على خلفية سودا -> نخليه أسود على أبيض

  variants = [inv, gray]
  for thresh in (110, 140, 170, 200):
    # النص فاتح: اللي أفتح من thresh يبقى أسود
    variants.append(gray.point(lambda p, t=thresh: 0 if p > t else 255))
  # حدود حوالين الصورة عشان Tesseract يرتاح
  return [
      ImageOps.expand(v, border=20, fill=0 if i == 1 else 255)
      for i, v in enumerate(variants)
  ]


def is_valid_biss(raw):
  """BISS-1: البايت الرابع = مجموع أول 3 بايتات، والثامن = مجموع 5 و6 و7."""
  if len(raw) != 16:
    return False
  try:
    b = [int(raw[i : i + 2], 16) for i in range(0, 16, 2)]
  except ValueError:
    return False
  return (b[0] + b[1] + b[2]) & 0xFF == b[3] and (
      b[4] + b[5] + b[6]
  ) & 0xFF == b[7]


def find_valid_keys(ocr_text):
  """بيدور على كل نافذة من 16 حرف سداسي عشري، ويقبل بس اللي checksum بتاعها صح.

  ده بيحل مشكلة حرف زيادة في الأول (زي أيقونة CW أو رقم الساعة) أو حرف ناقص.
  """
  found = []
  for line in (ocr_text or "").upper().splitlines():
    chars = re.sub(r"[^0-9A-F]", "", line)
    for i in range(0, len(chars) - 15):
      window = chars[i : i + 16]
      if is_valid_biss(window):
        found.append(window)
  return found


def ocr_key_from_image(image_url, headers):
  if not image_url:
    return None, None
  try:
    img_resp = requests.get(image_url, headers=headers, timeout=20)
    img_resp.raise_for_status()
    img = Image.open(io.BytesIO(img_resp.content)).convert("RGB")
    w, h = img.size

    # كروبات ضيقة حوالين الصندوق الأسود (تحت يمين)، وبعدين احتياطي أوسع
    # الصندوق ممكن يكون يمين أو شمال، وفي ارتفاعات مختلفة تحت
    def box(x1, y1, x2, y2):
      return img.crop((int(w * x1), int(h * y1), int(w * x2), int(h * y2)))

    crops = [
        box(0.50, 0.84, 1.00, 1.00),  # يمين - الشريط السفلي
        box(0.00, 0.84, 0.55, 1.00),  # شمال - الشريط السفلي
        box(0.50, 0.74, 1.00, 0.92),  # يمين - أعلى شوية
        box(0.00, 0.74, 0.55, 0.92),  # شمال - أعلى شوية
        box(0.00, 0.72, 1.00, 1.00),  # الشريط السفلي كله
        box(0.00, 0.55, 1.00, 1.00),  # احتياطي أوسع
    ]

    base = (
        "-c tessedit_char_whitelist=0123456789ABCDEF "
        "-c load_system_dawg=0 -c load_freq_dawg=0 -c user_defined_dpi=300"
    )
    configs = [f"--psm 7 {base}", f"--psm 13 {base}", f"--psm 6 {base}"]

    best_raw = None
    for crop in crops:
      for variant in preprocess_variants(crop):
        for cfg in configs:
          try:
            text = pytesseract.image_to_string(variant, config=cfg)
          except Exception:
            continue  # محاولة واحدة فشلت -> نكمل باللي بعدها
          if not best_raw and text.strip():
            best_raw = text.strip()
          valid = find_valid_keys(text)
          if valid:
            key = Counter(valid).most_common(1)[0][0]
            return " ".join(key[i : i + 2] for i in range(0, 16, 2)), best_raw

    # مفيش شفرة checksum بتاعها صح -> نرجع None بدل ما نكتب شفرة غلط
    return None, best_raw
  except Exception as e:
    print(f"OCR error: {type(e).__name__}: {e}")
    return None, None


def parse_sat_data(text, image_url=None, headers=None):
  matched_str, formatted_key = extract_key_from_text(text)

  text_low = (text or "").lower()
  is_fta = re.search(r"\bfta\b", text_low) is not None
  key_in_image = "inside the image" in text_low

  # FTA = قناة مفتوحة مفيهاش شفرة -> نتجاهل البوست
  if is_fta and not formatted_key:
    return None

  # نعمل OCR بس لو البوست مكتوب فيه إن الشفرة جوه الصورة
  if not formatted_key and key_in_image and image_url:
    formatted_key, _ = ocr_key_from_image(image_url, headers or {})

  if not formatted_key:
    return None

  try:
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    sat, freq, cid = "Unknown", "N/A", "N/A"
    key_line_index = -1

    for i, line in enumerate(lines):
      if matched_str and matched_str in line:
        key_line_index = i
        break
      if "cw" in line.lower() or "🔑" in line:
        key_line_index = i

    for line in lines:
      line_low = line.lower()
      if "@" in line or "°" in line:
        if not re.search(r"\d{5}", line):
          sat = clean_val(line)
      if "📶" in line or re.search(r"\d{5}\s+[hv]", line_low):
        freq = clean_val(line)
      if "🆔" in line:
        cid = clean_val(line)

    if (cid == "N/A" or cid == "") and key_line_index > 0:
      for j in range(key_line_index - 1, -1, -1):
        potential = lines[j]
        if not any(
            x in potential
            for x in ["📡", "📶", "@", "°", "🔑", "CW", "🎬", "📊", "views"]
        ):
          if not re.search(r"\d{5}", potential):
            cid = clean_val(potential)
            break

    record = {
        "satellite": sat,
        "frequency": freq,
        "id": cid,
        "key": formatted_key,
    }
    return record
  except Exception:
    return None


CACHE_FILE = "cache.json"


def load_cache():
  try:
    with open(CACHE_FILE, encoding="utf-8") as f:
      data = json.load(f)
      return data if isinstance(data, dict) else {}
  except Exception:
    return {}


def fingerprint(data_post, content, image_url):
  """بصمة البوست: لو الأدمن عدّل النص أو الصورة البصمة بتتغير."""
  img = urlparse(image_url).path if image_url else ""
  raw = f"{data_post}|{img}|{content}"
  return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def needs_ocr(content, image_url):
  low = (content or "").lower()
  _, key_in_text = extract_key_from_text(content)
  return (
      bool(image_url)
      and not key_in_text
      and "inside the image" in low
      and re.search(r"\bfta\b", low) is None
  )


def day_cutoff(days=1):
  """بداية اليوم بتوقيت القاهرة (days=1 يعني النهارده بس)."""
  try:
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Africa/Cairo")
  except Exception:
    tz = dt.timezone(dt.timedelta(hours=2))
  now = dt.datetime.now(tz)
  start = now.replace(hour=0, minute=0, second=0, microsecond=0)
  return start - dt.timedelta(days=days - 1)


def post_time(msg):
  tag = msg.find("a", class_="tgme_widget_message_date")
  t = tag.find("time") if tag else None
  if not t or not t.get("datetime"):
    return None
  try:
    return dt.datetime.fromisoformat(t["datetime"])
  except ValueError:
    return None


def run_scraper(channel="live_sat_feeds", max_pages=40, delay=1.0, days=1):
  base_url = f"https://t.me/s/{channel}"
  headers = {
      "User-Agent": (
          "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
      )
  }

  cutoff = day_cutoff(days)
  old_cache = load_cache()
  new_cache = {}
  database = []
  seen_ids = set()
  seen_posts = set()
  before_id = None

  for _ in range(max_pages):
    # before = البوستات الأقدم من الرقم ده (بنرجع للورا صفحة صفحة)
    url = f"{base_url}?before={before_id}" if before_id else base_url
    try:
      response = requests.get(url, headers=headers, timeout=20)
      response.raise_for_status()
    except Exception:
      break

    soup = BeautifulSoup(response.text, "html.parser")
    messages = soup.find_all("div", class_="tgme_widget_message")
    if not messages:
      break

    page_post_ids = []
    page_times = []
    for msg in reversed(messages):
      data_post = msg.get("data-post", "")
      if data_post in seen_posts:
        continue
      seen_posts.add(data_post)

      if "/" in data_post:
        try:
          page_post_ids.append(int(data_post.split("/")[-1]))
        except ValueError:
          pass

      posted = post_time(msg)
      if posted is not None:
        page_times.append(posted)
        if posted < cutoff:
          continue  # مش بتاع النهارده

      text_div = msg.find("div", class_="tgme_widget_message_text")
      content = text_div.get_text(separator="\n").strip() if text_div else ""
      image_url = extract_image_url(msg)

      fp = fingerprint(data_post, content, image_url)
      cached = old_cache.get(data_post)
      if isinstance(cached, dict) and cached.get("fp") == fp:
        # البوست ما اتغيرش -> نستخدم النتيجة المحفوظة من غير OCR
        data = cached.get("record")
        new_cache[data_post] = cached
      else:
        data = parse_sat_data(content, image_url=image_url, headers=headers)
        if data is None and needs_ocr(content, image_url):
          print(f"⚠️ OCR failed for {data_post}, will retry next run")
        # لو الـ OCR فشل ما نحفظش النتيجة عشان نجرب تاني في التشغيلة الجاية
        if data is not None or not needs_ocr(content, image_url):
          new_cache[data_post] = {"fp": fp, "record": data}

      if not data:
        continue

      # هوية الفيد: التردد + الاسم. لو اتكرر نحتفظ بالأحدث (اللي جه أول)
      if data["frequency"] != "N/A":
        ident = (data["frequency"].lower(), data["id"].lower())
      else:
        ident = ("key", data["key"])
      if ident in seen_ids:
        continue
      seen_ids.add(ident)
      database.append(dict(data))

    # لو وصلنا لبوستات أقدم من النهارده نوقف
    if page_times and min(page_times) < cutoff:
      break
    if not page_post_ids:
      break
    next_before = min(page_post_ids)
    if before_id == next_before:
      break
    before_id = next_before

    if delay > 0:
      time.sleep(delay)

  return database, new_cache


if __name__ == "__main__":
  results, cache = run_scraper(
      channel="live_sat_feeds", max_pages=40, delay=1.0, days=1
  )
  with open("feeds.json", "w", encoding="utf-8") as f:
    json.dump(results, f, ensure_ascii=False, indent=4)
  with open(CACHE_FILE, "w", encoding="utf-8") as f:
    json.dump(cache, f, ensure_ascii=False, indent=2)
  print(f"✅ تم الحفظ بنجاح: {len(results)} بلوك. (الأحدث في أول الملف)")

import io
import json
import re
import time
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


def vote_key(candidates):
  """تصويت حرف حرف بين كل النتائج اللي طولها 16 حرف."""
  if not candidates:
    return None
  result = []
  for pos in range(16):
    result.append(Counter(c[pos] for c in candidates).most_common(1)[0][0])
  raw = "".join(result)
  return " ".join(raw[i : i + 2] for i in range(0, 16, 2))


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

    candidates = []
    best_raw = None
    for crop in crops:
      for variant in preprocess_variants(crop):
        for cfg in configs:
          text = pytesseract.image_to_string(variant, config=cfg)
          if not best_raw and text.strip():
            best_raw = text.strip()
          _, formatted = extract_key_from_text(text)
          if formatted:
            candidates.append(formatted.replace(" ", ""))
      # لو النتايج متفقة كفاية، نوقف
      if candidates:
        top, count = Counter(candidates).most_common(1)[0]
        if count >= 4:
          return " ".join(top[i : i + 2] for i in range(0, 16, 2)), best_raw

    return vote_key(candidates), best_raw
  except Exception:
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


def run_scraper(channel="live_sat_feeds", max_pages=10, delay=1.0):
  base_url = f"https://t.me/s/{channel}"
  headers = {
      "User-Agent": (
          "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
      )
  }

  database = []
  seen_keys = set()
  seen_posts = set()
  after_id = None

  for _ in range(max_pages):
    url = f"{base_url}?after={after_id}" if after_id else base_url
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

      text_div = msg.find("div", class_="tgme_widget_message_text")
      content = text_div.get_text(separator="\n").strip() if text_div else ""
      image_url = extract_image_url(msg)

      data = parse_sat_data(content, image_url=image_url, headers=headers)
      if data and data["key"] not in seen_keys:
        seen_keys.add(data["key"])
        database.append(data)

    if not page_post_ids:
      break
    next_after = min(page_post_ids)
    if after_id == next_after:
      break
    after_id = next_after

    if delay > 0:
      time.sleep(delay)

  return database


if __name__ == "__main__":
  results = run_scraper(channel="live_sat_feeds", max_pages=10, delay=1.0)
  with open("feeds.json", "w", encoding="utf-8") as f:
    json.dump(results, f, ensure_ascii=False, indent=4)
  print(f"✅ تم الحفظ بنجاح: {len(results)} بلوك. (الأحدث في أول الملف)")

import io
import json
import re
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


def ocr_key_from_image(image_url, headers):
  if not image_url:
    return None
  try:
    img_resp = requests.get(image_url, headers=headers, timeout=20)
    img_resp.raise_for_status()
    img = Image.open(io.BytesIO(img_resp.content)).convert("RGB")
    w, h = img.size

    # تجربة مناطق محتملة: الجزء السفلي الأيمن أولاً، ثم الصورة كاملة
    crops = [
        img.crop((int(w * 0.45), int(h * 0.65), w, h)),
        img.crop((int(w * 0.30), int(h * 0.50), w, h)),
        img,
    ]

    custom_config = r"--psm 6 -c tessedit_char_whitelist=0123456789ABCDEFabcdefCW: "
    for crop in crops:
      # تكبير الصورة لتحسين قراءة الخطوط الصغيرة
      resized = crop.resize((crop.width * 2, crop.height * 2), Image.Resampling.LANCZOS)
      gray = ImageOps.grayscale(resized)
      # عكس الألوان إذا كانت الخلفية داكنة والخط فاتح (مثل صندوق CW في الصورة)
      inverted = ImageOps.invert(gray)

      for candidate in (gray, inverted):
        ocr_text = pytesseract.image_to_string(candidate, config=custom_config)
        _, formatted_key = extract_key_from_text(ocr_text)
        if formatted_key:
          return formatted_key
  except Exception:
    return None
  return None


def parse_sat_data(text, image_url=None, headers=None):
  matched_str, formatted_key = extract_key_from_text(text)

  # لو الشفرة مش في النص، نحاول استخراجها من الصورة
  if not formatted_key and image_url:
    formatted_key = ocr_key_from_image(image_url, headers or {})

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

    return {
        "satellite": sat,
        "frequency": freq,
        "id": cid,
        "key": formatted_key,
    }
  except Exception:
    return None


def run_scraper():
  url = "https://t.me/s/live_sat_feeds"
  headers = {
      "User-Agent": (
          "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
      )
  }
  try:
    response = requests.get(url, headers=headers, timeout=20)
    response.raise_for_status()
  except Exception:
    return []

  soup = BeautifulSoup(response.text, "html.parser")
  messages = soup.find_all("div", class_="tgme_widget_message")

  database = []
  for msg in reversed(messages):
    text_div = msg.find("div", class_="tgme_widget_message_text")
    content = text_div.get_text(separator="\n").strip() if text_div else ""
    image_url = extract_image_url(msg)

    data = parse_sat_data(content, image_url=image_url, headers=headers)
    if data:
      if not any(d["key"] == data["key"] for d in database):
        database.append(data)

  return database


if __name__ == "__main__":
  results = run_scraper()
  with open("feeds.json", "w", encoding="utf-8") as f:
    json.dump(results, f, ensure_ascii=False, indent=4)
  print(f"✅ تم الحفظ بنجاح: {len(results)} بلوك. (الأحدث في أول الملف)")

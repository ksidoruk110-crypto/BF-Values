
# -*- coding: utf-8 -*-
"""
BF VALUES — Trading Assistant
Mobile + desktop web server.

Источник: https://bloxfruitsvalues.com/value-list

Кэш цен: bf_values_cache.json
Локальные изображения: static/item_images/
"""

import re
import json
import time
import hashlib
import threading
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit, unquote
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from bs4 import BeautifulSoup
from flask import Flask, jsonify, send_from_directory


# ==================================================
# SETTINGS
# ==================================================

SITE = "https://bloxfruitsvalues.com"
VALUES_URL = f"{SITE}/value-list"

CACHE_VERSION = 3
CACHE_MAX_AGE = 15 * 60

BASE_DIR = Path(__file__).resolve().parent
CACHE_FILE = BASE_DIR / "bf_values_cache.json"
IMAGE_DIR = BASE_DIR / "static" / "item_images"

MAX_IMAGE_SIZE = 8 * 1024 * 1024

FRUITS = {
    "Rocket", "Spin", "Blade", "Spring", "Bomb", "Smoke", "Spike",
    "Flame", "Falcon", "Eagle", "Ice", "Sand", "Dark", "Diamond",
    "Light", "Rubber", "Ghost", "Magma", "Quake", "Buddha", "Love",
    "Creation", "Spider", "Sound", "Phoenix", "Portal", "Lightning",
    "Pain", "Blizzard", "Gravity", "Mammoth", "T-Rex", "Dough",
    "Shadow", "Venom", "Control", "Spirit", "Gas", "Yeti", "Tiger",
    "Kitsune", "West Dragon", "East Dragon", "Magnet"
}

GAMEPASS_WORDS = (
    "Fruit Notifier", "Dark Blade", "2x", "Fast Boats",
    "Fruit Storage", "Boss Drops", "Mastery", "Money",
    "Scrolls", "Gamepass"
)

CUSTOM_MUTATION_NAMES = {
    "Runic Fiend", "Runic Yeti",
    "Galaxy Empyrean Kitsune", "Crimson Empyrean Kitsune",
    "Ember West Dragon"
}

CUSTOM_SKIN_NAMES = {
    "Green Lightning", "Yellow Lightning",
    "Purple Lightning", "Red Lightning"
}

MUTATION_NAMES = {
    "Hellfire Gas", "Fiend Yeti", "Werewolf",
    "Green Lightning", "Yellow Lightning",
    "Purple Lightning", "Red Lightning"
}


# ==================================================
# HTTP SESSION
# ==================================================

session = requests.Session()

session.headers.update({
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/130.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "en-US,en;q=0.9"
})


# ==================================================
# CACHE
# ==================================================

items = []
cache_saved_at = 0


def load_cache():
    global cache_saved_at

    try:
        if not CACHE_FILE.exists():
            return []

        payload = json.loads(
            CACHE_FILE.read_text(encoding="utf-8")
        )

        version = payload.get("version")

        # Версия 2 принимается только для сохранения цен.
        # Старые внешние ссылки на изображения не используем.
        if version not in (2, CACHE_VERSION):
            cache_saved_at = 0
            return []

        cached_items = payload.get("items", [])
        cache_saved_at = float(payload.get("saved_at", 0))

        if not isinstance(cached_items, list):
            return []

        result = []

        for item in cached_items:
            if not isinstance(item, dict):
                continue

            if not item.get("name") or not item.get("value"):
                continue

            item = dict(item)

            image = str(item.get("image", ""))

            # Сохраняем только локальные картинки,
            # которые действительно существуют на диске.
            if image.startswith("/static/item_images/"):
                filename = image.rsplit("/", 1)[-1]
                image_path = IMAGE_DIR / filename

                if not image_path.is_file():
                    item["image"] = ""
            else:
                item["image"] = ""

            result.append(item)

        return result

    except Exception as exc:
        print("Ошибка чтения кэша:", exc)
        cache_saved_at = 0
        return []


def save_cache(data):
    global cache_saved_at

    try:
        IMAGE_DIR.mkdir(parents=True, exist_ok=True)

        payload = {
            "version": CACHE_VERSION,
            "saved_at": time.time(),
            "items": data
        }

        temporary = CACHE_FILE.with_suffix(".tmp")

        temporary.write_text(
            json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":")
            ),
            encoding="utf-8"
        )

        temporary.replace(CACHE_FILE)
        cache_saved_at = payload["saved_at"]

    except Exception as exc:
        print("Ошибка сохранения кэша:", exc)


items = load_cache()


# ==================================================
# VALUE HELPERS
# ==================================================

def number_value(value):
    if value is None:
        return 0.0

    text = str(value).upper().replace(",", "").strip()

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*([KMBT]?)",
        text
    )

    if not match:
        return 0.0

    multiplier = {
        "": 1,
        "K": 1_000,
        "M": 1_000_000,
        "B": 1_000_000_000,
        "T": 1_000_000_000_000
    }

    return float(match.group(1)) * multiplier[match.group(2)]


def short_value(value):
    value = float(value or 0)

    for suffix, divider in (
        ("T", 1_000_000_000_000),
        ("B", 1_000_000_000),
        ("M", 1_000_000),
        ("K", 1_000)
    ):
        if abs(value) >= divider:
            return (
                f"{value / divider:.2f}"
                .rstrip("0")
                .rstrip(".")
                + suffix
            )

    return str(int(value))


def normalize_name(name):
    return re.sub(r"\s+", " ", str(name)).strip()


def compact_name(value):
    return re.sub(
        r"[^a-z0-9]+",
        "",
        unquote(str(value)).casefold()
    )


def name_matches(expected_name, text):
    expected = compact_name(expected_name)
    actual = compact_name(text)

    if not expected or not actual:
        return False

    return expected in actual


# ==================================================
# ITEM CATEGORIES
# ==================================================

def classify_item(name, rarity="", card_text=""):
    clean = normalize_name(name)
    lower = clean.casefold()

    if any(word.casefold() in lower for word in GAMEPASS_WORDS):
        return "Геймпассы"

    if lower in {x.casefold() for x in CUSTOM_MUTATION_NAMES}:
        return "Мутации"

    if lower in {x.casefold() for x in CUSTOM_SKIN_NAMES}:
        return "Скины"

    if clean in FRUITS or clean.replace(" ", "") in {
        x.replace(" ", "") for x in FRUITS
    }:
        return "Фрукты"

    if clean in MUTATION_NAMES or "mutation" in card_text.casefold():
        return "Мутации"

    return "Скины"


# ==================================================
# IMAGE HELPERS
# ==================================================

def normalized_image_key(url):
    if not url:
        return ""

    try:
        parts = urlsplit(url.strip())

        return urlunsplit((
            parts.scheme.casefold(),
            parts.netloc.casefold(),
            parts.path,
            "",
            ""
        ))

    except Exception:
        return url.strip().casefold()


def image_is_valid(url):
    if not url:
        return False

    low = str(url).casefold().strip()

    if not low.startswith(("http://", "https://", "/")):
        return False

    if low.startswith("data:"):
        return False

    if any(word in low for word in (
        "logo", "avatar", "flag", "banner",
        "sprite", "placeholder", "favicon"
    )):
        return False

    return True


def image_candidates(img):
    candidates = []

    for key in (
        "src",
        "data-src",
        "data-lazy-src",
        "data-original",
        "data-image",
        "data-lazy",
        "data-url"
    ):
        value = img.get(key)

        if value:
            candidates.append(str(value).strip())

    for key in ("srcset", "data-srcset"):
        srcset = img.get(key, "")

        if srcset:
            for part in str(srcset).split(","):
                candidate = part.strip().split(" ")[0].strip()

                if candidate:
                    candidates.append(candidate)

    result = []
    seen = set()

    for candidate in candidates:
        if candidate not in seen:
            seen.add(candidate)
            result.append(candidate)

    return result


def extract_image(card, expected_name=""):
    for img in card.find_all("img"):
        attrs_text = " ".join(
            str(img.get(k, ""))
            for k in ("alt", "title", "aria-label")
        )

        parent_text = ""

        if img.parent:
            parent_text = img.parent.get_text(" ", strip=True)

        matched = (
            name_matches(expected_name, attrs_text)
            or name_matches(expected_name, parent_text)
        )

        for candidate in image_candidates(img):
            full_url = urljoin(SITE, candidate)

            if not image_is_valid(full_url):
                continue

            path_text = urlsplit(full_url).path

            if (
                matched
                or name_matches(expected_name, path_text)
            ):
                return full_url

    return ""


def extract_detail_image(soup, page_url, expected_name):
    if not compact_name(expected_name):
        return ""

    for img in soup.find_all("img"):
        alt_text = " ".join(
            str(img.get(k, ""))
            for k in ("alt", "title", "aria-label")
        )

        parent_text = ""

        if img.parent:
            parent_text = img.parent.get_text(" ", strip=True)

        matched_by_text = (
            name_matches(expected_name, alt_text)
            or name_matches(expected_name, parent_text)
        )

        for candidate in image_candidates(img):
            full_url = urljoin(page_url, candidate)

            if not image_is_valid(full_url):
                continue

            path = urlsplit(full_url).path
            filename = path.rsplit("/", 1)[-1]

            matched_by_url = (
                name_matches(expected_name, filename)
                or name_matches(expected_name, path)
            )

            if matched_by_text or matched_by_url:
                return full_url

    # Проверяем CSS background-image.
    for tag in soup.find_all(True):
        style_text = tag.get("style", "")

        match = re.search(
            r"url\(['\"]?(.*?)['\"]?\)",
            style_text,
            re.I
        )

        if not match:
            continue

        candidate = match.group(1).strip()
        full_url = urljoin(page_url, candidate)

        if (
            image_is_valid(full_url)
            and name_matches(
                expected_name,
                urlsplit(full_url).path
            )
        ):
            return full_url

    return ""


def download_image_file(item):
    """
    Скачивает изображение на сервер.
    В item['image'] записывает локальный адрес.
    """

    source_url = item.get("image", "")

    if not source_url.startswith(("http://", "https://")):
        return False

    try:
        response = session.get(
            source_url,
            timeout=(6, 18),
            stream=True
        )

        response.raise_for_status()

        content_type = response.headers.get(
            "Content-Type", ""
        ).split(";")[0].strip().lower()

        data = bytearray()

        for chunk in response.iter_content(64 * 1024):
            if not chunk:
                continue

            data.extend(chunk)

            if len(data) > MAX_IMAGE_SIZE:
                response.close()
                return False

        response.close()

        if not data:
            return False

        # Проверяем формат по содержимому файла.
        raw = bytes(data)

        if raw.startswith(b"\xff\xd8\xff"):
            extension = ".jpg"
        elif raw.startswith(b"\x89PNG\r\n\x1a\n"):
            extension = ".png"
        elif raw.startswith(b"GIF87a") or raw.startswith(b"GIF89a"):
            extension = ".gif"
        elif raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
            extension = ".webp"
        elif len(raw) > 12 and raw[4:8] == b"ftyp":
            extension = ".avif"
        else:
            print(
                "Неизвестный формат изображения:",
                item.get("name"),
                content_type
            )
            return False

        IMAGE_DIR.mkdir(
            parents=True,
            exist_ok=True
        )

        filename = hashlib.sha256(
            source_url.encode("utf-8")
        ).hexdigest() + extension

        destination = IMAGE_DIR / filename

        if not destination.exists():
            temporary = destination.with_suffix(
                destination.suffix + ".tmp"
            )

            temporary.write_bytes(raw)
            temporary.replace(destination)

        item["image"] = (
            "/static/item_images/" + filename
        )

        return True

    except Exception as exc:
        print(
            f"Ошибка скачивания картинки "
            f"{item.get('name')}: {exc}"
        )
        return False


# ==================================================
# PARSE CARD
# ==================================================

def parse_card(marker):
    node = marker.parent
    selected = None

    for _ in range(12):
        if node is None:
            break

        text = node.get_text(" ", strip=True)

        markers = node.find_all(string=re.compile(
            r"Value from Blox Fruits Values", re.I
        ))

        item_links = []

        for link in node.find_all("a", href=True):
            href = link.get("href", "")

            if "/items/" in href:
                full = urljoin(
                    SITE,
                    href.split("?")[0]
                )

                if full not in item_links:
                    item_links.append(full)

        if len(markers) == 1 and len(item_links) == 1:
            value_match = re.search(
                r"([\d,.]+)\s*([KMBT])?\s+Value from Blox Fruits Values",
                text,
                re.I
            )

            if value_match:
                selected = (
                    node, text, item_links[0], value_match
                )
                break

        node = node.parent

    if not selected:
        return None

    card, text, item_page, value_match = selected

    slug = item_page.rstrip("/").split("/")[-1]

    name = " ".join(
        part.capitalize()
        for part in re.split(r"[-_]+", slug)
    )

    rarity_match = re.search(
        r"\b(Mythical|Legendary|Rare|Uncommon|Common)\b",
        text,
        re.I
    )

    if not name or not rarity_match:
        return None

    rarity = rarity_match.group(1).title()

    demand_match = re.search(
        r"Demand\s*(\d+)\s*/\s*10",
        text,
        re.I
    )

    want_match = re.search(
        r"([\d,]+)\s+want\b",
        text,
        re.I
    )

    trend_words = (
        "Pumped + Fluctuating", "Pumped + Lowering",
        "Doing Well", "Fluctuating", "Stable",
        "Underpaid", "Overpaid", "Declining",
        "Lowering", "Rising", "Pumped", "Recovering"
    )

    trend_pattern = r"\b(?:" + "|".join(
        re.escape(word)
        for word in sorted(trend_words, key=len, reverse=True)
    ) + r")\b"

    trend_match = re.search(
        trend_pattern,
        text,
        re.I
    )

    trend = trend_match.group(0) if trend_match else "Unknown"

    value = (
        value_match.group(1).replace(",", "")
        + (value_match.group(2) or "")
    )

    category = classify_item(name, rarity, text)
    image_url = extract_image(card, name)

    permanent_value = ""

    perm_match = re.search(
        r"Permanent\s+([\d,.]+\s*[KMBT]?)",
        text,
        re.I
    )

    if perm_match and number_value(perm_match.group(1)) > 0:
        permanent_value = perm_match.group(1).replace(" ", "")

    return {
        "name": name,
        "rarity": rarity,
        "value": value,
        "numeric": number_value(value),
        "demand": demand_match.group(1) if demand_match else "—",
        "wanted": (
            want_match.group(1).replace(",", "")
            if want_match else "—"
        ),
        "trend": trend,
        "category": category,
        "image": image_url,
        "image_page": item_page,
        "permanent_value": permanent_value,
        "source": "Blox Fruits Values"
    }


# ==================================================
# ITEM DETAILS
# ==================================================

def fetch_item_details(item):
    page_url = item.get("image_page")

    if not page_url:
        return None

    response = session.get(
        page_url,
        timeout=(6, 14)
    )

    response.raise_for_status()

    soup = BeautifulSoup(
        response.text,
        "html.parser"
    )

    page_text = soup.get_text(" ", strip=True)

    h1 = soup.find("h1")

    expected_name = item.get(
        "base_name",
        item["name"]
    )

    if h1:
        h1_name = normalize_name(
            h1.get_text(" ", strip=True)
        ).casefold()

        expected_normalized = normalize_name(
            expected_name
        ).casefold()

        if (
            expected_normalized not in h1_name
            and h1_name not in expected_normalized
        ):
            return None

    result = {}

    value_match = re.search(
        r"Value from Blox Fruits Values\s*(?:Image)?\s*([\d,.]+)\s*([KMBT]?)",
        page_text,
        re.I
    )

    if value_match:
        result["value"] = (
            value_match.group(1).replace(",", "")
            + value_match.group(2).upper()
        )

        result["numeric"] = number_value(
            result["value"]
        )

    demand_match = re.search(
        r"\bDemand\s*(\d+)\s*/\s*10\b",
        page_text,
        re.I
    )

    if demand_match:
        result["demand"] = demand_match.group(1)

    trend_words = (
        "Pumped + Fluctuating", "Pumped + Lowering",
        "Doing Well", "Fluctuating", "Stable",
        "Underpaid", "Overpaid", "Declining",
        "Lowering", "Rising", "Pumped", "Recovering"
    )

    trend_pattern = r"\bTrend\s+(" + "|".join(
        re.escape(word)
        for word in sorted(trend_words, key=len, reverse=True)
    ) + r")\b"

    trend_match = re.search(
        trend_pattern,
        page_text,
        re.I
    )

    if trend_match:
        raw = trend_match.group(1)

        result["trend"] = next(
            (
                word for word in trend_words
                if word.casefold() == raw.casefold()
            ),
            raw
        )

    else:
        change_match = re.search(
            r"([+−-]\s*\d+(?:[.,]\d+)?)%\s*7d",
            page_text,
            re.I
        )

        if change_match:
            change = float(
                change_match.group(1)
                .replace(" ", "")
                .replace(",", ".")
                .replace("−", "-")
            )

            result["trend"] = (
                "Rising" if change > 0
                else "Declining" if change < 0
                else "Stable"
            )

    image_url = extract_detail_image(
        soup,
        page_url,
        expected_name
    )

    if image_url:
        result["image"] = image_url

    return result


# ==================================================
# DUPLICATE IMAGE CHECK
# ==================================================

def remove_duplicate_images(data):
    """
    Не допускаем одну картинку у разных предметов.
    Обычный фрукт и Permanent-фрукт могут использовать
    одну картинку.
    """

    owners = {}

    for item in data:
        url = item.get("image", "")

        if not url:
            continue

        key = normalized_image_key(url)

        if not key:
            item["image"] = ""
            continue

        base_name = item.get(
            "base_name",
            item.get("name", "")
        ).casefold()

        if key not in owners:
            owners[key] = base_name

        elif owners[key] != base_name:
            item["image"] = ""

    return data


# ==================================================
# DOWNLOAD ALL VALUES + IMAGES
# ==================================================

def download_values(progress_callback=None):
    collected_links = {}
    errors = []

    def report(stage, fraction):
        if progress_callback:
            try:
                progress_callback(
                    stage,
                    max(0.0, min(0.999, float(fraction)))
                )
            except Exception:
                pass

    report(
        "Подключаемся к сайту Blox Fruits Values…",
        0.02
    )

    # Получаем список предметов.
    for page in range(1, 5):
        try:
            if page == 1:
                page_url = VALUES_URL

                response = session.get(
                    page_url,
                    timeout=(6, 16)
                )
            else:
                response = session.get(
                    VALUES_URL,
                    params={"page": page},
                    timeout=(6, 16)
                )

            response.raise_for_status()

            page_soup = BeautifulSoup(
                response.text,
                "html.parser"
            )

            found_on_page = 0

            for link in page_soup.find_all("a", href=True):
                href = (
                    link.get("href", "")
                    .split("?")[0]
                    .rstrip("/")
                )

                if not re.search(
                    r"/items/[^/]+$",
                    href,
                    re.I
                ):
                    continue

                item_page = urljoin(SITE, href)
                slug = href.rsplit("/", 1)[-1]

                link_text = normalize_name(
                    link.get_text(" ", strip=True)
                )

                rarity_match = re.search(
                    r"\b(Mythical|Legendary|Rare|Uncommon|Common)\b",
                    link_text,
                    re.I
                )

                if rarity_match:
                    name = normalize_name(
                        link_text[:rarity_match.start()]
                        .rstrip(" ,·-")
                    )

                    rarity = rarity_match.group(1).title()

                else:
                    name = " ".join(
                        part.capitalize()
                        for part in re.split(r"[-_]+", slug)
                    )

                    rarity = ""

                if not name:
                    name = " ".join(
                        part.capitalize()
                        for part in re.split(r"[-_]+", slug)
                    )

                key = item_page.casefold()

                if key not in collected_links:
                    collected_links[key] = {
                        "name": name,
                        "rarity": rarity,
                        "image_page": item_page,
                        "image": "",
                        "value": "",
                        "numeric": 0,
                        "demand": "—",
                        "wanted": "—",
                        "trend": "Unknown",
                        "category": classify_item(
                            name,
                            rarity,
                            link_text
                        ),
                        "permanent_value": "",
                        "source": "Blox Fruits Values"
                    }

                    found_on_page += 1

            if found_on_page == 0:
                errors.append(
                    f"Страница списка {page}: "
                    "ссылки на предметы не найдены"
                )

        except Exception as exc:
            errors.append(
                f"Страница списка {page}: {exc}"
            )

        report(
            f"Читаем каталог: страница {page} из 4",
            0.03 + page * 0.018
        )

    # Пользовательские предметы.
    requested_items = {
        "Galaxy Empyrean Kitsune": "galaxy-empyrean-kitsune",
        "Crimson Empyrean Kitsune": "crimson-empyrean-kitsune",
        "Ember West Dragon": "ember-west-dragon",
        "Runic Fiend": "runic-fiend",
        "Runic Yeti": "runic-yeti",
        "Green Lightning": "green-lightning",
        "Yellow Lightning": "yellow-lightning",
        "Purple Lightning": "purple-lightning",
        "Red Lightning": "red-lightning"
    }

    for requested_name, slug in requested_items.items():
        item_page = f"{SITE}/items/{slug}"

        collected_links.setdefault(
            item_page.casefold(),
            {
                "name": requested_name,
                "rarity": "Limited",
                "image_page": item_page,
                "image": "",
                "value": "",
                "numeric": 0,
                "demand": "—",
                "wanted": "—",
                "trend": "Unknown",
                "category": classify_item(
                    requested_name,
                    "Limited",
                    ""
                ),
                "permanent_value": "",
                "source": "Blox Fruits Values"
            }
        )

    if not collected_links:
        raise RuntimeError(
            "Сайт открылся, но в ответе не нашлись ссылки "
            "на предметы. Возможно, сайт временно ограничил "
            "запросы или вернул защитную страницу."
        )

    valid_items = []
    detail_total = max(1, len(collected_links))
    detail_done = 0

    report(
        f"Найдено предметов: {len(collected_links)}. "
        "Загружаем цены и спрос…",
        0.11
    )

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {
            pool.submit(fetch_item_details, item): item
            for item in collected_links.values()
        }

        for future in as_completed(futures):
            item = futures[future]

            try:
                details = future.result()

                if details is None:
                    errors.append(
                        f"Не удалось прочитать страницу: "
                        f"{item['name']}"
                    )
                    continue

                item.update(details)

                if (
                    not item.get("value")
                    or not item.get("numeric")
                ):
                    errors.append(
                        f"На странице нет числовой цены: "
                        f"{item['name']}"
                    )
                    continue

                if item.get("trend") in (None, "", "Unknown"):
                    item["trend"] = "Unknown"

                valid_items.append(item)

            except Exception as exc:
                errors.append(
                    f"{item['name']}: {exc}"
                )

            finally:
                detail_done += 1

                fraction = (
                    0.11
                    + 0.53 * (detail_done / detail_total)
                )

                report(
                    f"Загружаем предметы: "
                    f"{detail_done} из {detail_total}",
                    fraction
                )

    # Permanent-фрукты.
    fruit_items = [
        item for item in valid_items
        if item.get("category") == "Фрукты"
    ]

    permanent_jobs = []

    for fruit in fruit_items:
        perm_copy = fruit.copy()
        base_name = fruit["name"]

        perm_copy["base_name"] = base_name
        perm_copy["name"] = base_name
        perm_copy["category"] = "Пермы"
        perm_copy["form_type"] = "Permanent"
        perm_copy["permanent_value"] = ""

        perm_copy["image"] = fruit.get("image", "")

        perm_copy["image_page"] = (
            fruit["image_page"].split("?")[0]
            + "?form=Permanent."
        )

        permanent_jobs.append(perm_copy)

    perm_total = max(1, len(permanent_jobs))
    perm_done = 0

    if permanent_jobs:
        report(
            f"Проверяем Permanent-версии: "
            f"0 из {len(permanent_jobs)}",
            0.66
        )

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {
            pool.submit(fetch_item_details, item): item
            for item in permanent_jobs
        }

        for future in as_completed(futures):
            perm_item = futures[future]

            try:
                details = future.result()

                if (
                    not details
                    or not details.get("value")
                    or not details.get("numeric")
                ):
                    continue

                perm_item.update(details)
                perm_item["permanent_value"] = perm_item["value"]
                perm_item["category"] = "Пермы"

                valid_items.append(perm_item)

            except Exception:
                pass

            finally:
                perm_done += 1

                fraction = (
                    0.66
                    + 0.30 * (perm_done / perm_total)
                )

                report(
                    f"Проверяем Permanent-версии: "
                    f"{perm_done} из {len(permanent_jobs)}",
                    fraction
                )

    # Убираем дубликаты предметов.
    unique = {
        (
            item["name"].casefold(),
            item["category"]
        ): item
        for item in valid_items
    }

    if not unique:
        details = "; ".join(errors[:4])

        raise RuntimeError(
            "Ссылки на предметы найдены, но страницы "
            "предметов не удалось прочитать. "
            "Сайт мог временно ограничить запросы. "
            + (
                f"Подробности: {details}"
                if details else ""
            )
        )

    result = list(unique.values())

    # Старые локальные изображения для подстраховки.
    old_images = {}

    for old_item in load_cache():
        key = (
            str(old_item.get("name", "")).casefold(),
            str(old_item.get("category", "")).casefold()
        )

        old_image = old_item.get("image", "")

        if old_image.startswith("/static/item_images/"):
            old_images[key] = old_image

    # Убираем ошибочные повторы внешних ссылок.
    result = remove_duplicate_images(result)

    # Скачиваем реальные файлы изображений.
    image_jobs = [
        item for item in result
        if str(item.get("image", "")).startswith(
            ("http://", "https://")
        )
    ]

    image_total = max(1, len(image_jobs))
    image_done = 0
    image_success = 0

    report(
        f"Подготавливаем изображения: 0 из {len(image_jobs)}",
        0.965
    )

    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {
            pool.submit(download_image_file, item): item
            for item in image_jobs
        }

        for future in as_completed(futures):
            item = futures[future]

            try:
                if future.result():
                    image_success += 1

            except Exception as exc:
                print(
                    f"Ошибка изображения "
                    f"{item.get('name')}: {exc}"
                )

            finally:
                image_done += 1

                report(
                    f"Загружаем картинки: "
                    f"{image_done} из {len(image_jobs)}",
                    0.965 + 0.025 * (
                        image_done / image_total
                    )
                )

    # Если новая картинка не загрузилась,
    # используем старую локальную, если она существует.
    for item in result:
        if item.get("image", "").startswith(
            "/static/item_images/"
        ):
            continue

        key = (
            str(item.get("name", "")).casefold(),
            str(item.get("category", "")).casefold()
        )

        old_image = old_images.get(key)

        if old_image:
            filename = old_image.rsplit("/", 1)[-1]
            old_path = IMAGE_DIR / filename

            if old_path.is_file():
                item["image"] = old_image

        if not item.get("image", "").startswith(
            "/static/item_images/"
        ):
            item["image"] = ""

    report(
        f"Изображения обработаны: {image_success} загружено",
        0.995
    )

    return result, errors


# ==================================================
# FLASK SERVER + LOADING PROGRESS
# ==================================================

app = Flask(__name__, static_folder="static")

refresh_lock = threading.Lock()
progress_lock = threading.Lock()

last_error = ""

refresh_state = {
    "running": False,
    "stage": "Ожидание",
    "progress": 0.0,
    "started_at": None,
    "done": False,
    "error": "",
    "count": 0,
    "errors": []
}


def update_progress(stage, fraction):
    with progress_lock:
        refresh_state["stage"] = str(stage)
        refresh_state["progress"] = max(
            0.0,
            min(0.999, float(fraction))
        )


def refresh_worker():
    global items, last_error

    try:
        fresh, errors = download_values(
            progress_callback=update_progress
        )

        items = fresh
        save_cache(fresh)
        last_error = ""

        with progress_lock:
            refresh_state["stage"] = "Загрузка завершена!"
            refresh_state["progress"] = 1.0
            refresh_state["done"] = True
            refresh_state["count"] = len(fresh)
            refresh_state["errors"] = errors[:8]
            refresh_state["error"] = ""

    except Exception as exc:
        last_error = str(exc)

        with progress_lock:
            refresh_state["stage"] = "Не удалось обновить данные"
            refresh_state["error"] = str(exc)
            refresh_state["done"] = True

    finally:
        with progress_lock:
            refresh_state["running"] = False

        refresh_lock.release()


# ==================================================
# ROUTES
# ==================================================

@app.get("/")
def home():
    return send_from_directory("static", "index.html")


@app.get("/manifest.webmanifest")
def manifest():
    return send_from_directory(
        "static",
        "manifest.webmanifest"
    )


@app.get("/sw.js")
def service_worker():
    return send_from_directory(
        "static",
        "sw.js"
    )


@app.get("/api/items")
def api_items():
    cached = load_cache()

    return jsonify({
        "items": cached,
        "cached": bool(cached),
        "saved_at": cache_saved_at,
        "error": last_error
    })


@app.get("/api/progress")
def api_progress():
    with progress_lock:
        state = dict(refresh_state)

    elapsed = 0

    if state["started_at"] is not None:
        elapsed = round(
            time.time() - state["started_at"],
            1
        )

    state["elapsed"] = elapsed

    return jsonify(state)


@app.post("/api/refresh")
def api_refresh():
    if not refresh_lock.acquire(blocking=False):
        return jsonify({
            "ok": False,
            "started": False,
            "message": "Обновление уже выполняется."
        }), 409

    with progress_lock:
        refresh_state.update({
            "running": True,
            "stage": "Подключаемся к Blox Fruits Values...",
            "progress": 0.0,
            "started_at": time.time(),
            "done": False,
            "error": "",
            "count": 0,
            "errors": []
        })

    try:
        worker = threading.Thread(
            target=refresh_worker,
            daemon=True
        )

        worker.start()

    except Exception as exc:
        with progress_lock:
            refresh_state["running"] = False
            refresh_state["done"] = True
            refresh_state["error"] = str(exc)

        refresh_lock.release()

        return jsonify({
            "ok": False,
            "message": str(exc)
        }), 500

    return jsonify({
        "ok": True,
        "started": True,
        "message": "Обновление запущено."
    }), 202


# ==================================================
# START SERVER
# ==================================================

if __name__ == "__main__":
    IMAGE_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    print("BF Values открыт на http://0.0.0.0:8000")
    print("Локальные изображения:", IMAGE_DIR)
    print(
        "На телефоне открой IP-адрес этого ПК "
        "в той же Wi-Fi сети."
    )

    app.run(
        host="0.0.0.0",
        port=8000,
        threaded=True,
        debug=False
    )

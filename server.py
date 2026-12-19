# -*- coding: utf-8 -*-
"""BF Values mobile + desktop web server. Scrapes the same source as the V9 desktop app."""
# -*- coding: utf-8 -*-
"""
BF VALUES — Trading Assistant
Источник: https://bloxfruitsvalues.com/value-list

Установка зависимостей в терминале PyCharm:
pip install requests beautifulsoup4 pillow

Кэш цен хранится рядом со скриптом в bf_values_cache.json.
"""

import io
import re
import json
import time
import random
import threading
from urllib.parse import urljoin
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from bs4 import BeautifulSoup


SITE = "https://bloxfruitsvalues.com"
VALUES_URL = f"{SITE}/value-list"

BG = "#101522"
PANEL = "#1B2436"
CARD = "#263149"
CARD2 = "#202A3E"
ACCENT = "#A77BFF"
WHITE = "#F5F6FF"
MUTED = "#B9C4DA"
GREEN = "#49D6A0"
RED = "#FF7185"
YELLOW = "#FFD166"
FONT = "Segoe UI"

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
# Категории специальных предметов по пользовательской сортировке.
# Эти четыре предмета показываются в «Мутациях».
CUSTOM_MUTATION_NAMES = {
    "Runic Fiend", "Runic Yeti",
    "Galaxy Empyrean Kitsune", "Crimson Empyrean Kitsune",
    "Ember West Dragon"
}

# Эти три Lightning показываются в «Скинах», а не в «Мутациях».
CUSTOM_SKIN_NAMES = {
    "Green Lightning", "Yellow Lightning", "Purple Lightning", "Red Lightning"
}

MUTATION_NAMES = {
    "Hellfire Gas", "Fiend Yeti", "Werewolf",
    "Green Lightning", "Yellow Lightning", "Purple Lightning",
    "Red Lightning"
}
RARITIES = ("Mythical", "Legendary", "Rare", "Uncommon", "Common")

session = requests.Session()
session.headers.update({
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/130.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9"
})

items = []
photo_cache = {}
photo_in_progress = set()
give_items = []
get_items = []
loading = False
loading_started_at = 0.0
loading_tip_index = 0
loading_tip_order = []
loading_tip_job = None
loading_progress_fraction = 0.0

# Локальный кэш: список появляется сразу, а свежие цены обновляются в фоне.
CACHE_FILE = Path(__file__).resolve().with_name("bf_values_cache.json")
CACHE_MAX_AGE = 15 * 60  # 15 минут


def load_cache():
    global cache_saved_at
    try:
        if not CACHE_FILE.exists():
            return []
        payload = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        cached_items = payload.get("items", [])
        cache_saved_at = float(payload.get("saved_at", 0))
        if not isinstance(cached_items, list):
            return []
        return [
            item for item in cached_items
            if isinstance(item, dict) and item.get("name") and item.get("value")
        ]
    except Exception:
        cache_saved_at = 0
        return []


def save_cache(data):
    try:
        payload = {"saved_at": time.time(), "items": data}
        temporary = CACHE_FILE.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8"
        )
        temporary.replace(CACHE_FILE)
    except Exception:
        # Ошибка кэша не должна ломать интерфейс или обновление цен.
        pass


cache_saved_at = 0
items = load_cache()


def number_value(value):
    """Преобразует 340M / 2.88B / 5K в число для сортировки и расчётов."""
    if value is None:
        return 0.0
    text = str(value).upper().replace(",", "").strip()
    match = re.search(r"(\d+(?:\.\d+)?)\s*([KMBT]?)", text)
    if not match:
        return 0.0
    multiplier = {"": 1, "K": 1_000, "M": 1_000_000,
                  "B": 1_000_000_000, "T": 1_000_000_000_000}
    return float(match.group(1)) * multiplier[match.group(2)]


def short_value(value):
    value = float(value or 0)
    for suffix, divider in (
        ("T", 1_000_000_000_000), ("B", 1_000_000_000),
        ("M", 1_000_000), ("K", 1_000)
    ):
        if abs(value) >= divider:
            return f"{value / divider:.2f}".rstrip("0").rstrip(".") + suffix
    return str(int(value))


def normalize_name(name):
    return re.sub(r"\s+", " ", str(name)).strip()


def classify_item(name, rarity="", card_text=""):
    """Определяет категорию с учётом пользовательских переносов."""
    clean = normalize_name(name)
    lower = clean.casefold()

    if any(word.casefold() in lower for word in GAMEPASS_WORDS):
        return "Геймпассы"

    # Сначала применяем точные исключения, чтобы текст сайта не перезаписывал категорию.
    custom_mutations = {x.casefold() for x in CUSTOM_MUTATION_NAMES}
    custom_skins = {x.casefold() for x in CUSTOM_SKIN_NAMES}

    if lower in custom_mutations:
        return "Мутации"

    if lower in custom_skins:
        return "Скины"

    if clean in FRUITS or clean.replace(" ", "") in {
        x.replace(" ", "") for x in FRUITS
    }:
        return "Фрукты"

    if clean in MUTATION_NAMES or "mutation" in card_text.casefold():
        return "Мутации"

    # Остальные нефруктовые limited-предметы относятся к скинам.
    return "Скины"


def extract_image(card, expected_name=""):
    """Ищет только картинку, которая относится к названию предмета."""
    expected = re.sub(r"[^a-z0-9]+", "", expected_name.casefold())
    candidates = []

    for image in card.find_all("img"):
        attrs = " ".join(str(image.get(key, "")) for key in
                         ("alt", "title", "src", "data-src",
                          "data-lazy-src", "data-original", "data-image"))
        normalized = re.sub(r"[^a-z0-9]+", "", attrs.casefold())

        urls = [
            image.get("src"), image.get("data-src"),
            image.get("data-lazy-src"), image.get("data-original"),
            image.get("data-image")
        ]
        if image.get("srcset"):
            urls.append(image.get("srcset", "").split(",")[0].strip().split(" ")[0])

        for candidate in urls:
            if not candidate or candidate.startswith("data:"):
                continue
            full_url = urljoin(SITE, candidate)
            low = full_url.casefold()
            if any(word in low for word in
                   ("logo", "avatar", "flag", "banner", "sprite", "placeholder")):
                continue
            if expected and expected in normalized:
                candidates.append(full_url)

    if candidates:
        return candidates[0]

    for tag in card.find_all(True):
        style_text = tag.get("style", "")
        match = re.search(r"url\((.*?)\)", style_text, re.I)
        if match:
            url = match.group(1).strip().strip("'\"")
            normalized_url = re.sub(r"[^a-z0-9]+", "", url.casefold())
            if expected and expected in normalized_url:
                return urljoin(SITE, url)
    return ""


def parse_card(marker):
    """Находит строго одну карточку предмета, не захватывая сводку страницы."""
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
                full = urljoin(SITE, href.split("?")[0])
                if full not in item_links:
                    item_links.append(full)

        # У карточки ровно один маркер цены и одна ссылка на предмет.
        if len(markers) == 1 and len(item_links) == 1:
            value_match = re.search(
                r"([\d,.]+)\s*([KMBT])?\s+Value from Blox Fruits Values",
                text, re.I
            )
            if value_match:
                selected = (node, text, item_links[0], value_match)
                break
        node = node.parent

    if not selected:
        return None

    card, text, item_page, value_match = selected
    slug = item_page.rstrip("/").split("/")[-1]
    name = " ".join(part.capitalize() for part in re.split(r"[-_]+", slug))
    rarity_match = re.search(
        r"\b(Mythical|Legendary|Rare|Uncommon|Common)\b", text, re.I
    )
    if not name or not rarity_match:
        return None
    rarity = rarity_match.group(1).title()

    demand_match = re.search(r"Demand\s*(\d+)\s*/\s*10", text, re.I)
    want_match = re.search(r"([\d,]+)\s+want\b", text, re.I)

    trend_words = (
        "Pumped + Fluctuating", "Pumped + Lowering", "Doing Well",
        "Fluctuating", "Stable", "Underpaid", "Overpaid",
        "Declining", "Lowering", "Rising", "Pumped", "Recovering"
    )
    trend_pattern = r"\b(?:" + "|".join(
        re.escape(word) for word in sorted(trend_words, key=len, reverse=True)
    ) + r")\b"
    trend_match = re.search(trend_pattern, text, re.I)
    trend = trend_match.group(0) if trend_match else "Unknown"

    value = value_match.group(1).replace(",", "") + (value_match.group(2) or "")
    category = classify_item(name, rarity, text)

    # Ищем картинку только в пределах карточки и только если она похожа на этот предмет.
    image_url = extract_image(card, name)

    permanent_value = ""
    perm_match = re.search(
        r"Permanent\s+([\d,.]+\s*[KMBT]?)", text, re.I
    )
    if perm_match and number_value(perm_match.group(1)) > 0:
        permanent_value = perm_match.group(1).replace(" ", "")

    return {
        "name": name,
        "rarity": rarity,
        "value": value,
        "numeric": number_value(value),
        "demand": demand_match.group(1) if demand_match else "—",
        "wanted": want_match.group(1).replace(",", "") if want_match else "—",
        "trend": trend,
        "category": category,
        "image": image_url,
        "image_page": item_page,
        "permanent_value": permanent_value,
        "source": "Blox Fruits Values"
    }



def fetch_item_details(item):
    """Берёт цену, спрос, тренд и изображение с личной страницы именно этого предмета."""
    page_url = item.get("image_page")
    if not page_url:
        return None
    response = session.get(page_url, timeout=(6, 14))
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    page_text = soup.get_text(" ", strip=True)

    # Проверяем, что открылась страница нужного предмета, а не соседняя карточка.
    h1 = soup.find("h1")
    if h1:
        h1_name = re.sub(r"^#+\s*", "", h1.get_text(" ", strip=True)).casefold()
        expected_name = item.get("base_name", item["name"]).casefold()
        if expected_name not in h1_name and h1_name not in expected_name:
            return None

    result = {}
    value_match = re.search(
        r"Value from Blox Fruits Values\s*(?:Image)?\s*([\d,.]+)\s*([KMBT]?)",
        page_text, re.I
    )
    if value_match:
        result["value"] = value_match.group(1).replace(",", "") + value_match.group(2).upper()
        result["numeric"] = number_value(result["value"])

    demand_match = re.search(r"\bDemand\s*(\d+)\s*/\s*10\b", page_text, re.I)
    if demand_match:
        result["demand"] = demand_match.group(1)

    trend_words = (
        "Pumped + Fluctuating", "Pumped + Lowering", "Doing Well",
        "Fluctuating", "Stable", "Underpaid", "Overpaid",
        "Declining", "Lowering", "Rising", "Pumped", "Recovering"
    )
    trend_pattern = r"\bTrend\s+(" + "|".join(
        re.escape(word) for word in sorted(trend_words, key=len, reverse=True)
    ) + r")\b"
    trend_match = re.search(trend_pattern, page_text, re.I)
    if trend_match:
        raw = trend_match.group(1)
        result["trend"] = next((w for w in trend_words if w.casefold() == raw.casefold()), raw)
    else:
        # Запасной вариант: знак изменения за 7 дней, если страница его показывает.
        change_match = re.search(r"([+−-]\s*\d+(?:[.,]\d+)?)%\s*7d", page_text, re.I)
        if change_match:
            change = float(change_match.group(1).replace(" ", "").replace(",", ".").replace("−", "-"))
            result["trend"] = "Rising" if change > 0 else "Declining" if change < 0 else "Stable"

    # Сначала точное изображение предмета по alt/title, затем Open Graph.
    expected = re.sub(r"[^a-z0-9]+", "", item["name"].casefold())
    image_url = ""
    for img in soup.find_all("img"):
        alt = " ".join(str(img.get(k, "")) for k in ("alt", "title"))
        alt_norm = re.sub(r"[^a-z0-9]+", "", alt.casefold())
        if expected and expected in alt_norm:
            candidates = [img.get("src"), img.get("data-src"), img.get("data-lazy-src"), img.get("data-original")]
            if img.get("srcset"):
                candidates.append(img.get("srcset", "").split(",")[-1].strip().split(" ")[0])
            image_url = next((urljoin(page_url, u) for u in candidates if u and not u.startswith("data:")), "")
            if image_url:
                break

    if not image_url:
        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            candidate = urljoin(page_url, og["content"])
            if not any(x in candidate.casefold() for x in ("logo", "avatar", "banner", "sprite")):
                image_url = candidate
    if image_url:
        result["image"] = image_url

    # Не возвращаем пустой результат, чтобы вызывающая сторона могла отличить ошибку.
    return result


def download_values(progress_callback=None):
    """
    Загружает предметы по ссылкам /items/... с каждой страницы списка.
    Новый сайт изменил вложенность карточек, поэтому не полагаемся на старую
    структуру HTML и не можем случайно присвоить Spider цену соседнего фрукта.
    """
    collected_links = {}
    errors = []

    def report(stage, fraction):
        if progress_callback:
            try:
                progress_callback(stage, max(0.0, min(0.99, float(fraction))))
            except Exception:
                pass

    report("Подключаемся к сайту Blox Fruits Values…", 0.02)

    for page in range(1, 5):
        try:
            if page == 1:
                page_url = VALUES_URL
                response = session.get(page_url, timeout=(6, 16))
            else:
                response = session.get(
                    VALUES_URL, params={"page": page}, timeout=(6, 16)
                )
            response.raise_for_status()
            page_soup = BeautifulSoup(response.text, "html.parser")

            found_on_page = 0
            for link in page_soup.find_all("a", href=True):
                href = link.get("href", "").split("?")[0].rstrip("/")
                if not re.search(r"/items/[^/]+$", href, re.I):
                    continue

                item_page = urljoin(SITE, href)
                slug = href.rsplit("/", 1)[-1]
                link_text = normalize_name(link.get_text(" ", strip=True))

                # В ссылке сайта обычно написано "West Dragon, Mythical".
                rarity_match = re.search(
                    r"\b(Mythical|Legendary|Rare|Uncommon|Common)\b",
                    link_text, re.I
                )
                if rarity_match:
                    name = normalize_name(
                        link_text[:rarity_match.start()].rstrip(" ,·-")
                    )
                    rarity = rarity_match.group(1).title()
                else:
                    name = " ".join(
                        part.capitalize() for part in re.split(r"[-_]+", slug)
                    )
                    rarity = ""

                if not name:
                    name = " ".join(
                        part.capitalize() for part in re.split(r"[-_]+", slug)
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
                        "category": classify_item(name, rarity, link_text),
                        "permanent_value": "",
                        "source": "Blox Fruits Values"
                    }
                    found_on_page += 1

            if found_on_page == 0:
                errors.append(
                    f"Страница списка {page}: ссылки на предметы не найдены"
                )

        except Exception as exc:
            errors.append(f"Страница списка {page}: {exc}")

        report(f"Читаем каталог: страница {page} из 4", 0.03 + page * 0.018)

    # Предметы, которые пользователь попросил обязательно включить.
    # Их отдельные страницы содержат актуальные цену, спрос, тренд и изображение.
    requested_items = {
        "Galaxy Empyrean Kitsune": "galaxy-empyrean-kitsune",
        "Crimson Empyrean Kitsune": "crimson-empyrean-kitsune",
        "Ember West Dragon": "ember-west-dragon",
        "Runic Fiend": "runic-fiend",
        "Runic Yeti": "runic-yeti",
        "Green Lightning": "green-lightning",
        "Yellow Lightning": "yellow-lightning",
        "Purple Lightning": "purple-lightning",
        "Red Lightning": "red-lightning",
    }
    for requested_name, slug in requested_items.items():
        item_page = f"{SITE}/items/{slug}"
        collected_links.setdefault(item_page.casefold(), {
            "name": requested_name,
            "rarity": "Limited",
            "image_page": item_page,
            "image": "",
            "value": "",
            "numeric": 0,
            "demand": "—",
            "wanted": "—",
            "trend": "Unknown",
            "category": classify_item(requested_name, "Limited", ""),
            "permanent_value": "",
            "source": "Blox Fruits Values"
        })

    if not collected_links:
        raise RuntimeError(
            "Сайт открылся, но в ответе не нашлись ссылки на предметы. "
            "Возможно, сайт временно ограничил запросы или вернул защитную страницу. "
            "Попробуй нажать «Обновить» чуть позже."
        )

    valid_items = []
    detail_total = max(1, len(collected_links))
    detail_done = 0
    report(f"Найдено предметов: {len(collected_links)}. Загружаем цены и спрос…", 0.11)
    # Небольшое число одновременных запросов снижает вероятность временной блокировки.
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
                    errors.append(f"Не удалось прочитать страницу: {item['name']}")
                    continue

                item.update(details)
                if not item.get("value") or not item.get("numeric"):
                    errors.append(f"На странице нет числовой цены: {item['name']}")
                    continue

                # Неизвестный тренд не подменяем догадкой.
                if item.get("trend") in (None, "", "Unknown"):
                    item["trend"] = "Unknown"

                valid_items.append(item)

            except Exception as exc:
                errors.append(f"{item['name']}: {exc}")
            finally:
                detail_done += 1
                fraction = 0.11 + 0.53 * (detail_done / detail_total)
                report(f"Загружаем предметы: {detail_done} из {detail_total}", fraction)

    # Для каждого фрукта отдельно открываем форму Permanent на той же странице.
    # Так цена, спрос, тренд и изображение берутся из источника, а не угадываются.
    fruit_items = [item for item in valid_items if item.get("category") == "Фрукты"]
    permanent_jobs = []
    for fruit in fruit_items:
        perm_copy = fruit.copy()
        base_name = fruit["name"]
        perm_copy["base_name"] = base_name
        perm_copy["name"] = base_name
        perm_copy["category"] = "Пермы"
        perm_copy["form_type"] = "Permanent"
        perm_copy["permanent_value"] = ""
        perm_copy["image"] = ""
        perm_copy["image_page"] = fruit["image_page"].split("?")[0] + "?form=Permanent."
        permanent_jobs.append(perm_copy)

    perm_total = max(1, len(permanent_jobs))
    perm_done = 0
    if permanent_jobs:
        report(f"Проверяем Permanent-версии: 0 из {len(permanent_jobs)}", 0.66)
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {pool.submit(fetch_item_details, item): item for item in permanent_jobs}
        for future in as_completed(futures):
            perm_item = futures[future]
            try:
                details = future.result()
                if not details or not details.get("value") or not details.get("numeric"):
                    continue
                perm_item.update(details)
                perm_item["permanent_value"] = perm_item["value"]
                # Изображение оставляем с той же страницы формы Permanent.
                perm_item["category"] = "Пермы"
                valid_items.append(perm_item)
            except Exception:
                # Если у конкретного фрукта нет опубликованной perm-формы, не подставляем обычную цену.
                continue
            finally:
                perm_done += 1
                fraction = 0.66 + 0.32 * (perm_done / perm_total)
                report(f"Проверяем Permanent-версии: {perm_done} из {len(permanent_jobs)}", fraction)

    unique = {(item["name"].casefold(), item["category"]): item for item in valid_items}
    if not unique:
        details = "; ".join(errors[:4])
        raise RuntimeError(
            "Ссылки на предметы найдены, но страницы предметов не удалось "
            "прочитать. Сайт мог временно ограничить запросы. "
            + (f"Подробности: {details}" if details else "")
        )

    return list(unique.values()), errors


from flask import Flask, jsonify, send_from_directory
from pathlib import Path
import threading

app = Flask(__name__, static_folder="static")
refresh_lock = threading.Lock()
last_error = ""

@app.get("/")
def home():
    return send_from_directory("static", "index.html")

@app.get("/api/items")
def api_items():
    cached = load_cache()
    return jsonify({"items": cached, "cached": bool(cached), "saved_at": cache_saved_at, "error": last_error})

@app.post("/api/refresh")
def api_refresh():
    global items, last_error
    if not refresh_lock.acquire(blocking=False):
        return jsonify({"ok": False, "message": "Обновление уже выполняется."}), 409
    try:
        fresh, errors = download_values()
        items = fresh
        save_cache(fresh)
        last_error = ""
        return jsonify({"ok": True, "items": fresh, "errors": errors[:8], "count": len(fresh)})
    except Exception as exc:
        last_error = str(exc)
        return jsonify({"ok": False, "message": last_error}), 500
    finally:
        refresh_lock.release()

@app.get("/manifest.webmanifest")
def manifest():
    return send_from_directory("static", "manifest.webmanifest")

@app.get("/sw.js")
def service_worker():
    return send_from_directory("static", "sw.js")

if __name__ == "__main__":
    print("BF Values открыт на http://0.0.0.0:8000")
    print("На телефоне откройте IP-адрес этого ПК в той же Wi-Fi сети, например http://192.168.1.10:8000")
    app.run(host="0.0.0.0", port=8000, threaded=True)

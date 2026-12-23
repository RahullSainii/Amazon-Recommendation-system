"""Curated storefront collections over the same product keys used by ALS."""
from functools import lru_cache
import re
from itertools import zip_longest

from catalog import bundled_products, _filtered

RULES = {
    "computers": r"keyboards?|trackballs?|wireless mouse|gaming mouse|computer mouse|laptops?|desktop pc|monitors?",
    "audio": r"headphones?|headsets?|earbuds?|earphones?|speakers?|soundbars?|microphones?",
    "mobile": r"iphone|smartphones?|android phones?|samsung galaxy|apple watch|ipad|cell phones?|usb[ -]c|type[ -]c|wireless charging|lightning cable",
    "storage": r"ssd|solid state drive|hard drive|flash drive|microsd(?:xc|hc)?|sd cards?|memory cards?",
    "charging": r"power banks?|wall chargers?|charging stations?|chargers?|charging cables?|power adapters?",
    "games": None,
}
PATTERNS = {key: re.compile(r"\b(?:" + pattern + r")\b", re.I)
            for key, pattern in RULES.items() if pattern}
GAMING = re.compile(r"\b(?:xbox|playstation|ps[1-5]|nintendo|switch|gaming|gamepads?|controllers?|n64|psp|vita|wii|3ds|oculus|vr|quest|gamecube|psvr)\b", re.I)


@lru_cache(maxsize=1)
def collections():
    groups = {name: [] for name in RULES}
    for product in bundled_products().values():
        title = product["product_name"]
        for key, pattern in PATTERNS.items():
            match = pattern.search(title)
            if not match or match.start() > 100:
                continue
            if key == "mobile" and (GAMING.search(title) or re.search(r"joystick|game ?pad|ink cartridge|mouse|back button|steam deck|game boy", title, re.I)):
                continue
            if key == "audio" and re.search(r"\b(vr|virtual reality|controllers?|gamepads?)\b", title, re.I):
                continue
            groups[key].append(product)
            break
        else:
            if product.get("category") == "Video Games":
                groups["games"].append(product)
    for key, group in groups.items():
        group.sort(key=lambda p: (
            key != "games" and bool(GAMING.search(p["product_name"])),
            key != "games" and PATTERNS[key].search(p["product_name"]).start() > 40,
            not bool(p.get("img_link")), not bool(p.get("discounted_price")),
            -int(p.get("rating_count", 0))))
    return groups


@lru_cache(maxsize=6)
def department_ids(key):
    return frozenset(p["product_id"] for p in collections()[key])


def department_page(key, offset, limit, search="", price=0, rating=0):
    items = _filtered(collections()[key], search.lower(), "", price, rating)
    return items[offset:offset + limit], len(items)


def mixed_picks(limit, excluded, preferred=()):
    groups = collections()
    choices = [key for key in groups if key in preferred] or list(groups)
    result = []
    seen = set(excluded)
    for row in zip_longest(*(groups[key] for key in choices)):
        for p in row:
            if p and p["product_id"] not in seen:
                result.append(dict(p, rec_strategy="popular_by_section"))
                seen.add(p["product_id"])
                if len(result) == limit:
                    return result
    return result

"""Разбор дампа `uiautomator dump`.

Дамп — ненадёжный источник: он пустеет на экране блокировки, на `FLAG_SECURE`
и на системных диалогах, где `uiautomator` отвечает `ERROR: null root node`.
Поэтому парсер никогда не бросает исключений: нет иерархии — значит `Screen`
с `xml=""` и пустыми узлами, а вызывающий код решает, что делать дальше.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable

from .base import Node, Screen

_HIERARCHY_OPEN = "<hierarchy"
_HIERARCHY_CLOSE = "</hierarchy>"
_XML_DECL = "<?xml"

_BOUNDS_RE = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")

# Коммерческий узел: рекламный контейнер. Обычный WebView сам по себе не считается
# коммерцией: в прогоне №10 игра «5 букв» рисовала в WebView весь интерфейс, и запрет
# на предка-WebView отклонял каждый тап, включая клавиши собственной клавиатуры.
AD_CLASSES = ("AdView", "NativeAd", "AdContainer", "AdBanner")
AD_ID_RE = re.compile(r"(?i)(^|[._/-])(ads?|advert|adview|adcontainer|adsplace|banner)([._/-]|$)")
AD_MARKER_RE = re.compile(r"(?i)\b(реклама|advertisement|sponsored|adchoices)\b")
CURRENCY_RE = re.compile(r"₽|₸|\bBYN\b|\d+\s*₽", re.IGNORECASE)
COMMERCIAL_WORDS_RE = re.compile(r"\b(купить|подписаться|оплатить)\b", re.IGNORECASE)

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+7|8)[\s\-()]{0,3}\d{3}[\s\-()]{0,3}\d{3}[\s\-()]{0,3}\d{2}[\s\-()]{0,3}\d{2}(?!\d)"
)
_PII_WORDS = ("кошелёк", "покупки", "аккаунт")


def extract_xml(raw: str) -> str:
    """Вырезает иерархию из сырого вывода `uiautomator dump`.

    В выводе бывает шум до и после XML («UI hierchary dumped to: /dev/tty»),
    а при неудаче — только `ERROR: null root node`. В последнем случае, как и
    при обрезанном дампе, возвращается пустая строка.
    """
    if not raw:
        return ""
    start = raw.find(_HIERARCHY_OPEN)
    if start < 0:
        return ""
    decl = raw.rfind(_XML_DECL, 0, start)
    if decl >= 0:
        start = decl
    end = raw.find(_HIERARCHY_CLOSE, start)
    if end < 0:
        return ""
    return raw[start : end + len(_HIERARCHY_CLOSE)]


def _bounds(raw: str) -> tuple[int, int, int, int]:
    match = _BOUNDS_RE.search(raw or "")
    if not match:
        return (0, 0, 0, 0)
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)), int(match.group(4)))


def _node(element: ET.Element, class_name: str, ancestors: tuple[str, ...]) -> Node:
    return Node(
        text=element.get("text", "") or "",
        desc=element.get("content-desc", "") or "",
        resource_id=element.get("resource-id", "") or "",
        class_name=class_name,
        package=element.get("package", "") or "",
        clickable=element.get("clickable", "") == "true",
        password=element.get("password", "") == "true",
        bounds=_bounds(element.get("bounds", "")),
        ancestors=ancestors,
    )


def parse_nodes(xml: str) -> tuple[Node, ...]:
    """Строит узлы из готовой иерархии; мусор даёт пустой кортеж."""
    if not xml:
        return ()
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return ()

    nodes: list[Node] = []

    def walk(element: ET.Element, ancestors: tuple[str, ...]) -> None:
        for child in element:
            class_name = child.get("class", "") or ""
            nodes.append(_node(child, class_name, ancestors))
            walk(child, ancestors + (class_name,) if class_name else ancestors)

    walk(root, ())
    return tuple(nodes)


def parse_dump(raw: str) -> tuple[Node, ...]:
    """Узлы из сырого вывода `uiautomator dump`, включая шум вокруг XML."""
    return parse_nodes(extract_xml(raw))


def texts_of(nodes: Iterable[Node]) -> tuple[str, ...]:
    """Инвентарь текстов дампа: `text` и `content-desc` в порядке обхода."""
    seen: set[str] = set()
    out: list[str] = []
    for node in nodes:
        for value in (node.text, node.desc):
            value = value.strip()
            if value and value not in seen:
                seen.add(value)
                out.append(value)
    return tuple(out)


def foreground_package(nodes: Iterable[Node]) -> str:
    """Пакет верхнего окна: первый узел в порядке обхода с непустым `package`."""
    for node in nodes:
        if node.package:
            return node.package
    return ""


def make_screen(png: bytes, raw_xml: str, foreground: str = "", width: int = 0, height: int = 0) -> Screen:
    """Собирает `Screen` из сырого дампа, не бросая исключений на мусоре."""
    xml = extract_xml(raw_xml)
    nodes = parse_nodes(xml)
    return Screen(
        png=png,
        xml=xml,
        nodes=nodes,
        texts=texts_of(nodes),
        foreground=foreground or foreground_package(nodes),
        width=width,
        height=height,
    )


def empty_screen(width: int = 0, height: int = 0, foreground: str = "", png: bytes = b"") -> Screen:
    """Экран без иерархии: дамп не снялся."""
    return Screen(png=png, xml="", nodes=(), texts=(), foreground=foreground, width=width, height=height)


def find_button(screen: Screen, labels: Iterable[str], package: str | None = None) -> Node | None:
    """Ищет кнопку по точному совпадению `text` или `content-desc`.

    Подстрока не подходит: «Скачать приложение» не считается кнопкой «Скачать».
    Узлы с вырожденными границами отбрасываются — по ним нельзя тапнуть.
    При нескольких совпадениях берётся первое нажимаемое.
    """
    wanted = {label.strip() for label in labels if label and label.strip()}
    if not wanted:
        return None
    matches: list[Node] = []
    for node in screen.nodes:
        if package is not None and node.package != package:
            continue
        values = {node.text.strip(), node.desc.strip()} - {""}
        if not values & wanted:
            continue
        left, top, right, bottom = node.bounds
        if right <= left or bottom <= top:
            continue
        matches.append(node)
    if not matches:
        return None
    for node in matches:
        if node.clickable:
            return node
    return matches[0]


def is_commercial(node: Node) -> bool:
    """Узел внутри рекламного контейнера: предок или сам узел с классом рекламы."""
    for class_name in (*node.ancestors, node.class_name):
        if any(marker in class_name for marker in AD_CLASSES):
            return True
    return False


def _subtree_values(element: ET.Element) -> tuple[str, str]:
    texts: list[str] = []
    ids: list[str] = []
    for node in element.iter():
        texts.append(node.get("text", "") or "")
        texts.append(node.get("content-desc", "") or "")
        ids.append(node.get("resource-id", "") or "")
    return " ".join(texts), " ".join(ids)


def blocked_regions(screen: Screen) -> tuple[tuple[tuple[int, int, int, int], str], ...]:
    """Области кадра, которые нельзя трогать целиком: реклама и страницы оплаты.

    Обычный WebView сам по себе не блокируется: в прогоне №10 игра «5 букв» рисовала
    в нём весь интерфейс, и запрет на предка-WebView отклонял каждый тап. Блокируются
    рекламный блок (класс, id или подпись «РЕКЛАМА» внутри) и WebView, в котором
    есть цена или кнопка покупки.
    """
    if not screen.xml:
        return ()
    try:
        root = ET.fromstring(screen.xml)
    except ET.ParseError:
        return ()
    regions: list[tuple[tuple[int, int, int, int], str]] = []
    for element in root.iter("node"):
        bounds = _bounds(element.get("bounds", ""))
        left, top, right, bottom = bounds
        if right <= left or bottom <= top:
            continue
        class_name = element.get("class", "") or ""
        resource_id = element.get("resource-id", "") or ""
        if any(marker in class_name for marker in AD_CLASSES):
            regions.append((bounds, f"рекламный блок: класс {class_name}"))
            continue
        if AD_ID_RE.search(resource_id):
            regions.append((bounds, f"рекламный блок: id {resource_id}"))
            continue
        if "WebView" not in class_name:
            continue
        texts, ids = _subtree_values(element)
        if AD_MARKER_RE.search(texts) or AD_ID_RE.search(ids):
            regions.append((bounds, "рекламный блок: WebView с рекламой внутри"))
        elif CURRENCY_RE.search(texts) or COMMERCIAL_WORDS_RE.search(texts):
            regions.append((bounds, "страница оплаты: WebView с ценой или кнопкой покупки"))
    return tuple(regions)


def looks_like_pii(screen: Screen) -> str | None:
    """Причина подавления кадра или `None`.

    Слой доказательств вызывает её перед записью кадра: при попадании телефон,
    почта, «Кошелёк», «Покупки» или «Аккаунт» файл не пишется вовсе, а кадр
    помечается подавленным.
    """
    for value in screen.texts:
        if _EMAIL_RE.search(value):
            return "электронная почта"
        if _PHONE_RE.search(value):
            return "телефон"
        low = value.lower()
        for word in _PII_WORDS:
            if word in low:
                return word
    return None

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


# Контейнеры чужих карточек на странице игры: блок рекомендаций, его заголовок и
# тизеры отдельных приложений. Живой дамп RuStore от 2026-12-07: у кнопок в
# «Специально для вас» ровно те же подписи «Скачать» и «Открыть», что у кнопки
# самой игры, и в обходе дампа они идут раньше неё.
OFF_CARD_ID_MARKERS = ("recommendation", "teaser", "without_cover")

# Блок с данными самой игры: её кнопка установки лежит внутри этого контейнера.
# Живой дамп RuStore от 2026-12-07: `APP_DETAILS_HEADER_TEST_TAG` — шапка карточки
# с названием, разработчиком и кнопкой; «Специально для вас» лежит уровнем ниже.
APP_DETAILS_ID_MARKERS = ("app_details_header",)

# «Скачать приложение Arrows – Puzzle Escape» — подпись, которая называет игру.
_DESC_APP_RE = re.compile(
    r"^\s*(скачать|установить|обновить|открыть)\s+приложение\s+(.+?)\s*$", re.IGNORECASE
)

_CANON_RE = re.compile(r"[^0-9a-zа-яё]+", re.IGNORECASE)


def _norm(value: str) -> str:
    return " ".join((value or "").casefold().split())


def _canon(value: str) -> str:
    """Название без пунктуации и регистра: «Arrows – Puzzle» → «arrowspuzzle»."""
    return _CANON_RE.sub("", (value or "").casefold())


def _same_app(left: str, right: str) -> bool:
    """Одно ли это приложение: каталог хранит название короче, чем стор."""
    first, second = _canon(left), _canon(right)
    if not first or not second:
        return False
    if first == second:
        return True
    shorter, longer = sorted((first, second), key=len)
    return len(shorter) >= 5 and longer.startswith(shorter)


def find_install_button(
    screen: Screen,
    labels: Iterable[str],
    package: str,
    app_name: str | None = None,
) -> Node | None:
    """Кнопка установки самой игры, а не первой подходящей кнопки на странице.

    Отсекает узлы внутри чужих карточек (`OFF_CARD_ID_MARKERS`), сверяет название
    из подписи кнопки с `app_name` и, если подпись игры не называет, требует,
    чтобы игра вообще была на странице. `None` — значит надёжной кнопки нет и
    тапать не по чему: вызывающий код обязан заблокировать задачу, а не искать
    кнопку «просто по подписи».
    """
    if not screen.xml:
        return None
    try:
        root = ET.fromstring(screen.xml)
    except ET.ParseError:
        return None
    wanted = {_norm(label) for label in labels if label and label.strip()}
    if not wanted:
        return None
    want = app_name or ""
    page = [_canon(value) for value in screen.texts]
    matches: list[tuple[int, Node]] = []

    def score(named: re.Match[str] | None, in_details: bool) -> int:
        """0 — кнопка не наша; чем выше, тем надёжнее кандидат."""
        if named:
            if want and not _same_app(named.group(2), want):
                return 0
            return 3 if in_details else 2
        if want and not any(_canon(want) in value for value in page):
            return 0
        return 2 if in_details else 1

    def walk(
        element: ET.Element,
        ancestors: tuple[str, ...],
        off_card: bool,
        in_details: bool,
    ) -> None:
        for child in element:
            class_name = child.get("class", "") or ""
            resource_id = _norm(child.get("resource-id", ""))
            child_off = off_card or any(marker in resource_id for marker in OFF_CARD_ID_MARKERS)
            child_details = in_details or any(
                marker in resource_id for marker in APP_DETAILS_ID_MARKERS
            )
            text = (child.get("text", "") or "").strip()
            desc = (child.get("content-desc", "") or "").strip()
            named = _DESC_APP_RE.match(desc)
            labelled = _norm(text) in wanted or bool(named and _norm(named.group(1)) in wanted)
            if labelled and not child_off and (child.get("package", "") or "") == package:
                left, top, right, bottom = _bounds(child.get("bounds", ""))
                if right > left and bottom > top:
                    rank = score(named, child_details)
                    if rank:
                        matches.append((rank, _node(child, class_name, ancestors)))
            walk(child, ancestors + (class_name,) if class_name else ancestors, child_off, child_details)

    walk(root, (), False, False)
    if not matches:
        return None
    best = max(rank for rank, _ in matches)
    candidates = [node for rank, node in matches if rank == best]
    for node in candidates:
        if node.clickable:
            return node
    return candidates[0]


# Диалог системного установщика: APK скачивает клиент стора, а ставит его система.
# Живёт в чужом пакете, поэтому кнопка «Установить» в нём — не кнопка клиента
# стора, и заголовок диалога называет устанавливаемую игру: по нему и сверяем,
# что диалог наш, а не чужой.
SYSTEM_INSTALLER_PACKAGE = "com.google.android.packageinstaller"
_SYSTEM_CONFIRM_QUESTION_ID = "install_confirm_question"
_SYSTEM_TITLE_ID = "alerttitle"
_SYSTEM_CONFIRM_BUTTONS = ("Установить", "Установить приложение")


def find_system_install_button(
    screen: Screen,
    package: str = SYSTEM_INSTALLER_PACKAGE,
    app_name: str | None = None,
) -> Node | None:
    """Кнопка подтверждения в системном диалоге установки.

    Диалог «Установить приложение?» с заголовком-именем игры приходит от
    системы, а не от клиента стора: клиент только скачивает APK. Диалог наш
    только тогда, когда его заголовок называет ту же игру, — иначе это
    подтверждение чужой установки, и тапать его нельзя.
    """
    if not screen.nodes:
        return None
    title = ""
    for node in screen.nodes:
        if node.package != package:
            continue
        if node.resource_id.endswith(_SYSTEM_TITLE_ID) and node.text.strip():
            title = node.text.strip()
            break
    if app_name and not _same_app(title, app_name):
        return None
    if not any(node.resource_id.endswith(_SYSTEM_CONFIRM_QUESTION_ID) for node in screen.nodes):
        return None
    wanted = {_norm(label) for label in _SYSTEM_CONFIRM_BUTTONS}
    for node in screen.nodes:
        if node.package != package:
            continue
        values = {node.text.strip(), node.desc.strip()} - {""}
        if not values or not {_norm(value) for value in values} & wanted:
            continue
        left, top, right, bottom = node.bounds
        if right <= left or bottom <= top:
            continue
        return node
    return None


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

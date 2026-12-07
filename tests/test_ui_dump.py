"""Разбор дампа `uiautomator dump` на синтетических фикстурах.

Все фикстуры `tests/fixtures/store_*.xml` синтетические: устройство не было
подключено, поэтому реальные тексты кнопок и иерархию узлов владелец снимает
позже и заменяет файлы настоящими дампами.
"""

from pathlib import Path

import pytest

from rustore_catalog.device import ui
from rustore_catalog.device.base import Screen

FIX = Path(__file__).parent / "fixtures"


def read(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def screen(name: str, **kwargs) -> Screen:
    return ui.make_screen(b"", read(name), **kwargs)


@pytest.fixture(scope="module")
def install_page() -> Screen:
    return screen("store_install_page.xml", width=1080, height=2400)


def test_extract_xml_keeps_declaration_and_drops_noise():
    raw = read("store_install_page.xml") + "UI hierchary dumped to: /dev/tty\n"
    xml = ui.extract_xml(raw)
    assert xml.startswith("<?xml")
    assert xml.endswith("</hierarchy>")
    assert "UI hierchary" not in xml
    # шапка-комментарий о синтетичности остаётся внутри дампа
    assert "СИНТЕТИЧЕСКИЙ ДАМП" in xml


def test_parse_nodes(install_page: Screen):
    assert len(install_page.nodes) == 13
    button = next(n for n in install_page.nodes if n.resource_id == "ru.vk.store:id/btn_install")
    assert button.text == "Скачать"
    assert button.class_name == "android.widget.Button"
    assert button.package == "ru.vk.store"
    assert button.clickable is True
    assert button.password is False
    assert button.bounds == (48, 560, 1032, 680)
    assert button.ancestors == ("android.widget.FrameLayout", "android.widget.ScrollView")
    assert install_page.nodes[0].ancestors == ()


def test_texts_inventory(install_page: Screen):
    assert install_page.texts == (
        "Назад",
        "Страница игры",
        "Иконка игры",
        "Тетрис",
        "Головоломки",
        "Скачать",
        "Скачать приложение",
        "Скачать позже",
        "6 МБ",
    )


def test_foreground_package(install_page: Screen):
    assert install_page.foreground == "ru.vk.store"
    assert ui.foreground_package(()) == ""


def test_find_button_exact_match(install_page: Screen):
    node = ui.find_button(install_page, ("Скачать", "Установить", "Обновить", "Открыть"))
    assert node is not None
    assert node.resource_id == "ru.vk.store:id/btn_install"
    # «Скачать приложение» и «Скачать позже» — не кнопка установки
    assert ui.find_button(install_page, ("Скачать приложение",)).resource_id == "ru.vk.store:id/hint"
    assert ui.find_button(install_page, ("Скачать позже",)).resource_id == "ru.vk.store:id/btn_later"


def test_find_button_matches_content_desc():
    page = screen("store_install_page.xml")
    node = ui.find_button(page, ("Иконка игры",))
    assert node is not None and node.class_name == "android.widget.ImageView"


def test_find_button_unknown_label(install_page: Screen):
    assert ui.find_button(install_page, ("Скачать сейчас",)) is None
    assert ui.find_button(install_page, ()) is None


def test_find_button_package_filter():
    consent = screen("store_consent_dialog.xml")
    assert ui.find_button(consent, ("Принять",), package="ru.vk.store") is not None
    system = screen("store_system_dialog.xml")
    assert ui.find_button(system, ("Разрешить",), package="ru.vk.store") is None
    assert ui.find_button(system, ("Разрешить",), package="com.android.systemui") is not None


def test_find_button_skips_degenerate_bounds():
    xml = (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
        '<hierarchy rotation="0">'
        '<node index="0" text="Скачать" class="android.widget.Button" package="ru.vk.store"'
        ' clickable="true" bounds="[0,0][0,0]" />'
        "</hierarchy>"
    )
    assert ui.find_button(ui.make_screen(b"", xml), ("Скачать",)) is None


def test_find_button_prefers_clickable():
    xml = (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
        '<hierarchy rotation="0">'
        '<node index="0" text="Скачать" class="android.widget.TextView" package="ru.vk.store"'
        ' clickable="false" bounds="[0,0][100,100]" />'
        '<node index="1" text="Скачать" class="android.widget.Button" package="ru.vk.store"'
        ' clickable="true" bounds="[0,100][100,200]" />'
        "</hierarchy>"
    )
    node = ui.find_button(ui.make_screen(b"", xml), ("Скачать",))
    assert node is not None and node.class_name == "android.widget.Button"


def test_installed_page_button():
    page = screen("store_installed_page.xml")
    node = ui.find_button(page, ("Скачать", "Установить", "Обновить", "Открыть"))
    assert node is not None and node.text == "Открыть"


def test_null_root_node_does_not_raise():
    raw = read("store_null_root.xml")
    assert ui.extract_xml(raw) == ""
    assert ui.parse_dump(raw) == ()
    empty = ui.make_screen(b"", raw)
    assert empty.xml == ""
    assert empty.nodes == ()
    assert empty.texts == ()
    assert empty.foreground == ""


def test_empty_and_broken_dump():
    assert ui.parse_dump("") == ()
    assert ui.parse_dump("   \n") == ()
    assert ui.parse_dump("<hierarchy rotation=\"0\"><node class=\"a\"") == ()
    assert ui.parse_dump("<hierarchy>") == ()
    assert ui.empty_screen(width=1080, height=2400).xml == ""


def test_password_flag():
    profile = screen("store_pii_profile.xml")
    password = next(n for n in profile.nodes if n.password)
    assert password.class_name == "android.widget.EditText"
    assert password.desc == "Пароль"


def test_looks_like_pii_profile():
    assert ui.looks_like_pii(screen("store_pii_profile.xml")) is not None


@pytest.mark.parametrize(
    "text, reason",
    [
        ("+7 (999) 123-45-67", "телефон"),
        ("8 999 123-45-67", "телефон"),
        ("+79991234567", "телефон"),
        ("ivan.petrov@example.com", "электронная почта"),
        ("Кошелёк", "кошелёк"),
        ("Покупки", "покупки"),
        ("Аккаунт", "аккаунт"),
    ],
)
def test_looks_like_pii_reasons(text: str, reason: str):
    xml = (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
        '<hierarchy rotation="0">'
        f'<node index="0" text="{text}" class="android.widget.TextView" package="com.example.tetris"'
        ' bounds="[0,0][100,100]" />'
        "</hierarchy>"
    )
    assert ui.looks_like_pii(ui.make_screen(b"", xml)) == reason


@pytest.mark.parametrize("text", ["Тетрис", "Скачать", "6 МБ", "1080x2400", "Версия 1.2.3", "Уровень 8"])
def test_looks_like_pii_clean(text: str):
    xml = (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
        '<hierarchy rotation="0">'
        f'<node index="0" text="{text}" class="android.widget.TextView" package="com.example.tetris"'
        ' bounds="[0,0][100,100]" />'
        "</hierarchy>"
    )
    assert ui.looks_like_pii(ui.make_screen(b"", xml)) is None


def test_looks_like_pii_on_store_pages(install_page: Screen):
    assert ui.looks_like_pii(install_page) is None
    assert ui.looks_like_pii(screen("store_region_locked.xml")) is None


def test_commercial_nodes():
    page = screen("store_ad_webview.xml")
    buy = next(n for n in page.nodes if n.text == "Купить за 99 ₽")
    subscribe = next(n for n in page.nodes if n.text == "Подписаться")
    play = next(n for n in page.nodes if n.text == "Играть")
    # Обычный WebView сам по себе не коммерция: игра может рисовать в нём весь интерфейс.
    assert ui.is_commercial(buy) is False
    assert ui.is_commercial(subscribe) is True
    assert ui.is_commercial(play) is False


def test_blocked_regions_cover_payment_page_and_ad():
    page = screen("store_ad_webview.xml")
    regions = ui.blocked_regions(page)
    assert (0, 1600, 1080, 2000) in [bounds for bounds, _ in regions]
    assert (0, 2000, 1080, 2300) in [bounds for bounds, _ in regions]
    assert any("оплат" in reason for _, reason in regions)
    assert any("NativeAd" in reason for _, reason in regions)
    # Кнопка «Играть» вне блоков: по ней тапать можно.
    for (left, top, right, bottom), _ in regions:
        assert not (left <= 540 < right and top <= 1280 < bottom)


def _webview_xml(inner: str, resource_id: str = "") -> str:
    return (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
        '<hierarchy rotation="0">'
        f'<node index="0" text="" resource-id="{resource_id}" class="android.webkit.WebView"'
        ' package="com.example.game" bounds="[0,0][1080,2400]">'
        f"{inner}"
        "</node></hierarchy>"
    )


def test_game_webview_is_not_blocked():
    inner = (
        '<node index="0" text="Слово дня" class="android.view.View" package="com.example.game"'
        ' bounds="[100,200][900,300]" />'
        '<node index="1" text="Практика" class="android.view.View" package="com.example.game"'
        ' bounds="[100,400][900,500]" />'
    )
    assert ui.blocked_regions(ui.make_screen(b"", _webview_xml(inner))) == ()


def test_ad_webview_is_blocked_by_marker_and_id():
    marker = (
        '<node index="0" text="РЕКЛАМА" class="android.widget.TextView" package="com.example.game"'
        ' bounds="[100,200][900,300]" />'
    )
    by_marker = ui.blocked_regions(ui.make_screen(b"", _webview_xml(marker)))
    assert len(by_marker) == 1
    assert "рекламный блок" in by_marker[0][1]

    by_id = ui.blocked_regions(ui.make_screen(b"", _webview_xml("", resource_id="com.example.game:id/adsPlace")))
    assert len(by_id) == 1
    assert "adsPlace" in by_id[0][1]


def test_blocked_regions_on_empty_and_broken_dump():
    assert ui.blocked_regions(ui.make_screen(b"", "")) == ()
    assert ui.blocked_regions(ui.make_screen(b"", "<hierarchy><node")) == ()


def test_bounds_without_match():
    xml = (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
        '<hierarchy rotation="0">'
        '<node index="0" text="Скачать" class="android.widget.Button" package="ru.vk.store"'
        ' clickable="true" bounds="мусор" />'
        "</hierarchy>"
    )
    node = ui.make_screen(b"", xml).nodes[0]
    assert node.bounds == (0, 0, 0, 0)


# --- кнопка установки своей игры против чужих карточек (живой дамп 2026-12-07) ---

INSTALL_LABELS = ("Скачать", "Установить", "Обновить", "Открыть")


@pytest.fixture(scope="module")
def store_page() -> Screen:
    return screen("store_page_with_recommendations.xml", width=1080, height=2400)


def test_install_button_belongs_to_the_game_not_to_recommendations(store_page: Screen):
    node = ui.find_install_button(store_page, INSTALL_LABELS, "ru.vk.store", "Arrows – Puzzle Escape")
    assert node is not None
    assert node.desc == "Скачать приложение Arrows – Puzzle Escape"
    assert node.bounds == (53, 572, 1027, 698)


def test_recommendation_cards_are_not_install_buttons(store_page: Screen):
    teasers = [
        node for node in store_page.nodes
        if node.desc.startswith(("Открыть приложение Найди", "Скачать приложение Brain"))
    ]
    assert teasers, "на странице должны быть кнопки чужих карточек"
    node = ui.find_install_button(store_page, INSTALL_LABELS, "ru.vk.store", "Arrows – Puzzle Escape")
    assert node not in teasers


def test_install_button_needs_the_requested_game(store_page: Screen):
    assert ui.find_install_button(store_page, INSTALL_LABELS, "ru.vk.store", "Другая Игра") is None


def test_install_button_without_name_takes_the_card_header(store_page: Screen):
    node = ui.find_install_button(store_page, INSTALL_LABELS, "ru.vk.store")
    assert node is not None
    assert "Arrows" in node.desc


def test_install_button_on_the_synthetic_page(install_page: Screen):
    node = ui.find_install_button(install_page, INSTALL_LABELS, "ru.vk.store")
    assert node is not None
    assert node.resource_id == "ru.vk.store:id/btn_install"

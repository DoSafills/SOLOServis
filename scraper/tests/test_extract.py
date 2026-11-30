"""Extraction against real markup fixtures for each shipped store."""

from __future__ import annotations

import re
from dataclasses import replace

import pytest
from conftest import fixture_html

from scraper.extract.engine import apply_detail, extract_detail, extract_page
from scraper.extract.transforms import apply_map, apply_regex, coerce
from scraper.models import Item, Offer, Product, Source


def _extract(spec, html):
    source = Source(name=spec.name, base_url=spec.base_url, store_id=spec.store_id)
    return extract_page(
        spec,
        html,
        page_url=spec.listing.url,
        source=source,
        run_id=7,
        config_id=3,
        scraped_at="2026-11-03T00:00:00Z",
    )


def test_falabella_reads_template_url_and_money(spec_by_slug):
    spec = spec_by_slug["falabella-cl"]
    result = _extract(spec, fixture_html("falabella-cl"))
    assert len(result.items) == 2
    assert not result.rejected

    first = result.items[0]
    # TAL-172: la clave es el SKU (data-key), no el id de test del DOM.
    assert first.external_id == "15267403"
    assert first.external_url == (
        "https://www.falabella.com/falabella-cl/product/15267403/refrigerador-no-frost-samsung"
    )
    assert first.product.name == "Refrigerador No Frost 300 L"
    assert first.product.brand == "Samsung"
    assert first.product.category_slug == "refrigeradores"
    assert first.product.image_url.startswith("https://cdn.falabella.com/")
    assert first.offer.price == "549990.00"
    assert first.offer.list_price == "699990.00"
    assert first.offer.currency == "CLP"
    assert first.offer.available is True
    assert first.provenance.run_id == 7
    # La categoría "refrigeradores" exige capacidad_litros: sale del nombre.
    assert first.product.attributes == {"capacidad_litros": 300}

    second = result.items[1]
    assert second.offer.available is False
    assert second.product.attributes == {"capacidad_litros": 500}


def test_supplements_fill_the_skeleton_image_from_jsonld(spec_by_slug):
    """TAL-242: la tarjeta sin <img> toma imagen y URL del JSON-LD de la página."""
    spec = spec_by_slug["falabella-cl"]

    result = _extract(spec, fixture_html("falabella-cl"))

    assert not result.rejected
    second = result.items[1]
    assert second.product.image_url == (
        "https://media.falabella.com/falabellaCL/17296521_1/public"
    )
    assert second.external_url == (
        "https://www.falabella.com/falabella-cl/product/17296521/refrigerador-side-by-side-lg"
    )


def test_supplements_never_overwrite_the_card_image(spec_by_slug):
    """La imagen del HTML visible manda: el suplemento sólo rellena vacíos."""
    spec = spec_by_slug["falabella-cl"]

    result = _extract(spec, fixture_html("falabella-cl"))

    assert not result.rejected
    assert result.items[0].product.image_url == (
        "https://cdn.falabella.com/falabella-cl/product/15267403/principal.jpg"
    )


def test_without_jsonld_the_items_are_rejected_for_missing_url(spec_by_slug):
    """Sin datos estructurados no hay URL canónica: se rechaza, no se inventa."""
    spec = spec_by_slug["falabella-cl"]
    html = re.sub(
        r'<script type="application/ld\+json">.*?</script>',
        "",
        fixture_html("falabella-cl"),
        flags=re.S,
    )

    result = _extract(spec, html)

    assert result.items == []
    assert len(result.rejected) == 2
    for rejected in result.rejected:
        assert "externalUrl: required value not found" in rejected.reasons


def test_malformed_jsonld_is_a_warning_not_an_error(spec_by_slug):
    """Un JSON-LD ilegible se informa y la corrida sigue, sin romper el ítem."""
    spec = spec_by_slug["falabella-cl"]
    html = fixture_html("falabella-cl").replace(
        '"@type": "ItemList",', '"@type": "ItemList" "roto",'
    )

    result = _extract(spec, html)

    assert any("jsonld script 1: invalid JSON" in warning for warning in result.warnings)
    assert result.items == []
    assert len(result.rejected) == 2


def test_ripley_absolutizes_links(spec_by_slug):
    spec = spec_by_slug["ripley-cl"]
    result = _extract(spec, fixture_html("ripley-cl"))
    assert len(result.items) == 2
    first = result.items[0]
    assert first.external_id == "RIP-2001"
    assert first.external_url == "https://simple.ripley.cl/product/refrigerador-samsung-300l"
    assert first.offer.price == "549990.00"
    assert first.product.image_url == "https://simple.ripley.cl/images/RIP-2001.jpg"
    assert first.product.attributes == {"capacidad_litros": 300}
    assert result.items[1].product.attributes == {"capacidad_litros": 500}
    assert result.items[1].offer.available is False


def test_mercadolibre_reads_price_fraction(spec_by_slug):
    spec = spec_by_slug["mercadolibre-cl"]
    result = _extract(spec, fixture_html("mercadolibre-cl"))
    assert len(result.items) == 1
    item = result.items[0]
    assert item.external_id == "MLC-3001"
    assert item.external_url.startswith("https://articulo.mercadolibre.cl/")
    assert item.offer.price == "549990.00"
    assert item.offer.list_price == "699990.00"
    assert item.product.attributes == {"capacidad_litros": 300}


def test_required_capacity_is_rejected_when_missing(spec_by_slug):
    for store in ("falabella-cl", "ripley-cl", "mercadolibre-cl"):
        spec = spec_by_slug[store]
        html = re.sub(
            r"\d{2,4}\s*(?:lts?|litros?|l)\b",
            "",
            fixture_html(store),
            flags=re.IGNORECASE,
        )
        result = _extract(spec, html)

        assert result.items == []
        assert result.rejected
        assert all(
            any("product.attributes.capacidad_litros" in reason for reason in rejected.reasons)
            for rejected in result.rejected
        )


def test_last_units_means_available_for_all_stores(spec_by_slug):
    for store in ("falabella-cl", "ripley-cl", "mercadolibre-cl"):
        spec = spec_by_slug[store]
        html = fixture_html(store).replace("Disponible", "Últimas unidades")
        result = _extract(spec, html)

        assert result.items[0].offer.available is True


def test_string_coercion_normalizes_unicode_and_whitespace():
    value, error = coerce("  Cafe\u0301\tNo   Frost  ", "string")

    assert error is None
    assert value == "Café No Frost"


@pytest.mark.parametrize("store", ("falabella-cl", "ripley-cl", "mercadolibre-cl"))
@pytest.mark.parametrize(
    ("title", "expected"),
    (
        ("OFERTA: Refrigerador No Frost 300 L", "Refrigerador No Frost 300 L"),
        ("(Nuevo) Refrigerador No Frost 300 L", "Refrigerador No Frost 300 L"),
        ("NUEVO Refrigerador No Frost 300 L", "Refrigerador No Frost 300 L"),
        ("Refrigerador No Frost 300 L - ENVÍO GRATIS", "Refrigerador No Frost 300 L"),
        ("Refrigerador Nuevo Frost 300 L", "Refrigerador Nuevo Frost 300 L"),
        ("Nuevo Refrigerador No Frost 300 L", "Nuevo Refrigerador No Frost 300 L"),
    ),
)
def test_promotional_terms_are_removed_only_from_explicit_edges(
    spec_by_slug, store, title, expected
):
    spec = spec_by_slug[store]
    html = fixture_html(store).replace("Refrigerador No Frost 300 L", title, 1)

    result = _extract(spec, html)

    assert not result.rejected
    assert result.items[0].product.name == expected


@pytest.mark.parametrize("store", ("falabella-cl", "ripley-cl", "mercadolibre-cl"))
@pytest.mark.parametrize("brand", ("LG", "lg", "L.G."))
def test_brand_text_is_preserved_for_backend_resolution(spec_by_slug, store, brand):
    spec = spec_by_slug[store]
    html = fixture_html(store).replace("Samsung", brand, 1)

    result = _extract(spec, html)

    assert result.items[0].product.brand == brand


def test_last_units_boolean_aliases_are_available():
    assert coerce("Últimas unidades", "boolean")[0] is True
    assert coerce("ultimas unidades", "boolean")[0] is True


def test_missing_price_rejects_the_card(spec_by_slug):
    spec = spec_by_slug["ripley-cl"]
    html = fixture_html("ripley-cl").replace(
        '<span class="product-price-price">$549.990</span>', ""
    )
    result = _extract(spec, html)
    assert len(result.items) == 1
    assert len(result.rejected) == 1
    assert "offer.price" in " ".join(result.rejected[0].reasons)


def test_unknown_boolean_falls_back_to_the_declared_default(spec_by_slug):
    spec = spec_by_slug["ripley-cl"]
    html = fixture_html("ripley-cl").replace("Disponible", "Consultar disponibilidad")
    result = _extract(spec, html)
    assert result.items[0].offer.available is True


def test_no_root_match_yields_nothing(spec_by_slug):
    spec = spec_by_slug["falabella-cl"]
    result = _extract(spec, "<html><body><p>vacío</p></body></html>")
    assert result.items == []
    assert result.rejected == []
    assert result.cards == 0


def test_apply_regex_keeps_the_capture_group():
    litros = r"(\d{2,4})\s*(?:lts?|litros?|l)\b"
    assert apply_regex("REFRIGERADOR FRIO DIRECTO 262 LTS LRB-270SDIW", litros) == "262"
    assert apply_regex("Side by Side LG 664 Litros Smart Inverter", litros) == "664"
    assert apply_regex("Refrigerador No Frost 300 L", litros) == "300"
    # Sin grupo se devuelve la coincidencia completa; sin coincidencia, vacío.
    assert apply_regex("modelo LRB-270", r"lrb-\d+") == "LRB-270"
    assert apply_regex("Refrigerador sin capacidad", litros) == ""
    assert apply_regex("no se toca", None) == "no se toca"


# TAL-170 money parsing tests, kept separate from the TAL-173 cases above.
_FIRST_PRICE_TEXT = {
    "falabella-cl": "$549.990",
    "ripley-cl": "$549.990",
    "mercadolibre-cl": "549.990",
}


def _fixture_with_first_price(store: str, price: str) -> str:
    html = fixture_html(store)
    original = _FIRST_PRICE_TEXT[store]
    assert original in html
    return html.replace(original, price, 1)


@pytest.mark.parametrize("store", ("falabella-cl", "ripley-cl", "mercadolibre-cl"))
@pytest.mark.parametrize(
    ("raw_price", "expected"),
    (
        ("$549.990", "549990.00"),
        ("549.990,00", "549990.00"),
        ("1.299.990", "1299990.00"),
        ("10,999", "10999.00"),
        ("1,234", "1234.00"),
        ("1.299.990 por 12 cuotas", "1299990.00"),
    ),
)
def test_tal170_valid_money_formats_across_stores(
    spec_by_slug, store, raw_price, expected
):
    spec = spec_by_slug[store]
    result = _extract(spec, _fixture_with_first_price(store, raw_price))

    assert not result.rejected
    assert result.items[0].offer.price == expected


@pytest.mark.parametrize("store", ("falabella-cl", "ripley-cl", "mercadolibre-cl"))
@pytest.mark.parametrize(
    ("raw_price", "reason"),
    (
        ("1.2.3", "invalid thousands grouping"),
        ("549.990,555", "more than two decimal places"),
    ),
)
def test_tal170_invalid_money_is_rejected_with_reason(
    spec_by_slug, store, raw_price, reason
):
    spec = spec_by_slug[store]
    result = _extract(spec, _fixture_with_first_price(store, raw_price))

    assert len(result.rejected) == 1
    assert any(
        reason in error
        for error in result.rejected[0].reasons
        if error.startswith("offer.price:")
    )


def test_tal170_integer_coercion_remains_separate_from_money():
    assert coerce("300", "integer") == (300, None)


# ------------------------------------------------------------------ TAL-172


def test_tal172_external_id_sale_del_data_key_y_no_del_contador_del_dom(spec_by_slug):
    """En el listado real el id del DOM es un contador; el SKU vive en data-key.

    El fixture reproduce la página de producción: ``id="testId-pod-151021732"``
    con ``data-key="151021731"``. La clave del ítem debe ser el SKU.
    """
    spec = spec_by_slug["falabella-cl"]

    result = _extract(
        spec, fixture_html("falabella-cl", "listing-tarjetas-repetidas.html")
    )

    assert [item.external_id for item in result.items] == ["151021731", "151021731"]
    assert not any(
        str(item.external_id).startswith("testId-pod-") for item in result.items
    )


def test_tal172_tarjeta_sin_clave_se_rechaza_con_razon(spec_by_slug):
    """Sin ``data-key`` la tarjeta se rechaza con su razón, no desaparece."""
    spec = spec_by_slug["falabella-cl"]

    result = _extract(
        spec, fixture_html("falabella-cl", "listing-tarjetas-repetidas.html")
    )

    assert len(result.rejected) == 1
    assert any(
        reason.startswith("externalId:") for reason in result.rejected[0].reasons
    )


def test_ripley_detail_reads_the_product_description(spec_by_slug):
    """La ficha de Ripley aporta la descripción larga que la tarjeta no trae."""
    spec = spec_by_slug["ripley-cl"]
    page_url = (
        "https://simple.ripley.cl/"
        "refrigerador-side-by-side-hisense-rs3p428neda-441l-no-frost-plata-2000410738713p"
    )
    result = extract_detail(spec, fixture_html("ripley-cl", "product.html"), page_url=page_url)

    description = result.values.get("product.description")
    assert description is not None
    assert description.startswith("Descubre la nueva tecnología del refrigerador")
    assert "441 litros" in description
    assert len(description) > 400
    assert result.warnings == []

    item = Item(
        product=Product(name="Refrigerador Side by Side 441 L", category_slug="refrigeradores"),
        offer=Offer(price="549990.00"),
        external_url=page_url,
    )
    assert apply_detail(item, result.values) == []
    assert item.product.description == description


# TAL-254: Ripley publica la ficha con <p> vacíos antes del párrafo real; el
# selector `.description-container p` matchea cuatro y solo el segundo trae el
# texto, así que quedarse con el primero dejaba el producto sin descripción.
def test_un_nodo_vacio_no_es_un_valor():
    from scrapling import Selector

    from scraper.extract.fields import read_value
    from scraper.models import ValueSpec

    html = '<div class="description-container"><h2>Refri</h2><p></p><p>Texto real</p></div>'
    value, error = read_value(
        Selector(html), ValueSpec(selector=".description-container p"), "https://x.test/p/1"
    )
    assert error is None and value == "Texto real"


def test_el_modo_lista_conserva_los_vacios_para_atributos():
    """El cambio no toca las listas: un atributo vacío sigue contando."""
    from scrapling import Selector

    from scraper.extract.fields import read_value
    from scraper.models import ValueSpec

    html = '<ul class="a"><li></li><li>uno</li></ul>'
    value, error = read_value(Selector(html), ValueSpec(selector=".a li", mode="list"), "https://x.test/")
    assert error is None and value == ["", "uno"]


# TAL-254: Falabella pinta la ficha con JavaScript, pero publica el Product en
# el JSON-LD. El spec lo lee con mode: jsonld y strip_tags limpia el HTML.
def test_la_descripcion_de_falabella_sale_del_jsonld(spec_by_slug):
    from scraper.extract.engine import extract_detail

    html = fixture_html("falabella-cl", "product.html")
    result = extract_detail(
        spec_by_slug["falabella-cl"], html, page_url="https://www.falabella.com/falabella-cl/product/136488156"
    )
    desc = result.values.get("product.description", "")
    assert desc.startswith("Optimiza tu cocina")
    assert "<p>" not in desc and "&lt;" not in desc
    assert "Digital Inverter" in desc


def test_strip_tags_desescala_dos_veces():
    from scraper.extract.transforms import apply_transform

    assert apply_transform("&amp;lt;p&amp;gt;Hola&amp;lt;/p&amp;gt;", "strip_tags", "") == "Hola"
    assert apply_transform("<b>Uno</b>  <i>dos</i>", "strip_tags", "") == "Uno dos"


# TAL-254: hay fichas de Ripley con el párrafo vacío y el texto solo en las
# viñetas de "Lo que tienes que saber"; el respaldo del spec las usa.
def test_la_descripcion_de_ripley_cae_a_las_vinetas(spec_by_slug):
    from scraper.extract.engine import extract_detail

    html = fixture_html("ripley-cl", "product-bullets.html")
    result = extract_detail(
        spec_by_slug["ripley-cl"], html, page_url="https://simple.ripley.cl/p/1"
    )
    desc = result.values.get("product.description", "")
    assert desc.startswith("Capacidad total de 384 litros")
    assert "Inverter" in desc


def test_el_respaldo_usa_la_primera_alternativa_con_texto():
    from scrapling import Selector

    from scraper.extract.fields import read_value
    from scraper.models import ValueSpec

    html = '<div><span class="a"></span><span class="b">segunda</span></div>'
    spec = ValueSpec(
        selector=None,
        fallback=(ValueSpec(selector=".a"), ValueSpec(selector=".b")),
    )
    value, error = read_value(Selector(html), spec, "https://x.test/")
    assert error is None and value == "segunda"


def test_map_translates_the_catalog_enum_and_drops_unknown_values():
    """El ``map`` lleva el texto extraído al enum exacto del catálogo.

    Sin traducción el valor queda vacío a propósito: es preferible un atributo
    ausente a un enum inválido que la ingesta rechazaría.
    """
    assert apply_map("UHD", {"uhd": "4K"}) == "4K"
    assert apply_map("  full hd ", {"full hd": "Full HD"}) == "Full HD"
    assert apply_map("QLED", {"uhd": "4K"}) == ""


def test_decimal_type_reads_a_number_with_separators():
    """``decimal`` devuelve un número JSON, no texto (atributos del catálogo)."""
    assert coerce("55.6", "decimal") == (55.6, None)
    assert coerce("1.234,5", "decimal") == (1234.5, None)
    value, error = coerce("sin numero", "decimal")
    assert value is None and error is not None


def test_require_name_rejects_cards_from_another_category(spec_by_slug):
    """La guardia por nombre descarta los resultados basura de una búsqueda amplia."""
    spec = spec_by_slug["falabella-cl"]
    listing = replace(spec.all_listings[0], require_name=r"(?i)^lavadora")
    source = Source(name=spec.name, base_url=spec.base_url, store_id=spec.store_id)

    result = extract_page(
        spec,
        fixture_html("falabella-cl"),
        page_url=listing.url,
        source=source,
        listing=listing,
    )

    assert not result.items
    assert len(result.rejected) == 2
    assert all(
        "listing.requireName" in reason
        for item in result.rejected
        for reason in item.reasons
    )


def test_require_name_accepts_the_cards_of_its_own_category(spec_by_slug):
    """El mismo listado con un patrón correcto vuelve a aceptar las tarjetas."""
    spec = spec_by_slug["falabella-cl"]
    listing = replace(spec.all_listings[0], require_name=r"(?i)refrigerador")
    source = Source(name=spec.name, base_url=spec.base_url, store_id=spec.store_id)

    result = extract_page(
        spec,
        fixture_html("falabella-cl"),
        page_url=listing.url,
        source=source,
        listing=listing,
    )

    assert len(result.items) == 2
    assert not result.rejected


def _listing_of(spec, category_slug):
    """Devuelve el listado del spec que declara esa categoría del catálogo."""
    return next(
        listing for listing in spec.all_listings if listing.category_slug == category_slug
    )


def test_notebook_listing_reads_ram_storage_and_screen(spec_by_slug):
    """Los atributos de notebooks salen del nombre con sus tres campos.

    Comprueba la cadena completa del listado: campos propios, regex con
    decimales y la categoría que aporta el listado (no una constante del ítem).
    """
    spec = spec_by_slug["ripley-cl"]
    listing = _listing_of(spec, "notebooks")
    html = """
    <html><body>
      <a class="product-link" data-id="NB-1" href="/product/notebook-hp">
        <span class="product-item--name">NOTEBOOK HP AMD Ryzen 5 16GB RAM 512GB SSD 15.6"</span>
        <span class="product-price-price">$599.990</span>
      </a>
    </body></html>
    """
    source = Source(name=spec.name, base_url=spec.base_url, store_id=spec.store_id)

    result = extract_page(spec, html, page_url=listing.url, source=source, listing=listing)

    assert len(result.items) == 1
    item = result.items[0]
    assert item.product.category_slug == "notebooks"
    assert item.product.attributes == {
        "memoria_ram_gb": 16,
        "almacenamiento_gb": 512,
        "pantalla_pulgadas": 15.6,
    }


def test_tv_listing_maps_the_resolution_to_the_catalog_enum(spec_by_slug):
    """``UHD`` se traduce a ``4K``: el catálogo solo acepta su lista exacta."""
    spec = spec_by_slug["falabella-cl"]
    listing = _listing_of(spec, "televisores")
    html = """
    <html><body>
      <div data-pod="catalyst-pod" data-key="160131697">
        <div class="pod-details">
          <b class="copy2 primary">Televisor LED 55" UHD Smart TV</b>
        </div>
        <div class="pod-summary">
          <ul class="prices"><li class="prices-0"><span>$399.990</span></li></ul>
          <span class="availability"></span>
        </div>
      </div>
      <script type="application/ld+json">
        {"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "item": {
          "@type": "Product",
          "url": "https://www.falabella.com/falabella-cl/product/160131697/televisor",
          "image": "https://media.falabella.com/falabellaCL/160131697_1/public"}}]}
      </script>
    </body></html>
    """
    source = Source(name=spec.name, base_url=spec.base_url, store_id=spec.store_id)

    result = extract_page(spec, html, page_url=listing.url, source=source, listing=listing)

    assert len(result.items) == 1
    assert result.items[0].product.attributes == {
        "pantalla_pulgadas": 55.0,
        "resolucion": "4K",
    }

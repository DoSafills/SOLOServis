"""The spec is the only source of truth; these tests keep it strict."""

from __future__ import annotations

import json

import pytest
from conftest import STORES, spec_raw

from scraper.errors import AmbiguousSpecError, SpecError
from scraper.spec.loader import load_spec, load_specs
from scraper.spec.schema import parse_spec


def test_all_shipped_specs_load(specs):
    slugs = {spec.slug for spec in specs}
    assert slugs == {
        "falabella-cl",
        "ripley-cl",
        "mercadolibre-cl",
        "entel-cl",
        "movistar-cl",
        "gtd-cl",
    }
    for spec in specs:
        assert spec.digest
        if spec.target_type == "service":
            assert spec.field("service.name").required is True
            assert spec.field("offer.price").required is True
            assert spec.field("service.categorySlug") is not None
            assert spec.provider_slug
        else:
            assert spec.field("product.name").required is True
            assert spec.field("offer.price").required is True
            # Desde el schema 1.3 la categoría puede venir del listado de cada
            # categoría en vez de ser una constante del ítem.
            declares_category = spec.field("product.categorySlug") is not None or all(
                entry.category_slug for entry in spec.all_listings
            )
            assert declares_category


def test_unknown_top_level_key_is_rejected():
    raw = spec_raw("falabella-cl")
    raw["selectors"] = {}
    with pytest.raises(SpecError, match="unknown key"):
        parse_spec(raw, "inline")


def test_missing_required_contract_field_is_rejected():
    raw = spec_raw("falabella-cl")
    del raw["item"]["fields"]["offer.price"]
    with pytest.raises(SpecError, match="offer.price"):
        parse_spec(raw, "inline")


def test_required_field_must_be_marked_required():
    raw = spec_raw("falabella-cl")
    raw["item"]["fields"]["offer.price"]["required"] = False
    with pytest.raises(SpecError, match="required"):
        parse_spec(raw, "inline")


def test_template_placeholder_must_exist():
    raw = spec_raw("falabella-cl")
    del raw["item"]["supplements"]["externalUrl"]
    raw["item"]["externalUrl"] = {"template": "https://example.test/{nope}"}
    with pytest.raises(SpecError, match="unknown placeholder"):
        parse_spec(raw, "inline")


def test_external_url_needs_a_source():
    raw = spec_raw("falabella-cl")
    del raw["item"]["supplements"]["externalUrl"]
    with pytest.raises(SpecError, match="externalUrl"):
        parse_spec(raw, "inline")


def test_external_url_cannot_be_declared_twice():
    raw = spec_raw("falabella-cl")
    raw["item"]["externalUrl"] = {"attribute": "href"}
    with pytest.raises(SpecError, match="not both"):
        parse_spec(raw, "inline")


def test_supplement_requires_a_supported_source():
    raw = spec_raw("falabella-cl")
    raw["item"]["supplements"]["product.imageUrl"]["from"] = "microdata"
    with pytest.raises(SpecError, match="from"):
        parse_spec(raw, "inline")


def test_supplement_requires_match_by_and_value_path():
    raw = spec_raw("falabella-cl")
    del raw["item"]["supplements"]["product.imageUrl"]["matchBy"]
    with pytest.raises(SpecError, match="matchBy"):
        parse_spec(raw, "inline")

    raw = spec_raw("falabella-cl")
    raw["item"]["supplements"]["product.imageUrl"]["valuePath"] = "image;alert(1)"
    with pytest.raises(SpecError, match="valuePath"):
        parse_spec(raw, "inline")


def test_supplement_target_must_be_a_declared_field():
    raw = spec_raw("falabella-cl")
    raw["item"]["supplements"]["product.sku"] = {
        "from": "jsonld",
        "matchBy": {"attribute": "data-key"},
        "valuePath": "sku",
    }
    with pytest.raises(SpecError, match="not a declared field"):
        parse_spec(raw, "inline")


def test_supplement_rejects_unknown_keys():
    raw = spec_raw("falabella-cl")
    raw["item"]["supplements"]["product.imageUrl"]["selector"] = "img"
    with pytest.raises(SpecError, match="unknown key"):
        parse_spec(raw, "inline")


def test_template_cannot_reference_another_template():
    raw = spec_raw("falabella-cl")
    raw["item"]["fields"]["product.sku"] = {
        "template": "{product.name}",
        "type": "string",
    }
    raw["item"]["fields"]["product.model"] = {
        "template": "{product.sku}",
        "type": "string",
    }
    with pytest.raises(SpecError, match="unknown placeholder"):
        parse_spec(raw, "inline")


def test_selector_and_value_are_mutually_exclusive():
    raw = spec_raw("falabella-cl")
    raw["item"]["fields"]["product.name"]["value"] = "fixed"
    with pytest.raises(SpecError, match="exactly one"):
        parse_spec(raw, "inline")


def test_overlapping_specs_are_rejected(tmp_path):
    for slug in ("falabella-cl", "ripley-cl"):
        raw = spec_raw(slug)
        raw["match"] = {"hosts": ["example.test"], "pathPrefixes": ["/"]}
        directory = tmp_path / slug
        directory.mkdir()
        (directory / "spec.json").write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(AmbiguousSpecError):
        load_specs(tmp_path)


def test_missing_file_is_a_spec_error(tmp_path):
    with pytest.raises(SpecError, match="does not exist"):
        load_spec(tmp_path / "nope" / "spec.json")


def test_shipped_specs_are_the_only_ones():
    # Guard against an accidental spec being added without updating the docs.
    found = sorted(path.parent.name for path in STORES.glob("*/spec.json"))
    assert found == [
        "entel-cl",
        "falabella-cl",
        "gtd-cl",
        "mercadolibre-cl",
        "movistar-cl",
        "ripley-cl",
    ]


def test_regex_must_compile():
    raw = spec_raw("falabella-cl")
    raw["item"]["fields"]["product.name"]["regex"] = r"(\d+"
    with pytest.raises(SpecError, match="invalid regular expression"):
        parse_spec(raw, "inline")


def test_regex_needs_a_value_read_from_the_page():
    raw = spec_raw("falabella-cl")
    # ``offer.currency`` es una constante, no una lectura de la página: aplicar
    # un regex sobre ella no tendría de dónde extraer el texto.
    raw["item"]["fields"]["offer.currency"]["regex"] = "CLP"
    with pytest.raises(SpecError, match="regex"):
        parse_spec(raw, "inline")


def test_store_ids_are_unique_and_pinned(specs):
    # Ingestion maps offers by store id, so a duplicate or a silent change
    # would put products in the wrong store. Los specs de servicio no tienen
    # tienda (storeId 0) y se validan aparte.
    mapping = {
        spec.slug: spec.store_id
        for spec in specs
        if spec.target_type != "service"
    }
    assert mapping == {
        "falabella-cl": 1,
        "ripley-cl": 4,
        "mercadolibre-cl": 6,
    }
    assert len(set(mapping.values())) == len(mapping)
    for spec in specs:
        if spec.target_type == "service":
            assert spec.store_id == 0
            assert spec.provider_slug


# TAL-254: el modo jsonld solo tiene sentido con una ruta, y solo en el detalle.
def test_el_modo_jsonld_exige_valuePath():
    raw = spec_raw("ripley-cl")
    raw["detail"]["fields"]["product.description"] = {"mode": "jsonld", "type": "string"}
    with pytest.raises(SpecError) as error:
        parse_spec(raw, "test")
    assert "valuePath" in str(error.value)


def test_valuePath_sin_modo_jsonld_se_rechaza():
    raw = spec_raw("ripley-cl")
    raw["detail"]["fields"]["product.description"] = {
        "selector": ".d",
        "valuePath": "description",
        "type": "string",
    }
    with pytest.raises(SpecError) as error:
        parse_spec(raw, "test")
    assert "valuePath" in str(error.value)


def test_el_respaldo_no_puede_anidarse():
    raw = spec_raw("ripley-cl")
    raw["detail"]["fields"]["product.description"] = {
        "type": "string",
        "fallback": [{"fallback": [{"selector": ".a"}]}],
    }
    with pytest.raises(SpecError) as error:
        parse_spec(raw, "test")
    assert "fallback" in str(error.value)


def test_listing_and_listings_are_mutually_exclusive():
    raw = spec_raw("falabella-cl")
    raw["listing"] = raw["listings"][0]
    with pytest.raises(SpecError, match="not both"):
        parse_spec(raw, "inline")


def test_listings_require_schema_1_3():
    raw = spec_raw("falabella-cl")
    raw["schemaVersion"] = "1.2"
    with pytest.raises(SpecError, match="'listings' requires schemaVersion '1.3'"):
        parse_spec(raw, "inline")


def test_two_listings_cannot_share_a_category():
    raw = spec_raw("falabella-cl")
    raw["listings"][1]["categorySlug"] = raw["listings"][0]["categorySlug"]
    with pytest.raises(SpecError, match="categorySlug declared twice"):
        parse_spec(raw, "inline")


def test_every_listing_needs_a_distinct_label():
    raw = spec_raw("falabella-cl")
    raw["listings"][1]["label"] = raw["listings"][0]["label"]
    with pytest.raises(SpecError, match="distinct label"):
        parse_spec(raw, "inline")


def test_require_name_must_compile():
    raw = spec_raw("falabella-cl")
    raw["listings"][0]["requireName"] = r"(?i["
    with pytest.raises(SpecError, match="invalid regular expression"):
        parse_spec(raw, "inline")


def test_listing_fields_accept_decimal_and_map():
    """Los campos del listado usan las mismas reglas que los del ítem."""
    raw = spec_raw("falabella-cl")
    fields = raw["listings"][0]["fields"]
    fields["product.attributes.pantalla_pulgadas"] = {
        "selector": ".pod-details .copy2.primary",
        "regex": r"(\d{1,2}(?:[.,]\d)?)\s*(?:”|\")",
        "type": "decimal",
    }
    fields["product.attributes.resolucion"] = {
        "selector": ".pod-details .copy2.primary",
        "regex": r"(8K|4K|UHD|FULL ?HD|FHD|HD)\b",
        "type": "string",
        "map": {"8k": "8K", "4k": "4K", "uhd": "4K", "full hd": "Full HD"},
    }
    spec = parse_spec(raw, "inline")
    listing = spec.all_listings[0]
    types = {field.path: field.type for field in listing.fields}
    assert types["product.attributes.pantalla_pulgadas"] == "decimal"
    resolution = next(
        field for field in listing.fields if field.path == "product.attributes.resolucion"
    )
    assert resolution.source.map_values == {
        "8k": "8K",
        "4k": "4K",
        "uhd": "4K",
        "full hd": "Full HD",
    }


def test_map_needs_text_keys_and_values():
    raw = spec_raw("falabella-cl")
    raw["listings"][0]["fields"]["product.attributes.capacidad_litros"]["map"] = {
        "chico": 1
    }
    with pytest.raises(SpecError, match="values must be non-empty strings"):
        parse_spec(raw, "inline")


def test_required_listing_field_joins_reject_if_missing():
    """Un campo ``required`` del listado descarta la tarjeta sin repetir la ruta."""
    raw = spec_raw("falabella-cl")
    listing = raw["listings"][0]
    listing.pop("rejectIfMissing")
    listing["fields"]["product.attributes.capacidad_litros"]["required"] = True
    spec = parse_spec(raw, "inline")
    assert "product.attributes.capacidad_litros" in spec.all_listings[0].reject_if_missing


def test_listing_reject_if_missing_needs_a_known_path():
    raw = spec_raw("falabella-cl")
    raw["listings"][0]["rejectIfMissing"] = ["product.attributes.inventada"]
    with pytest.raises(SpecError, match="unknown path"):
        parse_spec(raw, "inline")


def test_listing_reject_if_missing_may_point_to_an_item_field():
    """El listado comparte los campos del ítem: puede exigirlos por ruta."""
    raw = spec_raw("falabella-cl")
    raw["listings"][0]["rejectIfMissing"] = ["product.name"]
    spec = parse_spec(raw, "inline")
    assert "product.name" in spec.all_listings[0].reject_if_missing

"""Strict parser for ``stores/<slug>/spec.json``.

The spec is code: it is versioned, reviewed and deployed with the image. This
module therefore rejects anything it does not understand. A typo in a key or a
field name is a hard error, never a silently ignored selector.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from scraper.errors import SpecError
from scraper.models import (
    TARGET_PRODUCT,
    TARGET_SERVICE,
    TARGETS,
    CrawlRules,
    DetailSpec,
    DetectRule,
    FieldSpec,
    Listing,
    MatchRules,
    Pagination,
    StoreSpec,
    Supplement,
    ValueSpec,
)

SPEC_SCHEMA_VERSION = "1.3"
SUPPORTED_SPEC_VERSIONS = frozenset({"1.0", "1.1", "1.2", "1.3"})
#: Versión que introdujo cada bloque. Las compuertas usan esta constante y no
#: ``SPEC_SCHEMA_VERSION``: subir la versión actual no debe invalidar los specs
#: que siguen declarando lo que su propia versión permitía.
CRAWL_DETAIL_VERSION = "1.2"
TARGET_PROVIDER_VERSION = "1.2"
LISTINGS_VERSION = "1.3"

FIELD_TYPES = frozenset({"string", "money", "integer", "decimal", "boolean", "url", "slug"})
MODES = frozenset({"text", "attr", "html", "list", "jsonld"})
TRANSFORMS = frozenset(
    {
        "trim",
        "collapse_ws",
        "strip_promo_edges",
        "lower",
        "upper",
        "slugify",
        "absolute_url",
        "strip_tags",
    }
)
PAGINATION_MODES = frozenset({"none", "next-link", "url-template"})
DEDUPE_KEYS = frozenset({"externalId", "externalUrl"})

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_ATTR_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$")

# Contract paths a field may target. ``product.attributes.<key>`` is handled
# separately because the key is open.
PRODUCT_FIELDS = frozenset(
    {
        "product.name",
        "product.sku",
        "product.model",
        "product.brand",
        "product.categorySlug",
        "product.description",
        "product.imageUrl",
    }
)
OFFER_FIELDS = frozenset(
    {
        "offer.price",
        "offer.listPrice",
        "offer.currency",
        "offer.shippingCost",
        "offer.shippingFree",
        "offer.available",
        "offer.stock",
        "offer.condition",
        "offer.productUrl",
    }
)
REQUIRED_BY_CONTRACT = ("product.name", "offer.price")
REQUIRED_PATH = "product.categorySlug"

#: Contrato de un servicio (issue #191). ``service.attributes.<key>`` se trata
#: aparte, igual que el de producto.
SERVICE_FIELDS = frozenset(
    {
        "service.name",
        "service.categorySlug",
        "service.description",
        "service.imageUrl",
    }
)
SERVICE_OFFER_FIELDS = frozenset(
    {
        "offer.price",
        "offer.currency",
        "offer.billingPeriod",
        "offer.installationCost",
        "offer.contractPeriod",
        "offer.available",
        "offer.coverageSummary",
        "offer.additionalCosts",
    }
)
SERVICE_REQUIRED_BY_CONTRACT = ("service.name", "offer.price")
SERVICE_REQUIRED_PATH = "service.categorySlug"
SERVICE_ATTRIBUTE_PREFIX = "service.attributes."

_TOP_KEYS = frozenset(
    {
        "schemaVersion",
        "store",
        "match",
        "listing",
        "listings",
        "item",
        "rules",
        "crawl",
        "detail",
        "target",
        "provider",
    }
)
_STORE_KEYS = frozenset({"slug", "name", "baseUrl", "storeId"})
_PROVIDER_KEYS = frozenset({"slug", "name"})
_MATCH_KEYS = frozenset({"hosts", "pathPrefixes", "detect"})
_DETECT_KEYS = frozenset({"selector", "minMatches"})
_LISTING_KEYS = frozenset(
    {
        "url",
        "root",
        "pagination",
        "allowEmpty",
        "label",
        "categorySlug",
        "fields",
        "rejectIfMissing",
        "requireName",
        "maxDetailPages",
    }
)
_PAGINATION_KEYS = frozenset({"mode", "selector", "template", "maxPages"})
_ITEM_KEYS = frozenset({"externalId", "externalUrl", "fields", "supplements"})
_SUPPLEMENT_KEYS = frozenset({"from", "matchBy", "valuePath"})
#: Structured-data sources a supplement may read. Only JSON-LD for now: it is
#: the one format storefronts publish next to the markup this scraper reads.
SUPPLEMENT_SOURCES = frozenset({"jsonld"})
_VALUE_PATH_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*(\.[A-Za-z_][A-Za-z0-9_-]*)*$")
_VALUE_KEYS = frozenset(
    {
        "selector",
        "mode",
        "attribute",
        "valuePath",
        "fallback",
        "map",
        "transform",
        "regex",
        "value",
        "template",
    }
)
_FIELD_KEYS = frozenset(
    {
        "selector",
        "mode",
        "attribute",
        "valuePath",
        "fallback",
        "map",
        "transform",
        "regex",
        "type",
        "value",
        "required",
        "default",
        "currency",
        "template",
    }
)
_RULES_KEYS = frozenset({"dedupeBy", "rejectIfMissing"})
_CRAWL_KEYS = frozenset(
    {
        "linkSelector",
        "linkAttribute",
        "maxDepth",
        "maxPages",
        "allow",
        "deny",
        "sameHost",
        "followItems",
    }
)
_DETAIL_KEYS = frozenset({"root", "detect", "externalId", "fields"})

MAX_CRAWL_DEPTH = 10


def _fail(path: str, where: str, message: str) -> SpecError:
    """Build a ``SpecError`` that names the spec path and the offending key."""
    return SpecError(path, f"{where}: {message}")


def _object(path: str, where: str, raw: Any, allowed: frozenset[str]) -> dict[str, Any]:
    """Check that ``raw`` is a JSON object and reject keys the schema does not know."""
    if not isinstance(raw, dict):
        raise _fail(path, where, "must be a JSON object")
    unknown = set(raw) - allowed
    if unknown:
        expected = ", ".join(sorted(allowed))
        raise _fail(path, where, f"unknown key(s) {sorted(unknown)}; expected: {expected}")
    return raw


def _string(
    path: str,
    where: str,
    value: Any,
    *,
    required: bool = True,
    pattern: re.Pattern[str] | None = None,
    choices: frozenset[str] | None = None,
) -> str | None:
    """Read a string, trimmed and optional or required, with an optional pattern and choices."""
    if value is None:
        if required:
            raise _fail(path, where, "is required")
        return None
    if not isinstance(value, str):
        raise _fail(path, where, "must be a string")
    text = value.strip()
    if required and not text:
        raise _fail(path, where, "must not be empty")
    if choices is not None and text and text not in choices:
        raise _fail(path, where, f"must be one of {sorted(choices)}")
    if pattern is not None and text and not pattern.match(text):
        raise _fail(path, where, f"{text!r} does not match {pattern.pattern}")
    return text or None


def _bool(path: str, where: str, value: Any, default: bool = False) -> bool:
    """Read a boolean, falling back to ``default`` when the key is absent."""
    if value is None:
        return default
    if not isinstance(value, bool):
        raise _fail(path, where, "must be a boolean")
    return value


def _int(path: str, where: str, value: Any, *, minimum: int = 1) -> int:
    """Read an integer with a minimum; a boolean is rejected on purpose."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise _fail(path, where, "must be an integer")
    if value < minimum:
        raise _fail(path, where, f"must be >= {minimum}")
    return value


def _string_list(path: str, where: str, value: Any) -> tuple[str, ...]:
    """Read a non-empty array of non-empty strings and return it as a tuple."""
    if not isinstance(value, list) or not value:
        raise _fail(path, where, "must be a non-empty array of strings")
    result: list[str] = []
    for index, item in enumerate(value):
        text = _string(path, f"{where}[{index}]", item)
        result.append(text)  # type: ignore[arg-type]
    return tuple(result)


def _value_spec(
    path: str, where: str, raw: Any, *, allow_value: bool, allow_template: bool = True
) -> ValueSpec:
    """Parse a ``ValueSpec`` and enforce that it declares exactly one source."""
    obj = _object(path, where, raw, _VALUE_KEYS)
    selector = _string(path, f"{where}.selector", obj.get("selector"), required=False)
    has_value = "value" in obj
    template = _string(path, f"{where}.template", obj.get("template"), required=False)
    if template and not allow_template:
        raise _fail(path, where, "'template' is not allowed here")
    value_path = _string(path, f"{where}.valuePath", obj.get("valuePath"), required=False)
    fallback_raw = obj.get("fallback")
    fallback: tuple[ValueSpec, ...] = ()
    if fallback_raw is not None:
        if not isinstance(fallback_raw, list) or not fallback_raw:
            raise _fail(path, f"{where}.fallback", "must be a non-empty list")
        parsed: list[ValueSpec] = []
        for index, item in enumerate(fallback_raw):
            option = _value_spec(
                path,
                f"{where}.fallback[{index}]",
                item,
                allow_value=False,
                allow_template=False,
            )
            if option.fallback:
                raise _fail(path, f"{where}.fallback[{index}]", "fallback cannot nest")
            parsed.append(option)
        fallback = tuple(parsed)
    declared = sum(1 for item in (selector, has_value, template, value_path, fallback) if item)
    if declared > 1:
        raise _fail(
            path,
            where,
            "declare exactly one of 'selector', 'value', 'template' or 'valuePath'",
        )
    if has_value and not allow_value:
        raise _fail(path, where, "'value' is not allowed here")
    attribute = _string(path, f"{where}.attribute", obj.get("attribute"), required=False)
    mode = _string(
        path, f"{where}.mode", obj.get("mode"), required=False, choices=MODES
    ) or ("attr" if attribute else "text")
    transform = _string(
        path, f"{where}.transform", obj.get("transform"), required=False, choices=TRANSFORMS
    )
    if mode == "attr" and not attribute:
        raise _fail(path, where, "mode 'attr' requires 'attribute'")
    if mode != "attr" and attribute:
        raise _fail(path, where, "'attribute' is only valid with mode 'attr'")
    # JSON-LD: la ficha completa suele estar publicada como Product, y es la
    # unica copia de la descripcion cuando la tienda la pinta con JavaScript.
    if mode == "jsonld" and not value_path:
        raise _fail(path, where, "mode 'jsonld' requires 'valuePath'")
    if mode == "jsonld" and value_path and not _VALUE_PATH_RE.match(value_path):
        raise _fail(path, f"{where}.valuePath", "must be dotted names, digits or dashes")
    if mode != "jsonld" and value_path:
        raise _fail(path, where, "'valuePath' is only valid with mode 'jsonld'")
    if declared == 0 and not (mode == "attr" and attribute):
        raise _fail(
            path,
            where,
            "needs 'selector', 'value', 'template', 'valuePath' or 'attribute' "
            "(to read the card itself)",
        )
    if (has_value or template) and (mode != "text" or attribute):
        raise _fail(path, where, "a constant or template cannot use mode/attribute")
    regex = _string(path, f"{where}.regex", obj.get("regex"), required=False)
    if regex:
        if has_value or template or mode == "list":
            raise _fail(path, where, "'regex' needs a single value read from the page")
        try:
            re.compile(regex)
        except re.error as exc:
            raise _fail(path, f"{where}.regex", f"invalid regular expression: {exc}") from exc
    map_values = _value_map(path, where, obj.get("map"))
    return ValueSpec(
        selector=selector,
        mode=mode,
        attribute=attribute,
        value_path=value_path,
        fallback=fallback,
        map_values=map_values,
        transform=transform,
        regex=regex,
        value=obj.get("value") if has_value else None,
        template=template,
    )


def _value_map(path: str, where: str, raw: Any) -> dict[str, str] | None:
    """Parse the optional ``map`` of a field: texto extraído -> valor del catálogo.

    Las claves se guardan en minúsculas porque la lectura compara sin distinguir
    mayúsculas; los valores se envían tal cual, que es lo que espera un enum del
    catálogo. Recibe el objeto crudo del spec y devuelve el diccionario o
    ``None``; un ``map`` vacío o con valores que no sean texto es un error.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict) or not raw:
        raise _fail(path, f"{where}.map", "must be a non-empty object")
    mapping: dict[str, str] = {}
    for key, target in raw.items():
        if not isinstance(key, str) or not key.strip():
            raise _fail(path, f"{where}.map", "keys must be non-empty strings")
        if not isinstance(target, str) or not target.strip():
            raise _fail(path, f"{where}.map[{key}]", "values must be non-empty strings")
        mapping[key.strip().lower()] = target
    return mapping


_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z0-9_.]+)\}")


def _template_placeholders(template: str) -> set[str]:
    """Return the ``{placeholder}`` names used by a template."""
    return set(_PLACEHOLDER_RE.findall(template))


def _check_template(path: str, where: str, template: str, known: set[str]) -> None:
    """Reject a template that references a value not readable at that point."""
    for placeholder in _template_placeholders(template):
        if placeholder not in known:
            raise _fail(
                path,
                where,
                f"unknown placeholder {{{placeholder}}}; available: {sorted(known)} "
                "(a template may only reference externalId or non-template fields)",
            )


def _parse_listing(path: str, where: str, raw: Any, *, target_type: str) -> Listing:
    """Parse one ``listing`` (or one entry of ``listings``) into a ``Listing``.

    Recibe el objeto crudo del spec, la ruta donde aparece (para los mensajes de
    error) y el tipo de objetivo. Devuelve el listado validado con su URL, raíz,
    paginación y los campos propios de la categoría. Los campos del listado se
    validan con las mismas reglas que los del ítem porque al leer se combinan.
    """
    obj = _object(path, where, raw, _LISTING_KEYS)
    url = _string(path, f"{where}.url", obj.get("url"))
    assert url is not None
    if not url.startswith(("http://", "https://")):
        raise _fail(path, f"{where}.url", "must start with http:// or https://")
    root = _string(path, f"{where}.root", obj.get("root"), required=False)
    allow_empty = _bool(path, f"{where}.allowEmpty", obj.get("allowEmpty"))
    label = _string(path, f"{where}.label", obj.get("label"), required=False)
    category_slug = _string(
        path,
        f"{where}.categorySlug",
        obj.get("categorySlug"),
        required=False,
        pattern=_SLUG_RE,
    )

    pagination_raw = _object(
        path,
        f"{where}.pagination",
        obj.get("pagination") or {"mode": "none"},
        _PAGINATION_KEYS,
    )
    pagination_mode = (
        _string(
            path,
            f"{where}.pagination.mode",
            pagination_raw.get("mode"),
            choices=PAGINATION_MODES,
        )
        or "none"
    )
    max_pages = _int(
        path,
        f"{where}.pagination.maxPages",
        pagination_raw.get("maxPages", 1),
        minimum=1,
    )
    pagination_selector = _string(
        path, f"{where}.pagination.selector", pagination_raw.get("selector"), required=False
    )
    pagination_template = _string(
        path, f"{where}.pagination.template", pagination_raw.get("template"), required=False
    )
    if pagination_mode == "next-link":
        if not pagination_selector:
            raise _fail(path, f"{where}.pagination", "mode 'next-link' requires 'selector'")
        if pagination_template:
            raise _fail(path, f"{where}.pagination", "'template' is for 'url-template'")
    elif pagination_mode == "url-template":
        if not pagination_template:
            raise _fail(path, f"{where}.pagination", "mode 'url-template' requires 'template'")
        if "{page}" not in pagination_template:
            raise _fail(
                path,
                f"{where}.pagination.template",
                "must contain the {page} placeholder",
            )
        if pagination_selector:
            raise _fail(path, f"{where}.pagination", "'selector' is for 'next-link'")
    else:
        max_pages = 1

    fields: list[FieldSpec] = []
    fields_raw = obj.get("fields") or {}
    if not isinstance(fields_raw, dict):
        raise _fail(path, f"{where}.fields", "must be an object")
    seen: set[str] = set()
    for field_path, field_raw in fields_raw.items():
        resolved = _field_path(path, f"{where}.fields.{field_path}", field_path, target_type)
        if resolved in seen:
            raise _fail(path, f"{where}.fields.{resolved}", "declared twice")
        seen.add(resolved)
        fields.append(_field_spec(path, resolved, field_raw))

    reject_if_missing: tuple[str, ...] = ()
    if obj.get("rejectIfMissing") is not None:
        reject_if_missing = _string_list(
            path, f"{where}.rejectIfMissing", obj.get("rejectIfMissing")
        )
        for index, field_path in enumerate(reject_if_missing):
            _field_path(path, f"{where}.rejectIfMissing[{index}]", field_path, target_type)

    require_name = _string(
        path, f"{where}.requireName", obj.get("requireName"), required=False
    )
    if require_name:
        try:
            re.compile(require_name)
        except re.error as exc:
            raise _fail(
                path, f"{where}.requireName", f"invalid regular expression: {exc}"
            ) from exc

    max_detail_pages: int | None = None
    if obj.get("maxDetailPages") is not None:
        max_detail_pages = _int(
            path, f"{where}.maxDetailPages", obj.get("maxDetailPages"), minimum=1
        )

    return Listing(
        url=url,
        root=root,
        pagination=Pagination(
            mode=pagination_mode,
            selector=pagination_selector,
            template=pagination_template,
            max_pages=max_pages,
        ),
        allow_empty=allow_empty,
        label=label,
        category_slug=category_slug,
        fields=tuple(fields),
        reject_if_missing=reject_if_missing,
        require_name=require_name,
        max_detail_pages=max_detail_pages,
    )


def _merge_listing_requirements(
    label: str, where: str, entry: Listing, item_paths: set[str]
) -> Listing:
    """Valida las rutas del listado y suma sus campos ``required``.

    Recibe el listado recién parseado y las rutas que ya declara el ítem.
    Devuelve el mismo listado con ``reject_if_missing`` ampliado: un campo
    ``required`` del listado descarta la tarjeta igual que uno del ítem, aunque
    el spec no lo repita en la lista. Una ruta que no existe en ninguno de los
    dos bloques es un error de carga, no un descarte silencioso.
    """
    known = item_paths | {field.path for field in entry.fields}
    known |= {"externalId", "externalUrl"}
    for index, path in enumerate(entry.reject_if_missing):
        if path not in known:
            raise _fail(label, f"{where}.rejectIfMissing[{index}]", f"unknown path {path!r}")
    required = tuple(
        field.path
        for field in entry.fields
        if field.required and field.path not in entry.reject_if_missing
    )
    if required:
        return replace(entry, reject_if_missing=entry.reject_if_missing + required)
    return entry


def _field_path(path: str, where: str, raw: Any, target: str = TARGET_PRODUCT) -> str:
    """Validate a contract path for the spec target (product or service)."""
    name = _string(path, where, raw)
    assert name is not None
    if target == TARGET_SERVICE:
        if name in SERVICE_FIELDS or name in SERVICE_OFFER_FIELDS:
            return name
        if name.startswith(SERVICE_ATTRIBUTE_PREFIX):
            attr_key = name[len(SERVICE_ATTRIBUTE_PREFIX) :]
            if not _ATTR_KEY_RE.match(attr_key):
                raise _fail(
                    path,
                    where,
                    f"{attr_key!r} is not a valid attribute key (lowercase, digits, underscore)",
                )
            return name
        known = (
            ", ".join(sorted(SERVICE_FIELDS | SERVICE_OFFER_FIELDS))
            + ", service.attributes.<key>"
        )
        raise _fail(
            path,
            where,
            f"unknown field {name!r} for a service spec; expected one of: {known}",
        )

    if name in PRODUCT_FIELDS or name in OFFER_FIELDS:
        return name
    prefix = "product.attributes."
    if name.startswith(prefix):
        key = name[len(prefix) :]
        if not _ATTR_KEY_RE.match(key):
            raise _fail(
                path,
                where,
                f"{key!r} is not a valid attribute key (lowercase, digits, underscore)",
            )
        return name
    known = ", ".join(sorted(PRODUCT_FIELDS | OFFER_FIELDS)) + ", product.attributes.<key>"
    raise _fail(path, where, f"unknown field {name!r}; expected one of: {known}")


def _field_spec(path: str, where: str, raw: Any) -> FieldSpec:
    """Parse one field: type, source, required flag, default and currency."""
    obj = _object(path, where, raw, _FIELD_KEYS)
    field_type = _string(path, f"{where}.type", obj.get("type"), choices=FIELD_TYPES)
    assert field_type is not None
    value_raw = {key: obj[key] for key in _VALUE_KEYS if key in obj}
    source = _value_spec(path, where, value_raw, allow_value=True)
    required = _bool(path, f"{where}.required", obj.get("required"))
    currency = _string(
        path,
        f"{where}.currency",
        obj.get("currency"),
        required=False,
        pattern=_CURRENCY_RE,
    )
    if currency and field_type != "money":
        raise _fail(path, where, "'currency' is only valid for type 'money'")
    default = obj.get("default")
    if default is not None and source.value is not None:
        raise _fail(path, where, "declare either 'value' or 'default', not both")
    return FieldSpec(
        path=where,
        type=field_type,
        source=source,
        required=required,
        default=default,
        currency=currency or "CLP",
    )


def _prefix_list(path: str, where: str, value: Any) -> tuple[str, ...]:
    """An array of path prefixes; unlike ``pathPrefixes`` it may be empty."""
    if value is None:
        return ()
    if not isinstance(value, list):
        raise _fail(path, where, "must be an array of strings")
    prefixes: list[str] = []
    for index, entry in enumerate(value):
        text = _string(path, f"{where}[{index}]", entry)
        assert text is not None
        if not text.startswith("/"):
            raise _fail(path, f"{where}[{index}]", "must start with '/'")
        prefixes.append(text)
    return tuple(prefixes)


def _detect_rule(path: str, where: str, raw: Any) -> DetectRule | None:
    """Parse ``match.detect`` as a selector or a ``{selector, minMatches}`` rule."""
    if raw is None:
        return None
    if isinstance(raw, str):
        selector = _string(path, where, raw)
        assert selector is not None
        return DetectRule(selector=selector, min_matches=1)
    obj = _object(path, where, raw, _DETECT_KEYS)
    selector = _string(path, f"{where}.selector", obj.get("selector"), required=True)
    assert selector is not None
    min_matches = _int(
        path, f"{where}.minMatches", obj.get("minMatches", 1), minimum=1
    )
    return DetectRule(selector=selector, min_matches=min_matches)


def _crawl_rules(path: str, raw: Any) -> CrawlRules:
    """Parse ``crawl``: which links to follow, how deep and how many pages."""
    obj = _object(path, "spec.crawl", raw, _CRAWL_KEYS)
    link_selector = _string(
        path, "spec.crawl.linkSelector", obj.get("linkSelector"), required=False
    )
    link_attribute = (
        _string(path, "spec.crawl.linkAttribute", obj.get("linkAttribute"), required=False)
        or "href"
    )
    max_depth = _int(path, "spec.crawl.maxDepth", obj.get("maxDepth", 1), minimum=1)
    if max_depth > MAX_CRAWL_DEPTH:
        raise _fail(
            path,
            "spec.crawl.maxDepth",
            f"must be <= {MAX_CRAWL_DEPTH}; deeper crawls are almost always a spec bug",
        )
    max_pages = _int(path, "spec.crawl.maxPages", obj.get("maxPages", 50), minimum=1)
    allow = _prefix_list(path, "spec.crawl.allow", obj.get("allow"))
    deny = _prefix_list(path, "spec.crawl.deny", obj.get("deny"))
    same_host = _bool(path, "spec.crawl.sameHost", obj.get("sameHost"), default=True)
    follow_items = _bool(
        path, "spec.crawl.followItems", obj.get("followItems"), default=True
    )
    if not link_selector and not follow_items:
        raise _fail(
            path,
            "spec.crawl",
            "declare 'linkSelector', 'followItems': true, or both; the crawler never guesses links",
        )
    return CrawlRules(
        link_selector=link_selector,
        link_attribute=link_attribute,
        max_depth=max_depth,
        max_pages=max_pages,
        allow=allow,
        deny=deny,
        same_host=same_host,
        follow_items=follow_items,
    )


def _supplements(
    path: str, raw: Any, field_paths: set[str], spec_target: str = TARGET_PRODUCT
) -> tuple[Supplement, ...]:
    """Parse ``item.supplements``: extra sources for values the card omits.

    Each key is ``externalUrl`` or a declared field path, and each value says
    where to read it (``from: jsonld``), how to join it to a card (``matchBy``,
    a selector or attribute that yields the product id) and which dotted path
    of the structured-data entry holds the value (``valuePath``).

    Returns the supplements in declaration order, or an empty tuple when the
    block is absent. Raises :class:`SpecError` on unknown keys, an unsupported
    source, a path that is not a declared field, a duplicated target or a
    malformed value path.
    """
    if raw is None:
        return ()
    if not isinstance(raw, dict) or not raw:
        raise _fail(path, "spec.item.supplements", "must be a non-empty object")

    supplements: list[Supplement] = []
    seen: set[str] = set()
    for target, supplement_raw in raw.items():
        where = f"spec.item.supplements.{target}"
        resolved = (
            "externalUrl"
            if target == "externalUrl"
            else _field_path(path, where, target, spec_target)
        )
        if resolved != "externalUrl" and resolved not in field_paths:
            raise _fail(
                path,
                where,
                f"targets {resolved!r}, which is not a declared field of item.fields",
            )
        if resolved in seen:
            raise _fail(path, where, "declared twice")
        seen.add(resolved)

        obj = _object(path, where, supplement_raw, _SUPPLEMENT_KEYS)
        # Sólo existe una fuente por ahora; el validador la exige y la limita.
        _string(path, f"{where}.from", obj.get("from"), choices=SUPPLEMENT_SOURCES)
        match_by = _value_spec(
            path,
            f"{where}.matchBy",
            obj.get("matchBy"),
            allow_value=False,
            allow_template=False,
        )
        value_path = _string(
            path,
            f"{where}.valuePath",
            obj.get("valuePath"),
            pattern=_VALUE_PATH_RE,
        )
        assert value_path is not None
        supplements.append(
            Supplement(path=resolved, match_by=match_by, value_path=value_path)
        )
    return tuple(supplements)


def _detail_spec(path: str, raw: Any, spec_target: str = TARGET_PRODUCT) -> DetailSpec:
    """Parse ``detail``: root, page detection, external id and enrichable fields."""
    obj = _object(path, "spec.detail", raw, _DETAIL_KEYS)
    root = _string(path, "spec.detail.root", obj.get("root"), required=False)
    detect = _string(path, "spec.detail.detect", obj.get("detect"), required=False)
    external_id = (
        _value_spec(
            path,
            "spec.detail.externalId",
            obj["externalId"],
            allow_value=False,
            allow_template=False,
        )
        if obj.get("externalId") is not None
        else None
    )
    fields_raw = obj.get("fields")
    if not isinstance(fields_raw, dict) or not fields_raw:
        raise _fail(path, "spec.detail.fields", "must be a non-empty object")
    fields: list[FieldSpec] = []
    seen: set[str] = set()
    for field_path, field_raw in fields_raw.items():
        resolved = _field_path(
            path, f"spec.detail.fields.{field_path}", field_path, spec_target
        )
        if resolved in seen:
            raise _fail(path, f"spec.detail.fields.{resolved}", "declared twice")
        seen.add(resolved)
        fields.append(_field_spec(path, resolved, field_raw))

    # Detail templates may only use values read on the detail page itself.
    known = {"externalId"} | {field.path for field in fields}
    template_paths = {field.path for field in fields if field.source.template}
    for field in fields:
        if field.source.template:
            _check_template(
                path,
                f"spec.detail.fields.{field.path}",
                field.source.template,
                known - template_paths - {field.path},
            )
    return DetailSpec(
        root=root,
        detect=detect,
        external_id=external_id,
        fields=tuple(fields),
    )


def parse_spec(raw: Any, path: str | Path) -> StoreSpec:
    """Validate ``raw`` and return an immutable :class:`StoreSpec`."""
    label = str(path)
    top = _object(label, "spec", raw, _TOP_KEYS)

    schema_version = _string(
        label, "spec.schemaVersion", top.get("schemaVersion"), required=True
    )
    assert schema_version is not None
    if schema_version not in SUPPORTED_SPEC_VERSIONS:
        raise _fail(
            label,
            "spec.schemaVersion",
            f"unsupported version {schema_version!r}; "
            f"expected one of {sorted(SUPPORTED_SPEC_VERSIONS)}",
        )
    if schema_version == "1.0":
        for key in ("crawl", "detail"):
            if top.get(key) is not None:
                raise _fail(
                    label,
                    f"spec.{key}",
                    f"requires schemaVersion {CRAWL_DETAIL_VERSION!r}",
                )
        match_probe = top.get("match")
        if isinstance(match_probe, dict) and match_probe.get("detect") is not None:
            raise _fail(
                label,
                "spec.match.detect",
                f"requires schemaVersion {CRAWL_DETAIL_VERSION!r}",
            )

    target_type = (
        _string(
            label,
            "spec.target",
            top.get("target"),
            required=False,
            choices=TARGETS,
        )
        or TARGET_PRODUCT
    )
    provider_raw = top.get("provider")
    provider_slug = ""
    provider_name = ""
    if target_type == TARGET_SERVICE:
        provider_obj = _object(label, "spec.provider", provider_raw, _PROVIDER_KEYS)
        provider_slug = _string(
            label, "spec.provider.slug", provider_obj.get("slug"), pattern=_SLUG_RE
        )
        assert provider_slug is not None
        provider_name = _string(label, "spec.provider.name", provider_obj.get("name"))
        assert provider_name is not None
    elif provider_raw is not None:
        raise _fail(label, "spec.provider", "is only valid when 'target' is 'service'")
    if (
        top.get("target") is not None
        or provider_raw is not None
        or target_type != TARGET_PRODUCT
    ) and schema_version != TARGET_PROVIDER_VERSION:
        raise _fail(
            label,
            "spec.target",
            f"'target' and 'provider' require schemaVersion {TARGET_PROVIDER_VERSION!r}",
        )

    store = _object(label, "spec.store", top.get("store"), _STORE_KEYS)
    slug = _string(label, "spec.store.slug", store.get("slug"), pattern=_SLUG_RE)
    assert slug is not None
    name = _string(label, "spec.store.name", store.get("name"))
    base_url = _string(label, "spec.store.baseUrl", store.get("baseUrl"))
    assert base_url is not None
    if not base_url.startswith(("http://", "https://")):
        raise _fail(label, "spec.store.baseUrl", "must start with http:// or https://")
    if target_type == TARGET_SERVICE and store.get("storeId") is None:
        store_id = 0
    else:
        store_id = _int(label, "spec.store.storeId", store.get("storeId"), minimum=1)

    match = _object(label, "spec.match", top.get("match"), _MATCH_KEYS)
    hosts = _string_list(label, "spec.match.hosts", match.get("hosts"))
    for index, host in enumerate(hosts):
        if not _HOST_RE.match(host.lower()):
            raise _fail(label, f"spec.match.hosts[{index}]", f"{host!r} is not a hostname")
    path_prefixes = match.get("pathPrefixes") or []
    if not isinstance(path_prefixes, list):
        raise _fail(label, "spec.match.pathPrefixes", "must be an array of strings")
    prefixes: list[str] = []
    for index, prefix in enumerate(path_prefixes):
        text = _string(label, f"spec.match.pathPrefixes[{index}]", prefix)
        assert text is not None
        if not text.startswith("/"):
            raise _fail(
                label, f"spec.match.pathPrefixes[{index}]", "must start with '/'"
            )
        prefixes.append(text)
    detect = _detect_rule(label, "spec.match.detect", match.get("detect"))

    listing_raw = top.get("listing")
    listings_raw = top.get("listings")
    if listing_raw is not None and listings_raw is not None:
        raise _fail(
            label,
            "spec.listings",
            "declare 'listing' or 'listings', not both",
        )
    if listings_raw is not None and schema_version != LISTINGS_VERSION:
        raise _fail(
            label,
            "spec.listings",
            f"'listings' requires schemaVersion {LISTINGS_VERSION!r}",
        )
    if listings_raw is not None:
        if not isinstance(listings_raw, list) or not listings_raw:
            raise _fail(label, "spec.listings", "must be a non-empty array")
        parsed_listings = [
            _parse_listing(
                label,
                f"spec.listings[{index}]",
                entry,
                target_type=target_type,
            )
            for index, entry in enumerate(listings_raw)
        ]
        labels = [entry.label or entry.url for entry in parsed_listings]
        if len(set(labels)) != len(labels):
            raise _fail(label, "spec.listings", "every listing needs a distinct label")
        duplicated = [
            slug
            for slug in {entry.category_slug for entry in parsed_listings if entry.category_slug}
            if sum(1 for entry in parsed_listings if entry.category_slug == slug) > 1
        ]
        if duplicated:
            raise _fail(
                label,
                "spec.listings",
                f"categorySlug declared twice: {', '.join(sorted(duplicated))}",
            )
        listings = tuple(parsed_listings)
        # El primer listado queda como ``listing`` para los consumidores que
        # esperan uno solo (CLI, snapshot y compatibilidad con el schema 1.2).
        listing = listings[0]
    else:
        listings = ()
        listing = _parse_listing(
            label,
            "spec.listing",
            listing_raw,
            target_type=target_type,
        )

    item_raw = _object(label, "spec.item", top.get("item"), _ITEM_KEYS)
    external_id = (
        _value_spec(
            label,
            "spec.item.externalId",
            item_raw["externalId"],
            allow_value=False,
            allow_template=False,
        )
        if item_raw.get("externalId") is not None
        else None
    )

    fields_raw = item_raw.get("fields")
    if not isinstance(fields_raw, dict) or not fields_raw:
        raise _fail(label, "spec.item.fields", "must be a non-empty object")
    fields: list[FieldSpec] = []
    seen: set[str] = set()
    for field_path, field_raw in fields_raw.items():
        resolved = _field_path(
            label, f"spec.item.fields.{field_path}", field_path, target_type
        )
        if resolved in seen:
            raise _fail(label, f"spec.item.fields.{resolved}", "declared twice")
        seen.add(resolved)
        fields.append(_field_spec(label, resolved, field_raw))

    # Los listados comparten los campos del ítem, así que sus rutas
    # obligatorias se validan contra ambos bloques y sus campos ``required`` se
    # suman a ``rejectIfMissing`` antes de armar el spec.
    item_paths = {field.path for field in fields}
    if listings:
        listings = tuple(
            _merge_listing_requirements(
                label, f"spec.listings[{index}]", entry, item_paths
            )
            for index, entry in enumerate(listings)
        )
        listing = listings[0]
    else:
        listing = _merge_listing_requirements(
            label, "spec.listing", listing, item_paths
        )

    required_by_contract = (
        SERVICE_REQUIRED_BY_CONTRACT
        if target_type == TARGET_SERVICE
        else REQUIRED_BY_CONTRACT
    )
    required_path = (
        SERVICE_REQUIRED_PATH if target_type == TARGET_SERVICE else REQUIRED_PATH
    )
    for required_field in required_by_contract:
        spec = next((f for f in fields if f.path == required_field), None)
        if spec is None:
            raise _fail(
                label,
                "spec.item.fields",
                f"{required_field} is required by the ingestion contract",
            )
        if not spec.required:
            raise _fail(
                label,
                f"spec.item.fields.{required_field}",
                "must set 'required': true (the contract cannot send an empty value)",
            )
    if not any(f.path == required_path for f in fields):
        # Con varios listados la categoría la aporta cada uno; el campo
        # constante solo es obligatorio cuando el spec no la declara así.
        covered_by_listings = bool(listings) and all(
            entry.category_slug for entry in listings
        )
        if not covered_by_listings:
            raise _fail(
                label,
                "spec.item.fields",
                f"{required_path} is required by the ingestion contract",
            )

    supplements = _supplements(
        label,
        item_raw.get("supplements"),
        {field.path for field in fields},
        target_type,
    )
    # ``externalUrl`` has exactly one source: the card/template or a supplement.
    # Allowing both would leave a fallback nobody reads and hide a broken spec.
    external_url_raw = item_raw.get("externalUrl")
    supplied_url = any(item.path == "externalUrl" for item in supplements)
    if external_url_raw is None and not supplied_url:
        raise _fail(
            label,
            "spec.item.externalUrl",
            "is required unless a supplement targets 'externalUrl'",
        )
    if external_url_raw is not None and supplied_url:
        raise _fail(
            label,
            "spec.item.supplements.externalUrl",
            "declare either 'item.externalUrl' or this supplement, not both",
        )
    external_url = (
        _value_spec(label, "spec.item.externalUrl", external_url_raw, allow_value=False)
        if external_url_raw is not None
        else None
    )

    # Templates may only reference values that already exist at extraction
    # time: ``externalId`` and the other fields. A typo would otherwise fail
    # on the first live page instead of at ``scraper validate``.
    known_placeholders = {"externalId"} | {field.path for field in fields}
    template_paths = {field.path for field in fields if field.source.template}
    if external_url is not None and external_url.template:
        _check_template(
            label,
            "spec.item.externalUrl",
            external_url.template,
            known_placeholders - template_paths,
        )
    for field in fields:
        if field.source.template:
            _check_template(
                label,
                f"spec.item.fields.{field.path}",
                field.source.template,
                known_placeholders - template_paths - {field.path},
            )

    rules_raw = _object(label, "spec.rules", top.get("rules") or {}, _RULES_KEYS)
    dedupe_by = (
        _string(
            label, "spec.rules.dedupeBy", rules_raw.get("dedupeBy"), choices=DEDUPE_KEYS
        )
        or "externalId"
    )
    reject_if_missing = rules_raw.get("rejectIfMissing")
    if reject_if_missing is None:
        missing = tuple(f.path for f in fields if f.required) + ("externalUrl",)
    else:
        if not isinstance(reject_if_missing, list) or not reject_if_missing:
            raise _fail(
                label, "spec.rules.rejectIfMissing", "must be a non-empty array of paths"
            )
        known = {f.path for f in fields} | {"externalUrl", "externalId"}
        missing_list: list[str] = []
        for index, entry in enumerate(reject_if_missing):
            text = _string(label, f"spec.rules.rejectIfMissing[{index}]", entry)
            assert text is not None
            if text not in known:
                raise _fail(
                    label,
                    f"spec.rules.rejectIfMissing[{index}]",
                    f"unknown path {text!r}",
                )
            missing_list.append(text)
        missing = tuple(missing_list)

    crawl = _crawl_rules(label, top["crawl"]) if top.get("crawl") is not None else None
    detail = (
        _detail_spec(label, top["detail"], target_type)
        if top.get("detail") is not None
        else None
    )
    if crawl is not None and crawl.link_selector is None and detail is None:
        raise _fail(
            label,
            "spec.crawl",
            "'followItems' only follows item URLs, so it needs a 'detail' block; "
            "declare 'linkSelector' to discover other pages",
        )

    digest = hashlib.sha256(
        json.dumps(raw, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    return StoreSpec(
        schema_version=schema_version,
        slug=slug,
        name=name or slug,
        base_url=base_url,
        store_id=store_id,
        match=MatchRules(hosts=hosts, path_prefixes=tuple(prefixes), detect=detect),
        listing=listing,
        listings=listings,
        external_id=external_id,
        external_url=external_url,
        fields=tuple(fields),
        supplements=supplements,
        dedupe_by=dedupe_by,
        reject_if_missing=missing,
        crawl=crawl,
        detail=detail,
        target_type=target_type,
        provider_slug=provider_slug,
        provider_name=provider_name,
        digest=digest,
        path=Path(path),
    )

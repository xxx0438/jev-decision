"""Which information a quote needs, per product category.

``required`` fields block a quote: without them the price would be a guess. ``recommended`` fields
change the price, but a quote can state an assumption instead. An inner tuple means that one of its
fields is enough; the others then become recommended.

``docs/QUOTE_READINESS.md`` shows these rules as a table, and a test keeps the two in step.
"""

from __future__ import annotations

from typing import Dict, NamedTuple, Tuple, Union

QUOTE_STATUSES: Tuple[str, ...] = ("ready", "needs_info", "not_quotable")
IMPORTANCE: Tuple[str, ...] = ("required", "recommended")
# "drawing": normally stated on the 2D drawing that came with the inquiry. Jev does not check it there.
FIELD_SOURCES: Tuple[str, ...] = ("email", "crm", "attachment", "drawing")

QUOTE_FIELDS: Tuple[str, ...] = (
    "product",
    "quantity",
    "material",
    "drawing",
    "tolerance",
    "surface_finish",
    "thickness",
    "tooling",
    "annual_volume",
    "specification",
    "part_number",
    "machine_model",
    "power_supply",
    "emission_standard",
    "steering_side",
    "certification",
    "delivery_date",
    "destination",
    "incoterm",
)

QUOTE_REASONS: Tuple[str, ...] = (
    "REQUIRED_INFO_COMPLETE",
    "REQUIRED_INFO_MISSING",
    "RECOMMENDED_INFO_MISSING",
    "PARTS_LIST_ROWS_INCOMPLETE",     # some rows of a parts list lack a required value
    "ATTACHMENT_NOT_FULLY_READ",      # look at the file before asking the buyer
    "MENTIONED_ATTACHMENT_NOT_SEEN",  # the message mentions a file that was not part of the input
    "LANGUAGE_NOT_SUPPORTED",         # the message may say more than the rules can read
    "SPAM",
    "AUTOMATIC_MESSAGE",
    "MARKETING_OR_PARTNERSHIP",
    "SUPPORT_REQUEST",
    "EXISTING_QUOTE_OR_ORDER",
    "NO_PRODUCT_REQUEST",
)


class RuleSet(NamedTuple):
    required: Tuple[Union[str, Tuple[str, ...]], ...]
    recommended: Tuple[str, ...]


_TRADE = ("delivery_date", "destination", "incoterm")
_PART = RuleSet(("drawing", "material", "quantity"), ("tolerance", "surface_finish") + _TRADE)
_MACHINE = RuleSet(("product", "specification", "quantity"), ("power_supply", "certification") + _TRADE)

RULES: Dict[str, RuleSet] = {
    # Parts made to a drawing
    "cnc_machined_parts": _PART,  # cnc_machinery, when the buyer wants parts and not a machine
    "sheet_metal": RuleSet(("drawing", "material", "thickness", "quantity"), _PART.recommended),
    "metal_fabrication": _PART,
    "injection_molding": RuleSet(("drawing", "material", "quantity", "tooling"), ("annual_volume",) + _PART.recommended),
    "custom_parts": _PART,  # no category, but a drawing, a material, or a tolerance
    # Catalog items
    "spare_parts": RuleSet(("product", ("part_number", "machine_model"), "quantity"), _TRADE),
    "tools": RuleSet(("product", "specification", "quantity"), _TRADE),
    # Machines and equipment
    "cnc_machinery": _MACHINE,
    "industrial_machinery": _MACHINE,
    "industrial_automation": _MACHINE,
    "mechanical_equipment": _MACHINE,
    "electrical_equipment": RuleSet(
        ("product", "specification", "power_supply", "quantity"), ("certification",) + _TRADE
    ),
    # The destination decides emission rules, registration, and a large share of the cost.
    "heavy_machinery": RuleSet(
        ("product", "specification", "quantity", "destination"),
        ("power_supply", "certification", "delivery_date", "incoterm"),
    ),
    "construction_machinery": RuleSet(
        ("product", "specification", "quantity", "destination"),
        ("emission_standard", "certification", "delivery_date", "incoterm"),
    ),
    "engineering_vehicles": RuleSet(
        ("product", "specification", "quantity", "destination"),
        ("emission_standard", "steering_side", "delivery_date", "incoterm"),
    ),
    "transportation_equipment": RuleSet(
        ("product", "specification", "quantity", "destination"),
        ("certification", "delivery_date", "incoterm"),
    ),
    # Anything else
    "general": RuleSet(("product", "specification", "quantity"), _TRADE),
}

# A ready inquiry scores 80 to 100. One that needs information never scores above 79.
REQUIRED_POINTS = 80
RECOMMENDED_POINTS = 20

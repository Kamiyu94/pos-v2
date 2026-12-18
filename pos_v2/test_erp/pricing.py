"""Integer-yuan offers using stable portion identities and exact fractions."""

from dataclasses import dataclass
from fractions import Fraction

from ..contracts import DomainError


KINDS = {"discount_percent", "discount_amount", "bundle", "buy_specific_get_specific",
         "threshold_discount", "threshold_gift", "buy_n_get_m_lowest", "addon_purchase"}


def integer(value, minimum=0, maximum=100_000_000_000):
    if type(value) is not int or not minimum <= value <= maximum:
        raise DomainError("NUMBER_INVALID")
    return value


def money(value):
    integer(value)
    if value % 100:
        raise DomainError("WHOLE_YUAN_REQUIRED")
    return value


def round_yuan(minor):
    if type(minor) is not int and not isinstance(minor, Fraction):
        raise DomainError("NUMBER_INVALID")
    minor = Fraction(minor)
    if minor < 0:
        raise DomainError("NEGATIVE_DISCOUNT")
    q, remainder = divmod(minor.numerator, minor.denominator * 100)
    return (q + (remainder * 2 >= minor.denominator * 100)) * 100


def allocate(discount_minor, weights):
    money(discount_minor)
    for weight in weights:
        money(weight)
    if discount_minor > sum(weights):
        raise DomainError("DISCOUNT_EXCEEDS_PRICE")
    if not sum(weights):
        return [0] * len(weights)
    units = discount_minor // 100
    exact = [Fraction(units * weight, sum(weights)) for weight in weights]
    result = [int(value) for value in exact]
    ranking = sorted(range(len(weights)), key=lambda i: (-(exact[i] - result[i]), i))
    for i in ranking[:units - sum(result)]:
        result[i] += 1
    return [value * 100 for value in result]


@dataclass(frozen=True)
class Portion:
    id: str
    sku_id: str
    base_minor: int
    position: int
    modifier_minor: int = 0
    selection: str = "none"


def _components(values):
    if not values or len({v["sku_id"] for v in values}) != len(values):
        raise DomainError("COMPONENTS_INVALID")
    result = {}
    for value in values:
        result[value["sku_id"]] = integer(value["count"], 1, 200)
    return result


def _times(parts, requirements, maximum):
    counts = {sku: sum(p.sku_id == sku for p in parts) for sku in requirements}
    return min([maximum] + [counts[sku] // count for sku, count in requirements.items()])


def _take(parts, requirements, times):
    selected = []
    for sku, count in requirements.items():
        selected += [part for part in parts if part.sku_id == sku][:count * times]
    return sorted(selected, key=lambda p: (p.position, p.id))


def calculate(portions, rules=()):
    portions = sorted(portions, key=lambda p: (p.position, p.id))
    if len(portions) > 200 or len({p.id for p in portions}) != len(portions):
        raise DomainError("PORTIONS_INVALID")
    if len({p.position for p in portions}) != len(portions):
        raise DomainError("POSITION_DUPLICATE")
    for p in portions:
        money(p.base_minor)
        money(p.modifier_minor)
        integer(p.position, 1, 200)
        if p.selection not in {"none", "gift", "offer"}:
            raise DomainError("PROMOTION_SELECTION_INVALID")
    discounts = {p.id: 0 for p in portions}
    gifted = set()
    occupied_skus = set()
    rule_ids = set()
    for rule in rules:
        kind = rule["kind"]
        if kind not in KINDS:
            raise DomainError("RULE_UNSUPPORTED")
        if rule["rule_id"] in rule_ids:
            raise DomainError("RULE_DUPLICATE")
        rule_ids.add(rule["rule_id"])
        eligible = set(rule["eligible_sku_ids"]) - set(rule.get("excluded_sku_ids", []))
        if not eligible or occupied_skus & eligible:
            raise DomainError("GROUPS_OVERLAP_OR_EMPTY")
        occupied_skus |= eligible
        parts = [p for p in portions if p.sku_id in eligible]
        maximum = integer(rule["max_applications_per_order"], 1, 200)
        include_modifiers = rule["include_paid_modifiers"]
        if type(include_modifiers) is not bool:
            raise DomainError("RULE_INVALID")
        if include_modifiers and kind not in {"discount_percent", "discount_amount"}:
            raise DomainError("MODIFIER_DISCOUNT_UNSUPPORTED")
        allowed_selections = {"none"}
        if kind in {"buy_specific_get_specific", "threshold_gift"}:
            allowed_selections.add("gift")
        if kind == "addon_purchase":
            allowed_selections.add("offer")
        if any(p.selection not in allowed_selections for p in parts):
            raise DomainError("PROMOTION_SELECTION_INVALID")
        paid = [p for p in parts if p.selection == "none"]
        params = rule["params"]
        eligible_gross = sum(p.base_minor + (p.modifier_minor if include_modifiers else 0)
                             for p in paid)

        def spread(total, selected=paid):
            weights = [p.base_minor + (p.modifier_minor if include_modifiers else 0)
                       for p in selected]
            for part, amount in zip(selected, allocate(total, weights)):
                discounts[part.id] += amount

        if kind == "discount_percent":
            pay = integer(params["pay_basis_points"], 0, 10000)
            spread(round_yuan(Fraction(eligible_gross * (10000 - pay), 10000)))
        elif kind == "discount_amount":
            spread(min(eligible_gross, money(params["reduction_minor"])))
        elif kind == "bundle":
            required = _components(params["components"])
            if not set(required) <= eligible:
                raise DomainError("COMPONENT_NOT_ELIGIBLE")
            count = _times(paid, required, maximum)
            selected = _take(paid, required, count)
            net = money(params["bundle_price_minor"]) * count
            gross = sum(p.base_minor for p in selected)
            if net > gross:
                raise DomainError("BUNDLE_EXCEEDS_PRICE")
            spread(gross - net, selected)
        elif kind == "buy_n_get_m_lowest":
            buy = integer(params["buy_count"], 1, 100)
            gift = integer(params["gift_count"], 1, 100)
            count = min(len(paid) // (buy + gift), maximum) * gift
            for part in sorted(paid, key=lambda p: (p.base_minor, p.position, p.id))[:count]:
                discounts[part.id] = part.base_minor
                gifted.add(part.id)
        elif kind in {"threshold_discount", "threshold_gift"}:
            threshold = money(params["threshold_minor"])
            if threshold <= 0 or type(params["repeat"]) is not bool:
                raise DomainError("THRESHOLD_INVALID")
            times = (eligible_gross // threshold if params["repeat"] else
                     int(eligible_gross >= threshold))
            times = min(maximum, times)
            if kind == "threshold_discount":
                spread(min(eligible_gross, times * money(params["reduction_minor"])))
            else:
                gifts = _components(params["gifts"])
                if not set(gifts) <= eligible:
                    raise DomainError("GIFT_NOT_ELIGIBLE")
                for part in _take([p for p in parts if p.selection == "gift"], gifts, times):
                    discounts[part.id] = part.base_minor
                    gifted.add(part.id)
        elif kind == "buy_specific_get_specific":
            required, gifts = _components(params["components"]), _components(params["gifts"])
            if not (set(required) | set(gifts)) <= eligible:
                raise DomainError("COMPONENT_NOT_ELIGIBLE")
            times = _times(paid, required, maximum)
            for part in _take([p for p in parts if p.selection == "gift"], gifts, times):
                discounts[part.id] = part.base_minor
                gifted.add(part.id)
        elif kind == "addon_purchase":
            required = _components(params["components"])
            offer_ids = set(params["offer_sku_ids"])
            if not (set(required) | offer_ids) <= eligible:
                raise DomainError("COMPONENT_NOT_ELIGIBLE")
            times = _times(paid, required, maximum)
            limit = times * integer(params["offer_count"], 1, 30)
            selected = [p for p in parts if p.selection == "offer" and p.sku_id in offer_ids][:limit]
            offer = money(params["offer_unit_price_minor"])
            for part in selected:
                if offer > part.base_minor:
                    raise DomainError("OFFER_EXCEEDS_PRICE")
                discounts[part.id] = part.base_minor - offer
    lines = [{"item_id": p.id, "base_minor": p.base_minor,
              "modifier_minor": p.modifier_minor, "discount_minor": discounts[p.id],
              "due_minor": p.base_minor + p.modifier_minor - discounts[p.id],
              "gift": p.id in gifted} for p in portions]
    return {"gross_minor": sum(p.base_minor + p.modifier_minor for p in portions),
            "discount_minor": sum(discounts.values()),
            "due_minor": sum(line["due_minor"] for line in lines), "lines": lines}


def refund_quote(receipts_minor, delivered_minor, reserved_minor, remaining_due_minor):
    for value in (receipts_minor, delivered_minor, reserved_minor, remaining_due_minor):
        integer(value)
    if delivered_minor + reserved_minor > receipts_minor:
        raise DomainError("REFUND_EXCEEDS_RECEIPTS")
    if reserved_minor:
        raise DomainError("REFUND_PENDING")
    difference = receipts_minor - delivered_minor - remaining_due_minor
    return {"refund_minor": max(0, difference), "extra_due_minor": max(0, -difference),
            "can_finalize": difference >= 0}

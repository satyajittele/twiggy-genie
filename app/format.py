"""How amounts and lists of dishes are written in replies."""
import re


def rupees(amount: int) -> str:
    """2280 -> "₹2,280", 123456 -> "₹1,23,456"."""
    digits = str(amount)
    thousands = re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", digits[:-3])
    return f"₹{thousands},{digits[-3:]}" if thousands else f"₹{digits}"


def item_list(items: list[dict]) -> str:
    return ", ".join(f"{item['quantity']} × {item['name']}" for item in items)


def numbered(options: list) -> str:
    return "\n".join(f"{i}. {o.name}, {rupees(o.price)}, from {o.restaurant}" for i, o in enumerate(options[:3], 1))

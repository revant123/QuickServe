"""Small number helpers shared by the reports."""


def percent(part: int, whole: int) -> float | None:
    """part / whole as a percentage, rounded to one decimal place; None when
    there's nothing to divide by (better than a misleading 0%)."""
    return round(100 * part / whole, 1) if whole else None

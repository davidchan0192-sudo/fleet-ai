"""Made-up prices in whole cents."""
RATE = 10


def tax(cents):
    return cents * RATE // 100


def total(cents):
    return cents + tax(cents)

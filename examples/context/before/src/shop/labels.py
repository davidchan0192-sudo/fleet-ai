"""Made-up shelf labels."""


def label(name, cents):
    return f"{name.upper()} {cents // 100}.{cents % 100:02}"

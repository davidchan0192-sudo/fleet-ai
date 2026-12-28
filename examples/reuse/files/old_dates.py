# Invented example: the same function in a second file.
def parse_day(text):
    year, month, day = text.split("-")
    return int(year), int(month), int(day)

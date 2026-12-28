# SPDX-License-Identifier: MIT
# Invented example.
def parse_day(text):
    year, month, day = text.split("-")
    return int(year), int(month), int(day)

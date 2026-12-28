# Invented example without a licence line.
class Table:
    def rows(self, text):
        return [line.split(",") for line in text.splitlines()]

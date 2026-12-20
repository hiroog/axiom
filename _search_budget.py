# Generated from search_budget.ax by python bootstrap.py
def main(data):
    total = 0
    for x in data:
        x = x * 6
        x = x + 1
        total += x
    return total

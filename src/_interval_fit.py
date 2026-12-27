# Generated from interval_fit.ax by python bootstrap.py
def main(data):
    v4 = (3 if data[0] > data[1] else (3 if data[2] > data[3] else (2 if data[1] < data[2] else (2 if data[0] > data[3] else (1 if data[0] < data[2] else (1 if data[1] > data[3] else 0))))))
    return v4

# Generated from endpoint.ax by python bootstrap.py
def main(data):
    v5 = (data[1] if data[2] < 0 else data[0])
    v6 = (data[0] if data[2] < 0 else data[1])
    v7 = (v5 if data[4] == 0 else v6)
    v8 = v7 * data[2]
    v9 = v8 + data[3]
    return v9

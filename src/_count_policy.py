# Generated from count_policy.ax by python bootstrap.py
def main(data):
    v2 = 0
    v4 = 0
    v6 = 0
    v8 = 0
    v10 = 0
    v12 = 0
    v14 = 0
    v16 = 0
    for x in data:
        ok1 = x == 1
        if ok1: v2 += x
        ok3 = x == 2
        if ok3: v4 += x
        ok5 = x == 3
        if ok5: v6 += x
        ok7 = x == 4
        if ok7: v8 += x
        ok9 = x == 5
        if ok9: v10 += x
        ok11 = x == 6
        if ok11: v12 += x
        ok13 = x == 7
        if ok13: v14 += x
        ok15 = x == 8
        if ok15: v16 += x
    v17 = 0
    v18 = 1
    v19 = 2
    v20 = 3
    v21 = 4
    v22 = (v17 if v2 != 0 else (v17 if v4 != 0 else (v17 if v6 != 0 else (v18 if v8 != 0 else (v17 if v10 != 0 else (v17 if v12 != 0 else (v20 if v14 != 0 else (v21 if v16 != 0 else v19))))))))
    return v22

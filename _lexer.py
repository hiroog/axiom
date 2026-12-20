# Generated from lexer.ax by python bootstrap.py
def main(data):
    v1 = (0 if data < 9 else (3 if data <= 13 else (3 if data == 32 else (4 if data == 39 else (0 if data < 48 else (1 if data <= 57 else (0 if data < 65 else (2 if data <= 90 else (2 if data == 95 else (0 if data < 97 else (2 if data <= 122 else 0)))))))))))
    return v1

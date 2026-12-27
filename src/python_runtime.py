import argparse
import json
import sys

# AXIOM_BODY

def decode_integer(digits):
    # Only used for explicitly unbounded integer parameters.
    if len(digits) <= 640:
        return int(digits)
    from decimal import Decimal
    return int(Decimal(digits))

def decimal_integer(value):
    try:
        return str(value)
    except ValueError:
        # Preserve the host's decimal digit limit for unrelated code.
        from decimal import Decimal
        return format(Decimal(value), 'f')

def encode_result(value):
    try:
        return json.dumps(value)
    except ValueError:
        if type(value) is int:
            return decimal_integer(value)
        if type(value) is list and all(type(x) is int for x in value):
            return '[' + ', '.join(map(decimal_integer, value)) + ']'
        raise

def validate(data, scalar=False, text=False, unbounded=False, arity=1):
    if unbounded:
        if arity > 1:
            if type(data) is not list or len(data) != arity or any(type(v) is not int for v in data):
                raise ValueError(f'expected a JSON array of exactly {arity} integers')
            return
        if type(data) is not int:
            raise ValueError('expected a JSON integer')
        return
    if text:
        if type(data) is not str:
            raise ValueError('expected a JSON string')
        # JSON escapes can encode lone surrogates that are not Unicode scalars.
        if not data.isascii() and any(0xD800 <= ord(c) <= 0xDFFF for c in data):
            raise ValueError('invalid Unicode string')
        return
    if scalar:
        if type(data) is not int or not -(2**31) <= data < 2**31:
            raise ValueError('expected a signed i32 JSON integer')
        return
    if type(data) is not list or any(type(x) is not int or
                                    not -(2**31) <= x < 2**31 for x in data):
        raise ValueError("入力は符号付き32ビット整数のJSON配列にしてください")

def process(fn, stream, profile=None, scalar=False, text=False, text_file=None, unbounded=False, arity=1):
    if text_file is not None:
        if not text or stream or profile is not None:
            raise ValueError('--text-file requires str input without --stream or --profile')
        with open(text_file, 'r', encoding='utf-8', newline='') as f:
            print(encode_result(fn(f.read())), flush=True)
        return
    if profile is not None:
        if not hasattr(fn, 'load'):
            raise ValueError('--profile requires learn mode')
        fn.load(profile)
    records = sys.stdin if stream else [sys.stdin.read()]
    for line, record in enumerate(records, 1):
        try:
            data = json.loads(record, parse_int=decode_integer) if unbounded else json.loads(record)
            validate(data, scalar, text, unbounded, arity)
            result = fn(data)
        except ValueError as error:
            raise ValueError(f'record {line}: {error}') from error
        print(encode_result(result), flush=True)
    if profile is not None:
        fn.save(profile)

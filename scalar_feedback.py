"""Read a local scalar profile. Only dispatch choices may affect codegen."""
import os
import stat
from struct import Struct

# Native Linux LP64 layout of Policy in scalar_driver.c, including alignment.
POLICY = Struct('@20Q3IQ')
SUM = Struct('@I')


def _choice(record):
    *samples, first, second, count, rest, exact, rounds = POLICY.unpack(record)
    if (count >= 18 or rest > 238 or exact > 1 or (count and rest)
            or rounds >= 2**63 or (rounds and not (first and second))
            or (not rounds and (exact or first or second))):
        raise ValueError('invalid scalar policy')
    for j in range(count):
        path = (j ^ (j >> 1) ^ rounds) & 1
        if not samples[9 * path + j // 2]:
            raise ValueError('invalid scalar timing sample')
    return bool(exact) if rounds else None


def read_choices(path, key):
    header = b'axiom-scalar-1:' + key.encode('ascii') + b'\0'
    size = len(header) + 2 * POLICY.size + SUM.size
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('expected a regular scalar profile file')
        data = stream.read(size + 1)
    if len(data) != size or not data.startswith(header):
        raise ValueError('invalid or incompatible scalar profile')
    payload = data[len(header):-SUM.size]
    checksum = 2166136261
    for byte in payload:
        checksum = ((checksum ^ byte) * 16777619) & 0xffffffff
    if SUM.pack(checksum) != data[-SUM.size:]:
        raise ValueError('damaged scalar profile')
    choices = _choice(payload[:POLICY.size]), _choice(payload[POLICY.size:])
    if choices == (None, None):
        raise ValueError('scalar profile needs a completed round (18 samples in one bucket)')
    return choices


def dispatch_code(small, large):
    labels = {None: 'auto', False: 'try', True: 'exact'}
    note = f'/* profile: small={labels[small]} large={labels[large]} */'
    # No bucket check when both paths agree. Unknown buckets keep auto.
    if bool(small) == bool(large):
        body = f'run_path(input, {int(bool(small))});'
    else:
        body = ('unsigned large = 0;\n'
                '    for (unsigned i = 0; i < ARITY; i++)\n'
                '        large |= !mpz_fits_sint_p(input[i]);\n'
                f'    run_path(input, {"large" if large else "!large"});')
    return note + '\n    ' + body

"""Check every example and run its standalone Python build in isolation."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from axiom import parse

C_EXAMPLES = {
    'adjusted', 'affine', 'balance', 'bindings', 'bounded', 'conditions',
    'exact', 'feedback', 'functions', 'inverse', 'positive', 'reconcile',
    'shared', 'split', 'squared_fee', 'value_ranges',
}


def inputs(plan):
    if getattr(plan, 'text', False):
        return ['', 'ABC 123', '日本語\t9']
    if getattr(plan, 'unbounded', False):
        if plan.arity == 2:
            return [[1, 2], [-1, 0], [10**30, 42]]
        return [0, -1, 10**30]
    if getattr(plan, 'scalar', False):
        # All range examples, including nth(100) on multiples of seven,
        # have valid answers at these inputs.
        return [707, 1000, 2048]
    return [[], [0, 1, -2, 3], [12, 3, 1, -5, 8, 7, 0, 4, 3, 6, 2, 11]]


def run(*args, data=b''):
    result = subprocess.run([sys.executable, *args], cwd=ROOT, input=data,
                            capture_output=True, timeout=30)
    if result.returncode:
        raise RuntimeError(f'{args}: {result.stderr.decode(errors="replace")}')
    return result.stdout, result.stderr


def main():
    examples = sorted((ROOT/'examples').glob('*.ax'))
    if not examples:
        raise RuntimeError('no examples found')
    with TemporaryDirectory() as folder:
        target = Path(folder)/'program.py'
        for path in examples:
            plan = parse(path.read_text(encoding='utf8'))
            records = inputs(plan)
            data = ''.join(json.dumps(x)+'\n' for x in records).encode()
            run('axiom.py', 'check', path, '--ir')
            target.write_bytes(run('axiom.py', 'build', path)[0])
            actual = run('-I', target, '--stream', data=data)
            mode = 'sort' if isinstance(plan, int) else 'staged'
            expected = run('axiom.py', 'run', path, '--stream', '--mode', mode, data=data)
            if actual != expected or len(actual[0].splitlines()) != len(records):
                raise AssertionError(f'{path.name}: {actual!r} vs {expected!r}')
    print(f'{len(examples)} examples passed check, build and standalone stream comparison')
    for name in sorted(C_EXAMPLES):
        source = ROOT/'examples'/f'{name}.ax'
        if b'int main(' not in run('axiom.py', 'build', source, '--target', 'c')[0]:
            raise AssertionError(f'{name}: missing C entry point')
    print(f'{len(C_EXAMPLES)} C sources generated (not compiled)')


if __name__ == '__main__':
    main()

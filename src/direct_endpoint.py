"""Build the endpoint experiment in a private directory for this interpreter."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import sysconfig
from tempfile import TemporaryDirectory

from src.scalar_native import endpoint_body


def supported():
    include = sysconfig.get_path('include')
    return (sys.implementation.name == 'cpython' and sys.platform == 'linux'
            and sys.maxsize == 2**63 - 1 and bool(include)
            and (Path(include)/'Python.h').is_file())


def build_direct(graph, fallback):
    if not supported():
        raise ValueError('direct endpoint needs Linux CPython with development headers')
    source = Path(__file__).resolve().parents[1].joinpath('c_templates', 'endpoint_module.c').read_text(encoding='utf-8')
    source = source.replace('/* FAST */', endpoint_body(graph))
    with TemporaryDirectory() as folder:
        target = Path(folder)/('_axiom_endpoint' + sysconfig.get_config_var('EXT_SUFFIX'))
        includes = sorted({sysconfig.get_path(k) for k in ('include', 'platinclude')})
        subprocess.run(['cc', '-O3', '-std=c11', '-shared', '-fPIC',
                        *('-I' + path for path in includes), '-x', 'c', '-', '-o', str(target)],
                       input=source, text=True, check=True)
        spec = importlib.util.spec_from_file_location('_axiom_endpoint', target)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        # Linux keeps the loaded image mapped after removing its temporary file.
        return module.bind(fallback)

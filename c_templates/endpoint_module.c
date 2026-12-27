#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <limits.h>

_Static_assert(LONG_MAX == INT64_MAX && LONG_MIN == INT64_MIN, "requires 64-bit long");

static int checked(const int64_t *input, int64_t *answer) {
/* FAST */
}

static PyObject *endpoint(PyObject *fallback, PyObject *args) {
    int64_t input[5], answer;
    if (!PyTuple_CheckExact(args) || PyTuple_GET_SIZE(args) != 5) {
        PyErr_SetString(PyExc_TypeError, "expected five endpoint arguments in a tuple");
        return NULL;
    }
    int wide = 0;
    for (int i = 0; i < 5; i++) {
        PyObject *value = PyTuple_GET_ITEM(args, i);
        if (!PyLong_CheckExact(value)) {
            PyErr_SetString(PyExc_TypeError, "expected integer endpoint arguments");
            return NULL;
        }
        int overflow = 0;
        input[i] = PyLong_AsLongAndOverflow(value, &overflow);
        if (input[i] == -1 && PyErr_Occurred()) return NULL;
        wide |= overflow != 0;
    }
    if (wide || !checked(input, &answer))
        return PyObject_CallOneArg(fallback, args);
    return PyLong_FromLong(answer);
}

static PyMethodDef entry = {"endpoint", endpoint, METH_O, NULL};

static PyObject *bind(PyObject *module, PyObject *fallback) {
    if (!PyCallable_Check(fallback)) {
        PyErr_SetString(PyExc_TypeError, "expected callable fallback");
        return NULL;
    }
    return PyCFunction_New(&entry, fallback);
}

static PyMethodDef methods[] = {
    {"bind", bind, METH_O, NULL},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_axiom_endpoint", NULL, -1, methods
};

PyMODINIT_FUNC PyInit__axiom_endpoint(void) {
    return PyModule_Create(&module);
}

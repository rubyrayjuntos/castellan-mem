"""Permission-surface contracts for every registered Castellan operation (#421)."""
from __future__ import annotations

import inspect

import castellan_mem
from castellan_mem.operations import OPERATIONS

EXPORT_ALIASES = {
    "expand_paths": "expand_paths_op",
    "install_module": "install_module_op",
    "set_module_enabled": "set_module_enabled_op",
}


def test_every_registered_operation_has_one_public_callable() -> None:
    """A registry addition cannot silently lack a public package entry point."""
    missing: list[str] = []
    noncallable: list[str] = []
    for operation in OPERATIONS:
        export = EXPORT_ALIASES.get(operation, operation)
        value = getattr(castellan_mem, export, None)
        if value is None:
            missing.append(operation)
        elif not callable(value):
            noncallable.append(operation)

    assert not missing, f"registered operations missing from public package: {missing}"
    assert not noncallable, f"registered operations are not callable: {noncallable}"


def test_registered_operations_are_async_callables() -> None:
    """All stateful operation entry points share the async public contract."""
    not_async = [
        operation
        for operation in OPERATIONS
        if not inspect.iscoroutinefunction(
            getattr(castellan_mem, EXPORT_ALIASES.get(operation, operation))
        )
    ]
    assert not not_async, f"registered operations are not async: {not_async}"

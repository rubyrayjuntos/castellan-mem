"""Hermes adapter for castellan-mem; one MemoryProvider instance per load."""

__version__ = "1.9.0"


def register(ctx):
    """Hermes plugin/entry-point registration, never a shared provider singleton."""
    from .provider import CastellanMemoryProvider

    ctx.register_memory_provider(CastellanMemoryProvider())


def __getattr__(name):
    if name == "CastellanMemoryProvider":
        from .provider import CastellanMemoryProvider
        return CastellanMemoryProvider
    raise AttributeError(name)


__all__ = ["CastellanMemoryProvider", "register"]

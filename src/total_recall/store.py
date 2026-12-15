"""
total_recall/store.py — backwards-compat shim
==============================================
The implementation has moved to the ``total_recall.store`` *package*
(``store/__init__.py`` → ``store/_impl.py``).

Python's import machinery prefers the package over this file, so this
shim is only reached by tools that do ``open("store.py")`` directly.
It exists solely to prevent confusion — do not add code here.
"""
# This file is intentionally left as a shim.
# The real implementation is in store/__init__.py → store/_impl.py

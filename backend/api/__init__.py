"""API layer — one router module per bounded context.

Each module is the HTTP edge of a backend service; the services themselves
live in ``backend/`` top-level modules (``extractors``, ``llm``, ``workers``,
``folder_sync``, ``packs``, ``search``, ``obsidian``, ``db``, ``models``).
"""

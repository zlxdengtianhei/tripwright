"""Guides a traveler uploads: screenshots, documents, archives of them, pasted text and links.

``routes`` takes the bytes in (the tus protocol) and answers the page; ``store`` keeps the state and the pictures;
``unpack`` turns a file into pages in a process of its own; ``reading`` is what the model is asked and how its answer is
checked; ``worker`` does the waiting work, also after a restart; ``library`` puts what was read into the trip's own ledger,
where any app finds it. Nothing is imported here, so ``unpack`` starts without the server.
"""
